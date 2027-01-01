"""ジョブの投入とlease貸出。

役割: 固定操作ジョブの冪等な投入、leaseによる二重実行防止、
long-polling、heartbeatによるlease延長。結果記録済みの操作を
再実行させないこと、lease期限切れの再貸出に上限があることが
安全上の要点（上限到達分の確定は storage 側）。
"""
import time
import uuid

from .protocol import (MAX_ARGS_BYTES, OPERATIONS, PROTOCOL_VERSION,
                       AgentError, _canonical)

# チャットの読取が付ける操作IDの頭（実行能力設計 §131）。
READING = 'studio-chat-reading:'
READING_DAYS = 7  # 対象PCが、受領の返事を受け取れずに送り直してくる間は行を残す


class QueueMixin:
    """AgentServer に組み込む投入・貸出まわりのメソッド群。"""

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
    def next_job(self, agent_id, wait_seconds=0, lease_seconds=None,
                 agent_version=None):
        """次のジョブをleaseして返す。なければ None。

        wait_seconds > 0 の場合は条件変数で long-polling する。
        lease中のジョブは他へ貸し出さない（二重実行防止）。
        lease期限切れの leased/running は再貸出するが、結果記録済みの
        ジョブ（done/failed/cancelled）は決して再貸出しない。
        polling 自体が生存報告なので、ジョブが無い空キューでも
        last_seen_at（と agent_version）を更新する。更新しないと
        待機中のエージェントが online=False のままになる。
        """
        if not isinstance(agent_version, str) or len(agent_version) > 64:
            agent_version = None
        deadline = time.monotonic() + max(0.0, float(wait_seconds or 0))
        with self._cond:
            while True:
                agent = self._agent_row(agent_id)
                if agent is None:
                    raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
                if agent['revoked_at'] is not None:
                    raise AgentError('rejected', 'agent is revoked')
                now = self._now()
                # 空キューでも生存を記録する（失効・不明は上で拒否済み）。
                self._db.execute(
                    'UPDATE agents SET last_seen_at=?,'
                    ' agent_version=COALESCE(?,agent_version)'
                    ' WHERE agent_id=?', (now, agent_version, agent_id))
                self._db.commit()
                self._expire_locked(now)
                # 上限到達ジョブは再貸出せず failed(unknown) で確定し、
                # 後続の pending ジョブの貸出を妨げないようにする。
                self._sweep_exhausted_locked(now, agent_id=agent_id)
                row = self._db.execute(
                    'SELECT * FROM agent_jobs WHERE agent_id=? AND result_json IS NULL'
                    ' AND attempts<?'
                    " AND (status='pending'"
                    "      OR (status IN ('leased','running')"
                    '          AND lease_expires_at<=?))'
                    ' ORDER BY created_at LIMIT 1',
                    (agent_id, self.max_attempts, now)).fetchone()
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
                    # long-polling で待った分も生存として記録してから返す。
                    self._db.execute(
                        'UPDATE agents SET last_seen_at=? WHERE agent_id=?',
                        (self._now(), agent_id))
                    self._db.commit()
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
                                         'message': '対象PCにつながらないまま期限が'
                                                    '過ぎたので、動かしていません'}}),
             now))
        self._db.commit()

    def mark_running(self, agent_id, job_id, lease_id=None):
        with self._lock:
            agent = self._agent_row(agent_id)
            if agent is None:
                raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
            if agent['revoked_at'] is not None:
                # 失効後に受け付けるのは既存leaseの結果記録だけ。
                raise AgentError('rejected', 'agent is revoked')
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
