"""C方式（クライアントエージェント）のサーバー側基盤: エージェント管理とジョブキュー。

設計書 docs/REMOTE_DEVELOPMENT_DESIGN.md §5 に対応するロジッククラス。
HTTPハンドラは持たない。統合時に integration.py 側で配線する想定
（想定エンドポイントはモジュール末尾の ENDPOINT_PLAN を参照）。

- エージェントはPCごとに登録し、個別に失効できる。認証トークンは
  発行時に一度だけ平文を返し、保存は SHA-256 ハッシュのみ。
  MCP共通キーとは独立した資格情報である。
- ジョブは固定操作集合 OPERATIONS のみ。任意コマンドは受け付けない。
- lease（期限付き貸出）で二重実行を防ぐ。lease期限切れジョブは
  再貸出できるが、結果が記録済みの操作（operation_id）は再実行させない。
- 永続化は SQLite（標準ライブラリのみ）。再起動後も状態を復旧する。

操作名と結果dictの形はA方式と共通の前提で、ここで自前定義する。
統合時に remote_ops.py 側と合わせること。

結果dictの形:
    {"operation": str, "ok": bool, "data": dict,
     "error": {"kind": str, "message": str} | None}
error.kind は rejected / not_found / conflict / timeout / cancelled /
unavailable / execution_failed / unknown のいずれか。
"""
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path

OPERATIONS = (
    'probe', 'repo_state', 'read_instructions', 'list_files', 'read_files',
    'create_worktree', 'apply_files', 'run_checks', 'collect_diff',
    'remove_worktree', 'cancel_checks',
)
JOB_STATUSES = ('pending', 'leased', 'running', 'done', 'failed', 'cancelled')
ERROR_KINDS = ('rejected', 'not_found', 'conflict', 'timeout', 'cancelled',
               'unavailable', 'execution_failed', 'unknown')
PROTOCOL_VERSION = 1

MAX_ARGS_BYTES = 1024 * 1024
MAX_RESULT_BYTES = 2 * 1024 * 1024


