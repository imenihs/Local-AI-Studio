# -*- coding: utf-8 -*-
"""まとめての許可（機能別認可設計 §93、設計ID D-02）。

承認カードで「1時間まとめて」「今日のうちはまとめて」を選んだときの記録と、
使えるかどうかの判定。決めるのは承認窓口（approvals.py）で、ここは窓口からだけ
使う。迷ったら「許可は無い」に倒し、いつもの承認待ちに戻す。

- まとめられる操作は VARIES に書いたものだけ。書いた引数だけが変わってよく、
  ほかの引数と、対象・ブランチ・送り先が1つでも違えば当たらない。
- 同じチャット（MCPは同じ接続）からの要求にだけ効く。
"""
import asyncio
import hashlib
import json
import time
import uuid
from contextlib import closing

from .approval_context import ApprovalError, is_human_session
from .tool_lanes import LANES

SPANS = ('hour', 'today')
_DAY = 86400
# 送り先がこれらか、リモートの既定ブランチなら、pushをまとめさせない。
PROTECTED_BRANCHES = ('main', 'master')

_PATCH = frozenset({
    'goal', 'plan', 'acceptance', 'files', 'new_files', 'ranges', 'patches',
    'parent_job_id', 'instruction_decisions', 'client_request_id',
    'work_id'})
VARIES = {
    'git_commit': {'paths', 'message'},
    'git_push': {'expected_head'},
    'git_fetch': set(), 'git_pull': set(),
    'submit_development_job': _PATCH, 'submit_supervisor_patch': _PATCH,
    'submit_candidate_patch': _PATCH,
    'retry_development_job': {'id', 'goal', 'overrides', 'work_id'},
    'run_candidate_tests': {'id', 'tests'}, 'reject_candidate_job': {'id', 'reason'},
    'cancel_development_job': {'id'},
    'ssh_operation': {'files', 'job_id', 'base_sha'},
    'run_isolated_command': {'command', 'paths', 'timeout_seconds',
                             'candidate_id', 'background', 'work_id'},
    'list_workspace_files': {'cursor', 'limit'},
    'search_workspace_text': {'terms', 'directory', 'max_hits', 'cursor'},
    'read_workspace_source': {'file', 'start', 'end'},
    'read_candidate_source': {'id', 'file', 'start', 'end'},
    'get_development_diff': {'id', 'offset', 'limit'},
    'git_status': set(), 'git_log': {'limit', 'path'},
    'git_diff': {'paths', 'staged', 'commit', 'offset', 'limit'},
}
_JOB_ID = frozenset(name for name, varies in VARIES.items() if 'id' in varies)
_SUBMITS = frozenset({'submit_development_job', 'submit_supervisor_patch',
                      'submit_candidate_patch', 'retry_development_job'})
_GIT_WRITES = frozenset({'git_commit', 'git_push', 'git_fetch', 'git_pull'})
# ジョブの記録のうち、受付の後に付いた項目。やり直しの比較から外す。
_RECORDED = frozenset({'base_hashes', 'retry_of', 'owner_id',
                       'owner_unreserved', 'local_rules_for',
                       'http_request_id', 'time_limit_seconds'})
# 作業フォルダーごと消すSSHの操作。
_SSH_REMOVES = frozenset({'remove_worktree', 'cleanup_expired_worktrees'})


def _filled(values):
    return {k: v for k, v in values.items() if v not in (None, '', [], {})}


def range_target(tool, args, state, resources, connection, jobs, git_for):
    """まとめて許可するときに固定する対象。まとめられない操作なら None。"""
    if tool not in VARIES:
        return None
    fixed = _filled({k: v for k, v in args.items()
                     if k != 'confirm' and k not in VARIES[tool]})
    content = args
    if tool in _JOB_ID:
        request = jobs.raw_request(args['id'])
        fixed['workspace'] = request.get('workspace') or 'self'
        if tool == 'retry_development_job':
            content = {**request, **(args.get('overrides') or {})}
            fixed.update(_filled({
                k: v for k, v in content.items()
                if k not in _PATCH and k not in _RECORDED}))
    if tool in _SUBMITS and (content.get('deleted_files')
                             or content.get('auto_promote')):
        return None  # ファイルを消す候補と、承認なしの反映
    if tool == 'ssh_operation':
        if args.get('operation') in _SSH_REMOVES:
            return None
    else:
        fixed.setdefault('workspace', 'self')
    if tool in _GIT_WRITES:
        if not state.get('branch'):
            return None
        fixed.update(_filled({k: state.get(k) for k in (
            'repository', 'branch', 'upstream', 'remote_url', 'push_urls')}))
        if tool == 'git_push' and (
                not state.get('upstream')
                or git_for(args.get('workspace')).push_is_protected()):
            return None
    return {'fixed': fixed, 'resources': sorted(set(resources)),
            'connection': connection}


