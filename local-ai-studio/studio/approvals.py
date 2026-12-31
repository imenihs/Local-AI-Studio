# -*- coding: utf-8 -*-
"""承認要求の保管と、承認された操作の一回だけの実行（§72、D-02）。

実行前確認が要る操作は、ここへ承認要求として登録する。実行してよいのは
ログインした本人が承認窓口（approvals_api）で決定したときだけで、
会話の文面・モデルの confirm=true・共有キーは根拠にならない。

- 実行する内容は要求の時点でサーバが保持し、承認後にそのまま1回実行する。
  モデルに同じ引数を作り直させないので、提示と実行がずれない。
- 引数の本文はメモリだけに置き、DBには digest・要約・状態・決定の証跡を
  残す。再起動で本文は失われるため、未実行の要求は「再起動で失効」になる。
- 状態の遷移はDBの条件付き更新で行い、同時に承認されても1回しか進まない。
- 実行の直前に、認可の版・対象の状態・チャットの存在を照合し直す。
- 終わった要求の記録は、監査ログと同じ保持日数で消す（§85）。
- 「まとめて」を選んだ間の要求は、承認待ちにせず実行へ進める（§93、
  approval_ranges.py）。実行の手順と照合は、1回ずつの承認と同じ。
"""
import asyncio
import hashlib
import inspect
import json
import threading
import time
import uuid
from contextlib import closing

from . import request_trace
from .approval_context import (ApprovalError, approved_operation,
                               is_human_session)
from .approval_ranges import (SPANS, RangeGrants, RangeMixin,
                              shown_target)
from .capability_principals import (current_principal_ids,
                                    use_principal_ids)
from .tool_lanes import EXTERNAL_SECONDS, LANES, NoResponse

# 単発承認の有効期限（機能別認可設計 §5 の既定）。
TTL_SECONDS = 300
OPEN_STATES = ('pending', 'approved', 'running')
STATUS_LABELS = {
    'pending': '承認待ち',
    'approved': '承認済み（開始待ち）',
    'running': '実行中',
    'executed': '承認済み・実行した',
    'failed': '承認済み・失敗した',
    'denied': '拒否した（未実行）',
    'expired': '期限切れ（未実行）',
    'invalidated': '失効（未実行）',
    'cancelled': '取消（未実行）',
    'interrupted': '再起動で失効（未実行）',
    'unknown': '結果不明（終わったか確認できない）',
}
# 結果の全文を保持する件数と、DBへ残す抜粋の文字数。抜粋はチャットの
# ツール結果表示（engine）と同じ2000字で、超えたことは明示する。
_KEEP_RESULTS = 50
_RESULT_EXCERPT = 2000


def call_digest(tool, args, connection=None):
    """操作名と引数全体（confirm を除く）のdigest。"""
    payload = {'tool': tool, 'connection': connection,
               'args': {k: v for k, v in (args or {}).items()
                        if k != 'confirm'}}
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, ensure_ascii=False,
        default=str).encode('utf-8')).hexdigest()


def readable(value, indent=''):
    """引数を承認者が読める文章にする。改行は改行のまま見せる。"""
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            text = readable(item, indent + '  ')
            joiner = '\n' if '\n' in text or isinstance(
                item, (dict, list)) else ' '
            lines.append(indent + str(key) + ':' + joiner + (
                text if joiner == '\n' else text.strip()))
        return '\n'.join(lines)
    if isinstance(value, (list, tuple)):
        return '\n'.join(
            indent + '- ' + readable(item, indent + '  ').strip()
            for item in value) or indent + '（なし）'
    return '\n'.join(indent + line for line in str(value).split('\n'))


def _candidate_state(jobs, job_id):
    row = jobs.get(job_id)
    return {'job_status': row.get('status'),
            'diff_hash': (row.get('result') or {}).get('diff_hash')}