class AgentError(ValueError):
    """kind付きのエラー。HTTP配線時にステータスへ写像する想定。"""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def _hash_token(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'))


def normalize_result(operation, result):
    """結果dictを共通の形に整える。不正な形は rejected。"""
    if not isinstance(result, dict):
        raise AgentError('rejected', 'result must be an object')
    ok = result.get('ok')
    if not isinstance(ok, bool):
        raise AgentError('rejected', 'result.ok must be a boolean')
    data = result.get('data') or {}
    if not isinstance(data, dict):
        raise AgentError('rejected', 'result.data must be an object')
    error = result.get('error')
    if ok:
        error = None
    else:
        if not isinstance(error, dict) or error.get('kind') not in ERROR_KINDS:
            error = {'kind': 'execution_failed',
                     'message': str((error or {}).get('message') or 'operation failed')}
        else:
            error = {'kind': error['kind'],
                     'message': str(error.get('message') or '')[:2000]}
    return {'operation': operation, 'ok': ok, 'data': data, 'error': error}


class AgentServer:
    """エージェント登録・認証・ジョブキューのロジック。

    db_path: SQLiteファイルのパス（親フォルダは作成する）。
    lease_seconds: 既定のlease期限。
    now_fn: テスト用の時計差し替え（epoch秒を返す callable）。
    """

    def __init__(self, db_path, lease_seconds=120, now_fn=None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lease_seconds = lease_seconds
        self._now = now_fn or time.time
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS agents(
                    agent_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    token_hash TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    revoked_at REAL,
                    last_seen_at REAL,
                    agent_version TEXT
                );
                CREATE TABLE IF NOT EXISTS agent_jobs(
                    job_id TEXT PRIMARY KEY,
                    operation_id TEXT NOT NULL UNIQUE,
                    agent_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    lease_id TEXT,
                    lease_expires_at REAL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    expires_at REAL,
                    result_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_agent_jobs_queue
                    ON agent_jobs(agent_id, status, created_at);
                """)
            self._db.commit()
            self._recover()

    # -- 内部 ------------------------------------------------------------
    def _recover(self):
        """再起動後の状態復旧。結果記録済みは確定状態へ、期限切れleaseは再貸出可能へ。"""
        now = self._now()
        rows = self._db.execute(
            "SELECT job_id, status, result_json, lease_expires_at FROM agent_jobs"
            " WHERE status IN ('leased','running','pending')").fetchall()
        for row in rows:
            if row['result_json']:
                result = json.loads(row['result_json'])
                status = 'done' if result.get('ok') else 'failed'
                self._db.execute(
                    'UPDATE agent_jobs SET status=?, lease_id=NULL,'
                    ' lease_expires_at=NULL, updated_at=? WHERE job_id=?',
                    (status, now, row['job_id']))
            elif row['status'] in ('leased', 'running') and \
                    (row['lease_expires_at'] or 0) <= now:
                # 実行済みかどうかは不明。操作IDの冪等性（クライアント側の
                # 実行記録＋サーバー側の結果記録）で重複実行を防ぐ前提で
                # 再貸出可能に戻す。
                self._db.execute(
                    "UPDATE agent_jobs SET status='pending', lease_id=NULL,"
                    ' lease_expires_at=NULL, updated_at=? WHERE job_id=?',
                    (now, row['job_id']))
        self._db.commit()

    def _agent_row(self, agent_id):
        return self._db.execute(
            'SELECT * FROM agents WHERE agent_id=?', (agent_id,)).fetchone()

    def _job_row(self, job_id):
        return self._db.execute(
            'SELECT * FROM agent_jobs WHERE job_id=?', (job_id,)).fetchone()

    @staticmethod
    def _job_dict(row, include_result=False):
        job = {
            'job_id': row['job_id'],
            'operation_id': row['operation_id'],
            'agent_id': row['agent_id'],
            'operation': row['operation'],
            'args': json.loads(row['args_json']),
            'status': row['status'],
            'attempts': row['attempts'],
            'cancel_requested': bool(row['cancel_requested']),
            'lease_id': row['lease_id'],
            'lease_expires_at': row['lease_expires_at'],
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
        }
        if include_result:
            job['result'] = json.loads(row['result_json']) if row['result_json'] else None
        return job

    # -- エージェント登録・認証・失効 --------------------------------------
    def register_agent(self, name):
        """エージェントを登録し、平文トークンをこの一度だけ返す。"""
        name = str(name or '').strip()
        if not name:
            raise AgentError('rejected', 'agent name is required')
        agent_id = 'agent-' + uuid.uuid4().hex[:16]
        token = secrets.token_urlsafe(32)
        now = self._now()
        with self._lock:
            self._db.execute(
                'INSERT INTO agents(agent_id,name,token_hash,created_at)'
                ' VALUES(?,?,?,?)',
                (agent_id, name, _hash_token(token), now))
            self._db.commit()
        return {'agent_id': agent_id, 'name': name, 'token': token,
                'created_at': now}

    def authenticate(self, agent_id, token):
        """トークン検証（定数時間比較）。失効済み・不明なagentは False。"""
        if not agent_id or not token:
            return False
        with self._lock:
            row = self._agent_row(agent_id)
        if row is None or row['revoked_at'] is not None:
            return False
        return hmac.compare_digest(row['token_hash'], _hash_token(str(token)))

    def require_agent(self, agent_id, token):
        if not self.authenticate(agent_id, token):
            raise AgentError('rejected', 'agent authentication failed')
        return agent_id

    def revoke_agent(self, agent_id):
        """個別失効。未実行ジョブはキャンセルし、実行中にはキャンセル要求を立てる。"""
        now = self._now()
        with self._cond:
            row = self._agent_row(agent_id)
            if row is None:
                raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
            if row['revoked_at'] is None:
                self._db.execute(
                    'UPDATE agents SET revoked_at=? WHERE agent_id=?',
                    (now, agent_id))
                self._db.execute(
                    "UPDATE agent_jobs SET status='cancelled', updated_at=?"
                    " WHERE agent_id=? AND status='pending'", (now, agent_id))
                self._db.execute(
                    'UPDATE agent_jobs SET cancel_requested=1, updated_at=?'
                    " WHERE agent_id=? AND status IN ('leased','running')",
                    (now, agent_id))
                self._db.commit()
                self._cond.notify_all()
            return {'agent_id': agent_id, 'revoked_at': row['revoked_at'] or now}

    def list_agents(self):
        """登録一覧（ハッシュ・トークンは含めない）。"""
        with self._lock:
            rows = self._db.execute(
                'SELECT agent_id,name,created_at,revoked_at,last_seen_at,'
                'agent_version FROM agents ORDER BY created_at').fetchall()
        return [dict(row) for row in rows]

    # -- ジョブ投入 ---------------------------------------------------------
    def submit_job(self, agent_id, operation, args=None, operation_id=None,
                   expires_in_seconds=None):
        """固定操作ジョブを投入する。

        operation_id を指定した場合、同一ID・同一内容の再投入は既存ジョブを
        返し（冪等）、同一ID・異なる内容は conflict。結果記録済みの操作は
        done/failed のまま返り、再実行されない。
        """
        if operation not in OPERATIONS:
            raise AgentError('rejected', 'unknown operation: ' + str(operation))
        args = args or {}
        if not isinstance(args, dict):
            raise AgentError('rejected', 'args must be an object')
        try:
            args_json = _canonical(args)
        except (TypeError, ValueError):
            raise AgentError('rejected', 'args must be JSON serializable')
        if len(args_json.encode('utf-8')) > MAX_ARGS_BYTES:
            raise AgentError('rejected', 'args too large')
        operation_id = str(operation_id or uuid.uuid4().hex)
        now = self._now()
        with self._cond:
            agent = self._agent_row(agent_id)
            if agent is None:
                raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
            if agent['revoked_at'] is not None:
                raise AgentError('rejected', 'agent is revoked')
            existing = self._db.execute(
                'SELECT * FROM agent_jobs WHERE operation_id=?',
                (operation_id,)).fetchone()
            if existing is not None:
                if (existing['agent_id'] != agent_id
                        or existing['operation'] != operation
                        or existing['args_json'] != args_json):
                    raise AgentError(
                        'conflict',
                        'operation_id already used with different content')
                return self._job_dict(existing, include_result=True)
            job_id = 'job-' + uuid.uuid4().hex[:16]
            expires_at = now + expires_in_seconds if expires_in_seconds else None
            self._db.execute(
                'INSERT INTO agent_jobs(job_id,operation_id,agent_id,operation,'
                'args_json,status,created_at,updated_at,expires_at)'
                " VALUES(?,?,?,?,?,'pending',?,?,?)",
                (job_id, operation_id, agent_id, operation, args_json,
                 now, now, expires_at))
            self._db.commit()
            self._cond.notify_all()
            return self._job_dict(self._job_row(job_id), include_result=True)

    # -- polling / lease -----------------------------------------------------
    def next_job(self, agent_id, wait_seconds=0, lease_seconds=None):
        """次のジョブをleaseして返す。なければ None。

        wait_seconds > 0 の場合は条件変数で long-polling する。
        lease中のジョブは他へ貸し出さない（二重実行防止）。
        lease期限切れの leased/running は再貸出するが、結果記録済みの
        ジョブ（done/failed/cancelled）は決して再貸出しない。
        """
        deadline = time.monotonic() + max(0.0, float(wait_seconds or 0))
        with self._cond:
            while True:
                agent = self._agent_row(agent_id)
                if agent is None:
                    raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
                if agent['revoked_at'] is not None:
                    raise AgentError('rejected', 'agent is revoked')
                now = self._now()
                self._expire_locked(now)
                row = self._db.execute(
                    'SELECT * FROM agent_jobs WHERE agent_id=? AND result_json IS NULL'
                    " AND (status='pending'"
                    "      OR (status IN ('leased','running')"
                    '          AND lease_expires_at<=?))'
                    ' ORDER BY created_at LIMIT 1',
                    (agent_id, now)).fetchone()
                if row is not None:
                    lease_id = uuid.uuid4().hex
                    lease_expires = now + (lease_seconds or self.lease_seconds)
                    self._db.execute(
                        "UPDATE agent_jobs SET status='leased', lease_id=?,"
                        ' lease_expires_at=?, attempts=attempts+1, updated_at=?'
                        ' WHERE job_id=?',
                        (lease_id, lease_expires, now, row['job_id']))
                    self._db.execute(
                        'UPDATE agents SET last_seen_at=? WHERE agent_id=?',
                        (now, agent_id))
                    self._db.commit()
                    return self._job_dict(self._job_row(row['job_id']))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(timeout=remaining)

    def _expire_locked(self, now):
        """投入期限切れの pending を timeout 失敗に落とす。"""
        self._db.execute(
            "UPDATE agent_jobs SET status='failed', updated_at=?,"
            ' result_json=? WHERE status=\'pending\' AND expires_at IS NOT NULL'
            ' AND expires_at<=?',
            (now, _canonical({'operation': None, 'ok': False, 'data': {},
                               'error': {'kind': 'timeout',
                                         'message': 'job expired before delivery'}}),
             now))
        self._db.commit()

    def mark_running(self, agent_id, job_id, lease_id=None):
        with self._lock:
            row = self._owned_job(agent_id, job_id, lease_id)
            if row['status'] in ('leased', 'running'):
                self._db.execute(
                    "UPDATE agent_jobs SET status='running', updated_at=?"
                    ' WHERE job_id=?', (self._now(), job_id))
                self._db.commit()
                row = self._job_row(job_id)
            return self._job_dict(row)

    def heartbeat(self, agent_id, job_id=None, lease_id=None,
                  agent_version=None, lease_seconds=None):
        """生存報告。job_id 指定時はleaseを延長し、キャンセル要求を返す。"""
        now = self._now()
        with self._lock:
            agent = self._agent_row(agent_id)
            if agent is None:
                raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
            if agent['revoked_at'] is not None:
                raise AgentError('rejected', 'agent is revoked')
            self._db.execute(
                'UPDATE agents SET last_seen_at=?, agent_version=COALESCE(?,agent_version)'
                ' WHERE agent_id=?', (now, agent_version, agent_id))
            cancel_requested = False
            lease_expires_at = None
            if job_id:
                row = self._owned_job(agent_id, job_id, lease_id)
                cancel_requested = bool(row['cancel_requested'])
                if row['status'] in ('leased', 'running'):
                    lease_expires_at = now + (lease_seconds or self.lease_seconds)
                    self._db.execute(
                        'UPDATE agent_jobs SET lease_expires_at=?, updated_at=?'
                        ' WHERE job_id=?', (lease_expires_at, now, job_id))
            self._db.commit()
            return {'ok': True, 'server_time': now,
                    'cancel_requested': cancel_requested,
                    'lease_expires_at': lease_expires_at,
                    'protocol_version': PROTOCOL_VERSION}

    # -- 結果受領・キャンセル -------------------------------------------------
    def _owned_job(self, agent_id, job_id, lease_id=None):
        row = self._job_row(job_id)
        if row is None or row['agent_id'] != agent_id:
            raise AgentError('not_found', 'unknown job: ' + str(job_id))
        if lease_id is not None and row['lease_id'] is not None \
                and row['lease_id'] != lease_id \
                and row['status'] in ('leased', 'running') \
                and (row['lease_expires_at'] or 0) > self._now():
            raise AgentError('conflict', 'stale lease')
        return row

    def report_result(self, agent_id, job_id, result, lease_id=None):
        """結果を受領する。最初の結果が正となり、再報告は既存結果を返す（冪等）。"""
        with self._cond:
            agent = self._agent_row(agent_id)
            if agent is None:
                raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
            if agent['revoked_at'] is not None:
                raise AgentError('rejected', 'agent is revoked')
            row = self._owned_job(agent_id, job_id, lease_id)
            if row['result_json']:
                job = self._job_dict(row, include_result=True)
                job['duplicate'] = True
                return job
            normalized = normalize_result(row['operation'], result)
            if len(_canonical(normalized).encode('utf-8')) > MAX_RESULT_BYTES:
                raise AgentError('rejected', 'result too large')
            now = self._now()
            if normalized['ok']:
                status = 'done'
            elif normalized['error']['kind'] == 'cancelled':
                status = 'cancelled'
            else:
                status = 'failed'
            self._db.execute(
                'UPDATE agent_jobs SET status=?, result_json=?, lease_id=NULL,'
                ' lease_expires_at=NULL, updated_at=? WHERE job_id=?',
                (status, _canonical(normalized), now, job_id))
            self._db.execute(
                'UPDATE agents SET last_seen_at=? WHERE agent_id=?', (now, agent_id))
            self._db.commit()
            self._cond.notify_all()
            job = self._job_dict(self._job_row(job_id), include_result=True)
            job['duplicate'] = False
            return job

    def request_cancel(self, job_id):
        """キャンセル要求。pending は即時 cancelled、実行中はフラグで伝達する。"""
        now = self._now()
        with self._cond:
            row = self._job_row(job_id)
            if row is None:
                raise AgentError('not_found', 'unknown job: ' + str(job_id))
            if row['status'] == 'pending':
                result = {'operation': row['operation'], 'ok': False, 'data': {},
                          'error': {'kind': 'cancelled',
                                    'message': 'cancelled before delivery'}}
                self._db.execute(
                    "UPDATE agent_jobs SET status='cancelled', cancel_requested=1,"
                    ' result_json=?, updated_at=? WHERE job_id=?',
                    (_canonical(result), now, job_id))
            elif row['status'] in ('leased', 'running'):
                self._db.execute(
                    'UPDATE agent_jobs SET cancel_requested=1, updated_at=?'
                    ' WHERE job_id=?', (now, job_id))
            self._db.commit()
            self._cond.notify_all()
            return self._job_dict(self._job_row(job_id), include_result=True)

    # -- 参照 -----------------------------------------------------------------
    def get_job(self, job_id):
        with self._lock:
            row = self._job_row(job_id)
            if row is None:
                raise AgentError('not_found', 'unknown job: ' + str(job_id))
            return self._job_dict(row, include_result=True)

    def get_result(self, operation_id):
        """操作IDによる冪等性参照。結果があれば返し、なければ None。"""
        with self._lock:
            row = self._db.execute(
                'SELECT result_json FROM agent_jobs WHERE operation_id=?',
                (str(operation_id),)).fetchone()
        if row is None or not row['result_json']:
            return None
        return json.loads(row['result_json'])

    def list_jobs(self, agent_id=None, status=None, limit=100):
        query = 'SELECT * FROM agent_jobs WHERE 1=1'
        params = []
        if agent_id:
            query += ' AND agent_id=?'
            params.append(agent_id)
        if status:
            if status not in JOB_STATUSES:
                raise AgentError('rejected', 'unknown status: ' + str(status))
            query += ' AND status=?'
            params.append(status)
        query += ' ORDER BY created_at DESC LIMIT ?'
        params.append(max(1, min(int(limit), 1000)))
        with self._lock:
            rows = self._db.execute(query, params).fetchall()
        return [self._job_dict(row, include_result=True) for row in rows]

    def close(self):
        with self._lock:
            self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


# 統合時に integration.py へ配線する想定エンドポイント（本モジュールでは未実装）。
# 認証は Authorization: Bearer <agent token> + X-Agent-Id: <agent_id>。
# 監督AI向けMCP共通キーとは経路・認証を分けること（設計書 §5.2/§5.3）。
ENDPOINT_PLAN = (
    'POST /api/v1/agent/poll        {wait_seconds, agent_version} -> {job|null}   (next_job)',
    'POST /api/v1/agent/heartbeat   {job_id?, lease_id?, agent_version} -> {cancel_requested, lease_expires_at}',
    'POST /api/v1/agent/jobs/{job_id}/running {lease_id} -> {job}                (mark_running)',
    'POST /api/v1/agent/jobs/{job_id}/result  {lease_id, result} -> {job}        (report_result)',
)