def range_key(tool, target):
    return hashlib.sha256(json.dumps(
        [tool, target], sort_keys=True, ensure_ascii=False,
        default=str).encode('utf-8')).hexdigest()


def shown_target(target):
    """画面に出す分。リポジトリの場所は、登録名と同じことなので省く。"""
    return {k: v for k, v in target['fixed'].items() if k != 'repository'}


def span_end(span, now):
    """期限。「今日」は、このPCの時刻でその日の終わりまで。"""
    if span == 'hour':
        return now + 3600
    if span == 'today':
        day = time.localtime(now)
        return time.mktime((day.tm_year, day.tm_mon, day.tm_mday + 1,
                            0, 0, 0, 0, 0, -1))
    raise ValueError('範囲は hour か today です')


class RangeGrants:
    """まとめての許可の保管。roles は {利用者のID → 今のロール} を返す関数。

    roles が無いときは、決めた人が今も有効かを確かめられないので使わせない。
    """

    def __init__(self, db, roles=None, clock=time.time):
        self.db, self.roles, self.clock = db, roles, clock
        with closing(db()) as c:
            c.execute(
                'CREATE TABLE IF NOT EXISTS approval_ranges('
                ' id TEXT PRIMARY KEY, request_id TEXT NOT NULL,'
                ' owner_id TEXT, entry TEXT NOT NULL, source TEXT NOT NULL,'
                ' chat_id TEXT, tool TEXT NOT NULL, operation_id TEXT,'
                ' resources TEXT NOT NULL, key TEXT NOT NULL,'
                ' target TEXT NOT NULL, revision TEXT NOT NULL,'
                ' created REAL NOT NULL, set_at REAL NOT NULL,'
                ' expires REAL NOT NULL, decided_by TEXT NOT NULL,'
                ' decided_role TEXT NOT NULL, stopped REAL, reason TEXT)')
            c.commit()

    def row(self, ident):
        with closing(self.db()) as c:
            row = c.execute('SELECT * FROM approval_ranges WHERE id=?',
                            (str(ident),)).fetchone()
        return dict(row) if row else None

    def usable(self, row):
        """今も使えるか。読めない値や、つじつまの合わない時刻は使わない。"""
        now = self.clock()
        try:
            return (row['stopped'] is None
                    and row['created'] <= row['set_at'] <= now
                    < row['expires'] <= row['set_at'] + _DAY + 3600
                    and isinstance(json.loads(row['target']), dict)
                    and self.roles is not None
                    and self.roles(row['decided_by']) == row['decided_role'])
        except (KeyError, TypeError, ValueError):
            return False

    def find(self, owner_id, source, tool, key, revision):
        """この要求に当たる許可。権限や割当が変わっていたら終わらせる。"""
        with closing(self.db()) as c:
            rows = c.execute(
                'SELECT * FROM approval_ranges WHERE owner_id IS ?'
                ' AND source=? AND tool=? AND key=? AND stopped IS NULL'
                ' ORDER BY created DESC',
                (owner_id, source, tool, key)).fetchall()
        for row in map(dict, rows):
            if not self.usable(row):
                continue
            if row['revision'] == revision:
                return row
            self.end(row['id'], '権限の設定か割当が変わりました')
        return None

    def create(self, request, plan, span, principal):
        now = self.clock()
        row = {
            'id': uuid.uuid4().hex, 'request_id': request['id'],
            'owner_id': request['owner_id'], 'entry': request['entry'],
            'source': plan['source'], 'chat_id': request['chat_id'],
            'tool': request['tool'], 'operation_id': request['operation_id'],
            'resources': request['resources'], 'key': plan['key'],
            'target': json.dumps(plan['target'], ensure_ascii=False,
                                 default=str),
            'revision': request['revision'], 'created': now, 'set_at': now,
            'expires': span_end(span, now),
            'decided_by': principal['user_id'],
            'decided_role': principal['role']}
        with closing(self.db()) as c:
            c.execute('INSERT INTO approval_ranges(%s) VALUES (%s)' % (
                ','.join(row), ','.join('?' * len(row))),
                tuple(row.values()))
            c.commit()
        return self.row(row['id'])

    def move(self, ident, span):
        now = self.clock()
        with closing(self.db()) as c:
            c.execute('UPDATE approval_ranges SET set_at=?, expires=?'
                      ' WHERE id=? AND stopped IS NULL',
                      (now, span_end(span, now), ident))
            c.commit()
        return self.row(ident)

    def end(self, ident, reason):
        with closing(self.db()) as c:
            c.execute('UPDATE approval_ranges SET stopped=?, reason=?'
                      ' WHERE id=? AND stopped IS NULL',
                      (self.clock(), reason, ident))
            c.commit()
        return self.row(ident)

    def recent(self, chat_id=None):
        """使える許可と、この1日に終わった許可。"""
        with closing(self.db()) as c:
            rows = c.execute(
                'SELECT * FROM approval_ranges WHERE expires>?'
                + (' AND chat_id=?' if chat_id is not None else '')
                + ' ORDER BY created DESC LIMIT 100',
                (self.clock() - _DAY, *(
                    (chat_id,) if chat_id is not None else ()))).fetchall()
        return [dict(row) for row in rows]