def target_state(tool, args, jobs, git_for):
    """実行時に変わっていてはいけない対象の状態と、表示用の内容を返す。

    候補操作は候補の差分、git書込はHEAD・送り先・コミット対象の中身を
    束縛する。戻り値は (状態dict, 表示用の本文)。
    """
    if tool in ('approve_candidate_job', 'reject_candidate_job',
                'run_candidate_tests', 'retry_development_job',
                'rollback_candidate_job'):
        return _candidate_state(jobs, args['id']), ''
    if tool == 'run_isolated_command' and args.get('candidate_id'):
        return _candidate_state(jobs, args['candidate_id']), ''
    if tool in ('git_commit', 'git_fetch', 'git_pull', 'git_push',
                'git_revert'):
        return git_for(args.get('workspace')).approval_state(
            tool, args.get('commit') if tool == 'git_revert'
            else args.get('paths'))
    return {}, ''


class ApprovalService(RangeMixin):
    """承認要求の登録・決定・実行。1プロセスに1つだけ作る。"""

    def __init__(self, db, config, clean=None, audit=None, grants=None,
                 retention_days=None, roles=None):
        self.db = db
        self.config = config
        self.clean_text = clean or (lambda text: text)
        self.audit = audit
        self.grants = grants
        # 保持日数を返す関数。渡されなければ、記録を消さない。
        self.retention_days = retention_days
        self._lock = threading.RLock()
        self._live = {}
        self._results = {}
        self._tasks = set()
        with closing(db()) as c:
            c.execute(
                'CREATE TABLE IF NOT EXISTS approval_requests('
                ' id TEXT PRIMARY KEY, entry TEXT NOT NULL,'
                ' owner_id TEXT, chat_id TEXT, turn_id TEXT,'
                ' tool TEXT NOT NULL, operation_id TEXT,'
                ' resources TEXT NOT NULL, digest TEXT NOT NULL,'
                ' summary TEXT NOT NULL, state TEXT NOT NULL,'
                ' revision TEXT NOT NULL, created REAL NOT NULL,'
                ' expires REAL NOT NULL, status TEXT NOT NULL,'
                ' decided_at REAL, decided_by TEXT, finished REAL,'
                ' reason TEXT, result TEXT, range_id TEXT)')
            if 'range_id' not in {r[1] for r in c.execute(
                    'PRAGMA table_info(approval_requests)')}:
                c.execute('ALTER TABLE approval_requests'
                          ' ADD COLUMN range_id TEXT')
            if request_trace.FIELD not in {r[1] for r in c.execute(
                    'PRAGMA table_info(approval_requests)')}:
                c.execute('ALTER TABLE approval_requests'
                          ' ADD COLUMN http_request_id TEXT')
            c.execute('CREATE INDEX IF NOT EXISTS approval_requests_status'
                      ' ON approval_requests(status, created)')
            # 本文はメモリにしか無いので、前回の未実行分は実行できない。
            # 実行中だったものは、終わったかどうかを断定しない。
            c.execute("UPDATE approval_requests SET status='interrupted',"
                      " finished=?, reason='Studioが再起動したため失効しました'"
                      " WHERE status IN ('pending','approved')",
                      (time.time(),))
            c.execute("UPDATE approval_requests SET status='unknown',"
                      " finished=?, reason='実行中にStudioが再起動しました。"
                      "対象の状態を確認してください' WHERE status='running'",
                      (time.time(),))
            c.commit()
        self.ranges = RangeGrants(db, roles)
        self._prune()

    # --- 補助 ---
    def _prune(self):
        """保持日数を過ぎた、終わった要求だけを消す（§85）。

        決定の証跡は監査ログにもあり、どちらも同じ日数で消える。日数を
        読めないときは消さない。消せなくても、承認の受付は止めない。
        """
        if self.retention_days is None:
            return
        try:
            cutoff = time.time() - self.retention_days() * 86400
            with closing(self.db()) as c:
                c.execute(
                    'DELETE FROM approval_requests WHERE status NOT IN (%s)'
                    ' AND COALESCE(finished, created)<?'
                    % ','.join('?' * len(OPEN_STATES)),
                    (*OPEN_STATES, cutoff))
                c.commit()
        except Exception:
            return

    def _clean(self, value):
        # 鍵などの値を伏せる。構造は保ち、文字列だけを通す。
        if isinstance(value, str):
            return self.clean_text(value)
        if isinstance(value, dict):
            return {str(k): self._clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._clean(v) for v in value]
        return value

    def revision(self, scope):
        """認可の版。開発設定・ロール・割当のどれかが変われば変わる。"""
        owner = getattr(scope, 'owner_id', None)
        granted = sorted(self.grants(owner)) \
            if self.grants is not None and owner else []
        return hashlib.sha256(json.dumps(
            {'development': (self.config or {}).get('development'),
             'role': getattr(scope, 'role', None), 'owner': owner,
             'grants': granted},
            sort_keys=True, ensure_ascii=False,
            default=str).encode('utf-8')).hexdigest()

    def _move(self, request_id, before, after, **values):
        """状態を条件付きで進める。先に別の遷移があれば False。"""
        columns = ''.join(', %s=?' % key for key in values)
        with closing(self.db()) as c:
            changed = c.execute(
                'UPDATE approval_requests SET status=?' + columns
                + ' WHERE id=? AND status=?',
                (after, *values.values(), request_id, before)).rowcount
            c.commit()
        if changed and after not in OPEN_STATES:
            with self._lock:
                self._live.pop(request_id, None)
        return bool(changed)

    def withdraw(self, chat_id, reason):
        """まだ決めていない承認を取り下げる（§119）。始まった操作は止めない。"""
        with closing(self.db()) as c:
            rows = c.execute(
                "SELECT id FROM approval_requests WHERE chat_id=?"
                " AND status='pending'", (chat_id,)).fetchall()
        for row in rows:
            if self._move(row['id'], 'pending', 'cancelled',
                          finished=time.time(), reason=reason):
                self._record_audit('approval_withdrawn',
                                   self._row(row['id']), 'cancelled')

    def _expire(self):
        now = time.time()
        with closing(self.db()) as c:
            rows = c.execute(
                "SELECT id,status FROM approval_requests WHERE expires<=?"
                " AND (status='pending' OR"
                # 許可で通ったのに、呼び出し側が先に切れて始まらなかったもの。
                " (status='approved' AND range_id IS NOT NULL))",
                (now,)).fetchall()
        for row in rows:
            self._move(row['id'], row['status'], 'expired', finished=now,
                       reason='有効期限（%d秒）が過ぎました' % TTL_SECONDS)

    def _row(self, request_id):
        with closing(self.db()) as c:
            row = c.execute('SELECT * FROM approval_requests WHERE id=?',
                            (str(request_id),)).fetchone()
        return dict(row) if row else None

    def _record_audit(self, event, row, status, detail=None):
        if self.audit is None:
            return
        self.audit.record(
            event, row['operation_id'] or row['tool'], status=status,
            target=', '.join(json.loads(row['resources'])) or None,
            detail='request=%s tool=%s%s' % (
                row['id'], row['tool'], ' ' + detail if detail else ''))

    def public(self, row, principal=None, content=False):
        """窓口・MCP・チャットへ返す共通の形。"""
        record = {key: row[key] for key in (
            'id', 'entry', 'chat_id', 'tool', 'operation_id', 'digest',
            'created', 'expires', 'status', 'decided_at', 'decided_by',
            'finished', 'reason', 'range_id', request_trace.FIELD)}
        record['status_label'] = STATUS_LABELS.get(
            row['status'], row['status'])
        record['resources'] = json.loads(row['resources'])
        record['summary'] = json.loads(row['summary'])
        record['target_state'] = json.loads(row['state'])
        if row['status'] == 'pending':
            record['expires_in_seconds'] = max(
                0, int(row['expires'] - time.time()))
        with self._lock:
            result = self._results.get(row['id'])
            live = self._live.get(row['id'])
        if result is None and row['result']:
            result = json.loads(row['result'])
        record['result'] = result
        if row['status'] == 'pending' and live and live['range']:
            # まとめて許可できる操作だけに付ける。固定する対象も見せる。
            record['range'] = {
                'target': self._clean(shown_target(live['range']['target'])),
                'shared': row['owner_id'] is None}
        if principal is not None:
            record['can_decide'] = (row['status'] == 'pending'
                                    and self.can_decide(row, principal))
        if content:
            # 承認者に実際の引数を見せる。省略すると、見えない部分を
            # 承認させることになるので、切り詰めない。
            record['content'] = live['content'] if live else None
        return record

    # --- 可視範囲と決定権 ---
    @staticmethod
    def visible(row, scope):
        if scope.unrestricted:
            return True
        if scope.kind != 'user' or scope.owner_id is None:
            return False
        if row['owner_id'] is None:
            # 共有キー・MCPからの要求は所有者がいない。管理者が扱う。
            return scope.role == 'admin'
        return row['owner_id'] == scope.owner_id

    @staticmethod
    def can_decide(row, principal):
        """決定できるのは要求した本人。所有者なしの要求は管理者。"""
        if not is_human_session(principal):
            return False
        if row['owner_id'] is None:
            return principal.get('role') == 'admin'
        return row['owner_id'] == principal['user_id']

    # --- 登録・照会 ---
    def request(self, *, entry, scope, tool, args, summary, run,
                operation_id=None, resources=(), state=None, content='',
                chat_id=None, turn_id=None, connection=None,
                source=None, target=None):
        """承認要求を登録し、公開形で返す。実行はしない。

        state は「今の対象の状態」を返す関数。run は承認後に呼ぶ関数で、
        対象の状態を1つ受け取る。source はどのチャット・接続からかで、
        target は「まとめて許可するときに固定する対象」を返す関数。
        """
        digest = call_digest(tool, args, connection)
        current = state() if state is not None else {}
        revision = self.revision(scope)
        plan = self._range_plan(
            source, target and (lambda: target(current)), tool)
        self._prune()
        with self._lock:
            self._expire()
            existing = self._same_request(
                entry, scope, chat_id, turn_id, digest)
            if existing is not None:
                same = (json.loads(existing['state']) == current
                        and existing['revision'] == revision)
                if same or existing['status'] in (
                        'approved', 'running', 'denied'):
                    return self.public(existing)
                # 提示した後に対象か設定が変わった。古い提示は使わない
                # （実行済みの要求なら遷移せず、新しい要求を作るだけ）。
                self._move(existing['id'], 'pending', 'invalidated',
                           finished=time.time(),
                           reason='対象または権限設定が変わったため、'
                                  '新しい承認要求へ置き換えました')
            now = time.time()
            row = {
                'id': uuid.uuid4().hex, 'entry': entry,
                'owner_id': getattr(scope, 'owner_id', None),
                'chat_id': chat_id, 'turn_id': turn_id, 'tool': tool,
                'operation_id': operation_id,
                'resources': json.dumps(list(resources),
                                        ensure_ascii=False),
                'digest': digest,
                'summary': json.dumps(self._clean(summary),
                                      ensure_ascii=False, default=str),
                'state': json.dumps(current, ensure_ascii=False,
                                    default=str),
                'revision': revision, 'created': now,
                'expires': now + TTL_SECONDS, 'status': 'pending',
                request_trace.FIELD: request_trace.current()}
            self._live[row['id']] = {
                'scope': scope, 'state': state, 'run': run,
                'content': self._clean(content), 'range': plan,
                'principals': current_principal_ids()}
            try:
                with closing(self.db()) as c:
                    c.execute(
                        'INSERT INTO approval_requests(%s) VALUES (%s)' % (
                            ','.join(row), ','.join('?' * len(row))),
                        tuple(row.values()))
                    c.commit()
            except BaseException:
                self._live.pop(row['id'], None)
                raise
        row = self._row(row['id'])
        try:
            self._record_audit('approval_requested', row, 'pending')
        except Exception:
            pass  # 提示だけなら無害。決定時の監査で止める。
        self._pass_by_range(row, plan)
        return self.public(self._row(row['id']))

    def _same_request(self, entry, scope, chat_id, turn_id, digest):
        """同じ内容の要求があればその行を返し、承認カードを増やさない。

        未完了のものに加え、同じ応答の中で決着した要求も返す。拒否した
        直後にモデルが同じ操作を頼み直し、カードが出続けるのを防ぐ。
        """
        with closing(self.db()) as c:
            row = c.execute(
                'SELECT * FROM approval_requests WHERE entry=?'
                ' AND owner_id IS ? AND chat_id IS ? AND digest=?'
                ' ORDER BY created DESC, rowid DESC LIMIT 1',
                (entry, getattr(scope, 'owner_id', None), chat_id,
                 digest)).fetchone()
        if row is None:
            return None
        if row['status'] in OPEN_STATES or (
                turn_id is not None and row['turn_id'] == turn_id
                and row['status'] in ('executed', 'failed', 'denied')):
            return dict(row)
        return None

    def get(self, request_id, scope, principal=None, content=False):
        self._expire()
        row = self._row(request_id)
        if row is None or not self.visible(row, scope):
            raise ApprovalError(404, 'APPROVAL_NOT_FOUND',
                                '承認要求が見つかりません')
        return self.public(row, principal, content)

    def list(self, scope, principal=None, chat_id=None, open_only=False,
             limit=50):
        self._expire()
        clauses, values = ['1=1'], []
        if not scope.unrestricted:
            if scope.kind != 'user' or scope.owner_id is None:
                return []
            clauses.append('(owner_id=? OR (owner_id IS NULL AND ?))')
            values += [scope.owner_id, scope.role == 'admin']
        if chat_id is not None:
            clauses.append('chat_id=?')
            values.append(chat_id)
        if open_only:
            clauses.append("status IN ('pending','approved','running')")
        with closing(self.db()) as c:
            rows = c.execute(
                'SELECT * FROM approval_requests WHERE '
                + ' AND '.join(clauses)
                + ' ORDER BY created DESC, rowid DESC LIMIT ?',
                (*values, max(1, min(200, int(limit))))).fetchall()
        return [self.public(dict(row), principal) for row in rows]

    # --- 決定と実行 ---
    def decide(self, request_id, decision, digest, principal, span=None):
        """本人の決定を記録する。承認なら呼び出し側が start() を呼ぶ。

        span は「まとめて」の期限（hour・today）。None なら今回だけ。
        """
        if not is_human_session(principal):
            raise ApprovalError(
                403, 'HUMAN_SESSION_REQUIRED',
                '承認・拒否は、ユーザー名とパスワードでログインした本人'
                'だけが行えます（接続キーでは決定できません）')
        if decision not in ('approve', 'deny'):
            raise ApprovalError(400, 'INVALID_DECISION',
                                'decision は approve か deny です')
        self._expire()
        row = self._row(request_id)
        if row is None or not self.can_decide(row, principal):
            raise ApprovalError(404, 'APPROVAL_NOT_FOUND',
                                '承認要求が見つかりません')
        if not isinstance(digest, str) or digest != row['digest']:
            raise ApprovalError(
                409, 'APPROVAL_CONTENT_MISMATCH',
                '表示していた内容と承認要求が一致しません。'
                '表示を更新して確認し直してください')
        with self._lock:
            live = self._live.get(request_id)
        plan = live['range'] if live else None
        if span is not None and (
                span not in SPANS or decision != 'approve' or not plan):
            raise ApprovalError(
                400, 'INVALID_RANGE',
                'この操作は、まとめて許可できません。「今回だけ」を選んで'
                'ください')
        now = time.time()
        after = 'approved' if decision == 'approve' else 'denied'
        values = {'decided_at': now, 'decided_by': principal['user_id']}
        if after == 'denied':
            values.update(finished=now, reason='本人が拒否しました')
        if not self._move(request_id, 'pending', after, **values):
            latest = self._row(request_id)
            raise ApprovalError(
                409, 'APPROVAL_ALREADY_CLOSED',
                'この承認要求は既に「%s」です' % STATUS_LABELS.get(
                    latest['status'], latest['status']))
        row = self._row(request_id)
        try:
            self._record_audit('approval_decided', row, after,
                               'by=' + principal['user_id'])
        except Exception as e:
            if after == 'approved':
                # 証跡を残せない承認では実行しない。
                self._move(request_id, 'approved', 'failed',
                           finished=time.time(),
                           reason='監査ログへ記録できないため実行していません: '
                           + (str(e) or type(e).__name__)[:300])
                span = None
        problem = self._grant_range(row, plan, span, principal) \
            if span is not None else None
        record = self.public(self._row(request_id), principal)
        return {**record, 'range_error': problem} if problem else record

    def start(self, request_id):
        """承認済みの操作を背景で開始する。イベントループ上で呼ぶ。"""
        task = asyncio.get_running_loop().create_task(
            self.execute(request_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _precheck(self, row, live):
        """実行直前の照合。問題があれば (状態, 理由) を返す。"""
        if live is None:
            return 'interrupted', '承認した内容が残っていないため失効しました'
        if row['chat_id']:
            with closing(self.db()) as c:
                chat = c.execute('SELECT owner_id FROM chats WHERE id=?',
                                 (row['chat_id'],)).fetchone()
            if chat is None:
                return 'cancelled', 'チャットが削除されたため取り消しました'
        if self.revision(live['scope']) != row['revision']:
            return 'invalidated', '権限設定が提示後に変わったため失効しました'
        current = live['state']() if live['state'] is not None else {}
        if current != json.loads(row['state']):
            return ('invalidated',
                    '対象の状態が提示後に変わったため失効しました。'
                    '新しい内容で依頼し直してください')
        return None

    async def execute(self, request_id):
        """承認済みの要求を照合し、1回だけ実行して結果を残す。"""
        row = self._row(request_id)
        with self._lock:
            live = self._live.get(request_id)
        # 実行中の共通判定は、承認者ではなく要求した主体で行う。
        # 作った記録には、承認した通信ではなく、頼んだ通信の番号を残す。
        with use_principal_ids(live['principals'] if live else []), \
                request_trace.use(row[request_trace.FIELD]), \
                approved_operation(row['operation_id']):
            try:
                problem = await LANES.run(
                    'work', '承認の照合', self._precheck, row, live,
                    limit=EXTERNAL_SECONDS)
            except Exception as e:
                problem = ('failed', '実行前の照合に失敗したため実行して'
                           'いません: ' + (str(e) or type(e).__name__)[:500])
            if problem is not None:
                self._finish(row, 'approved', problem[0], problem[1], None)
                return
            # ここで一回消費する。先に進んだ実行があれば何もしない。
            begun, refused = self._begin(row)
            if refused:
                self._finish(row, 'approved', 'invalidated', refused, None)
            if not begun:
                return
            result, reason, status = None, None, 'executed'
            try:
                bound = json.loads(row['state'])
                if inspect.iscoroutinefunction(live['run']):
                    result = await live['run'](bound)
                else:
                    # 承認後の処理は背景で待つので、時間では打ち切らない。
                    result = await LANES.run(
                        'work', row['tool'], live['run'], bound, limit=None)
                if isinstance(result, dict) and result.get('error'):
                    status, reason = 'failed', str(result['error'])[:1000]
            except asyncio.CancelledError:
                self._finish(row, 'running', 'unknown',
                             '実行が中断されました。対象の状態を確認して'
                             'ください', None)
                raise
            except NoResponse as e:
                # 続いている可能性があるものを、失敗とは断定しない。
                status, reason = 'unknown', str(e)
            except Exception as e:
                status = 'failed'
                reason = (str(e) or type(e).__name__)[:1000]
            self._finish(row, 'running', status, reason, result)

    def _finish(self, row, before, status, reason, result):
        reason = self._clean(reason) if reason else None
        excerpt = None
        if result is not None:
            result = self._clean(result)
            text = json.dumps(result, ensure_ascii=False, default=str)
            excerpt = text if len(text) <= _RESULT_EXCERPT else json.dumps(
                {'excerpt': text[:_RESULT_EXCERPT], 'truncated': True,
                 'total_chars': len(text),
                 'note': '全文は保持していません（先頭だけを記録）'}, ensure_ascii=False)
            with self._lock:
                self._results[row['id']] = result
                while len(self._results) > _KEEP_RESULTS:
                    self._results.pop(next(iter(self._results)))
        self._move(row['id'], before, status, finished=time.time(),
                   reason=reason, result=excerpt)
        try:
            self._record_audit('approval_finished', row, status, reason)
        except Exception as e:
            # 実行は済んでいるので、記録の失敗を結果側へ残す。
            with closing(self.db()) as c:
                c.execute(
                    'UPDATE approval_requests SET reason=? WHERE id=?',
                    (((reason + ' / ') if reason else '')
                     + '監査ログの記録に失敗: '
                     + (str(e) or type(e).__name__)[:300], row['id']))
                c.commit()