class RangeMixin:
    """承認窓口のうち、まとめての許可を扱う部分。ApprovalService に合成する。"""

    # 実際に始まった要求だけを、使った回数に数える。
    _STARTED = ('running', 'executed', 'failed', 'unknown')

    def _range_plan(self, source, target, tool):
        """この要求をまとめられるなら、固定する対象を返す。"""
        if source is None or target is None or self.ranges.roles is None:
            return None
        try:
            found = target()
        except (KeyError, ValueError, OSError, RuntimeError):
            found = None  # 対象を確かめられないなら、まとめさせない。
        return None if found is None else {
            'source': source, 'target': found,
            'key': range_key(tool, found)}

    def _pass_by_range(self, row, plan):
        """当たる許可があれば、承認済みに進める。無ければ承認待ちのまま。"""
        grant = plan and self.ranges.find(
            row['owner_id'], plan['source'], row['tool'], plan['key'],
            row['revision'])
        if not grant:
            return
        if not self._move(row['id'], 'pending', 'approved',
                          decided_at=time.time(),
                          decided_by=grant['decided_by'],
                          range_id=grant['id']):
            return
        try:
            self._record_audit('approval_range_used', self._row(row['id']),
                               'approved', 'range=' + grant['id'])
        except Exception as e:
            # 証跡を残せないなら実行しない。
            self._move(row['id'], 'approved', 'failed', finished=time.time(),
                       reason='監査ログへ記録できないため実行していません: '
                       + (str(e) or type(e).__name__)[:300])

    def _grant_range(self, row, plan, span, principal):
        """承認と一緒に、まとめての許可を残す。作れなくても今回は実行する。"""
        try:
            grant = self.ranges.create(row, plan, span, principal)
            try:
                self._record_audit(
                    'approval_range_granted', row, span,
                    'range=%s by=%s' % (grant['id'], principal['user_id']))
            except Exception:
                self.ranges.end(grant['id'], '監査ログへ記録できませんでした')
                raise
        except Exception as e:
            return ('まとめての許可は作れませんでした。今回だけ実行します: '
                    + (str(e) or type(e).__name__)[:300])
        return None

    def _begin(self, row):
        """実行中へ進める。まとめての許可は、始める瞬間にもう一度確かめる。

        「やめる」と同じロックの中で行い、止めた後に始まらないようにする。
        戻り値は (始めたか, 始めない理由)。
        """
        with self._lock:
            if row['range_id']:
                grant = self.ranges.row(row['range_id'])
                if grant is None or not self.ranges.usable(grant):
                    return False, ('まとめての許可が終わったため、'
                                   '実行していません')
            return self._move(row['id'], 'approved', 'running'), None

    async def settle(self, request_id, scope, timeout):
        """まとめての許可で通った要求を実行し、終わるまで待つ。"""
        task = self.start(request_id)
        # 待ち切れなくても、実行は止めない。
        await asyncio.wait({task}, timeout=timeout)
        return await LANES.run('control', '承認要求の照会', self.get,
                               request_id, scope)

    # --- 一覧と変更 ---
    def _range_public(self, row, principal):
        active = self.ranges.usable(row)
        with closing(self.db()) as c:
            uses = c.execute(
                'SELECT count(*) FROM approval_requests WHERE range_id=?'
                ' AND status IN (%s)' % ','.join('?' * len(self._STARTED)),
                (row['id'], *self._STARTED)).fetchone()[0]
        try:
            target = shown_target(json.loads(row['target']))
        except (KeyError, TypeError, ValueError):
            target = {}
        return {
            'id': row['id'], 'entry': row['entry'], 'chat_id': row['chat_id'],
            'tool': row['tool'], 'target': self._clean(target),
            'created': row['created'],
            'expires': row['expires'], 'active': active, 'uses': uses,
            'shared': row['owner_id'] is None,
            'remaining_seconds': max(0, int(
                row['expires'] - self.ranges.clock())) if active else 0,
            'reason': None if active else row['reason'] or (
                '期限が来ました' if row['stopped'] is None
                and row['expires'] <= self.ranges.clock()
                else '決めた人の権限が変わりました'),
            'can_change': active and self.can_decide(row, principal or {})}

    def list_ranges(self, scope, principal=None, chat_id=None):
        return [self._range_public(row, principal)
                for row in self.ranges.recent(chat_id)
                if self.visible(row, scope)]

    def range_detail(self, ident, scope, principal=None):
        """1つの許可と、それで動いた操作。"""
        row = self.ranges.row(ident)
        if row is None or not self.visible(row, scope):
            raise ApprovalError(404, 'APPROVAL_NOT_FOUND',
                                'まとめての許可が見つかりません')
        with closing(self.db()) as c:
            rows = c.execute(
                'SELECT * FROM approval_requests WHERE range_id=?'
                ' ORDER BY created DESC LIMIT 200', (row['id'],)).fetchall()
        return {**self._range_public(row, principal),
                'requests': [self.public(dict(r)) for r in rows]}

    def change_range(self, ident, span, principal):
        """期限を変える。span が stop なら、やめる。"""
        if not is_human_session(principal):
            raise ApprovalError(
                403, 'HUMAN_SESSION_REQUIRED',
                'まとめての許可は、ユーザー名とパスワードでログインした'
                '本人だけが変えられます')
        if span not in (*SPANS, 'stop'):
            raise ApprovalError(400, 'INVALID_RANGE',
                                '期限は hour か today です')
        with self._lock:
            row = self.ranges.row(ident)
            if row is None or not self.can_decide(row, principal):
                raise ApprovalError(404, 'APPROVAL_NOT_FOUND',
                                    'まとめての許可が見つかりません')
            if not self.ranges.usable(row):
                raise ApprovalError(409, 'APPROVAL_ALREADY_CLOSED',
                                    'この許可は、もう終わっています')
            note = 'range=%s by=%s' % (ident, principal['user_id'])
            if span == 'stop':
                # 止めるのは安全側なので、記録できなくても止める。
                row = self.ranges.end(ident, 'やめました')
                try:
                    self._record_range('approval_range_stopped', row, note)
                except Exception:
                    pass
            else:
                self._record_range('approval_range_changed', row,
                                   note + ' span=' + span)
                row = self.ranges.move(ident, span)
        return self._range_public(row, principal)

    def _record_range(self, event, row, detail):
        self._record_audit(event, {**row, 'id': row['request_id']},
                           event.rsplit('_', 1)[-1], detail)


def range_outcome(record):
    """まとめての許可で動いた結果を、AIへ返す形にする。"""
    seen = {'approval_request_id': record['id'], 'approved_by_range': True}
    if record['status'] == 'executed':
        result = record['result']
        # これが無いと、モデルは「承認カードで決めてください」と伝えていた。
        seen['approval_note'] = (
            'The user had already permitted this for a limited time, so it '
            'went ahead without an approval card. Do not ask for approval; '
            'report the result.')
        return {**(result if isinstance(result, dict)
                   else {'result': result}), **seen}
    if record['status'] in ('approved', 'running'):
        return {'status': 'running', **seen, 'instruction':
                'Started under a time-limited approval. Do not resend it. '
                'Poll get_approval_request for the result.'}
    return {'error': record['reason'] or record['status_label'], **seen}
