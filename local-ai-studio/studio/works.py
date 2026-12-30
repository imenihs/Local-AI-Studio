# -*- coding: utf-8 -*-
"""作業: 1つの目的のために始めた委任・ジョブ・調査コマンドの、共通の受付。

自律作業設計 §113（設計ID AD-02）と §114（設計ID I-03）。

- どの入口（MCP・REST・開発画面・チャット）から始めても、同じ記録に入る。
- 状態は、始めたものの記録から毎回求める。作業の側に「完了」を書き込む口は
  作らない。
- 時間の合計に上限を付けられる。始める前に最も長くかかる分を取り置き、
  終わった証拠が出てから、使わなかった分を戻す。
- 見えるのは、始めた本人の分だけ（§76）。他人の番号は「無い」と返す。
"""
import sqlite3
import time
import uuid
from contextlib import closing

from . import work_link
from .capability_principals import current_owner_scope
from .request_trace import current as current_request_number
from .tool_lanes import LANES, NoResponse
from .works_items import MINIMUM, shorten, wanted

MISSING = 'Unknown work'
FIELD = 'work_id'
TEXT_MAX = 4000
LABEL_MAX = 120
# 合計の上限に指定できる範囲。上は、開発計画の段階の上限（12）× ジョブ1件に
# 設定できる最長（7200秒）。下は、画面で指定する単位の1分。
BUDGET_MIN, BUDGET_MAX = 60, 12 * 7200
KINDS = {
    'submit_development_job': 'job', 'submit_supervisor_patch': 'job',
    'submit_candidate_patch': 'job', 'retry_development_job': 'job',
    'submit_development_workflow': 'workflow',
    'resume_development_workflow': 'workflow',
    'run_isolated_command': 'command', 'continue_work_session': 'delegation'}
_WORK = ('id', 'owner_id', 'source', 'chat_id', 'workspace', 'goal',
         'acceptance', 'budget_seconds', 'stopped_at', 'stopped_by',
         'http_request_id', 'created', 'updated')
_ITEM = ('seq', 'work_id', 'kind', 'item_id', 'workspace', 'label',
         'limit_seconds', 'used_seconds', 'status', 'grouping', 'detail',
         'created', 'ended')


def kind_of(tool):
    """作業につなげられる操作の種類。つなげられない操作は None。"""
    return 'delegation' if tool.startswith('delegate_') else KINDS.get(tool)


class WorkRefused(ValueError):
    """作業の決まりで始めなかった。処理は何も始まっていない。"""

    def __init__(self, reason, message, work_id, budget=None):
        super().__init__(message)
        self.reason, self.work_id, self.budget = reason, work_id, budget

    def reply(self):
        return {'error': str(self), 'reason': self.reason,
                FIELD: self.work_id,
                **({'work_budget': self.budget} if self.budget else {})}


class Step:
    """1件の受付。始まれば記録に結び付け、始まらなければ取り置きを戻す。"""

    def __init__(self, works, kind, args, row, limit=0, shortened=False,
                 seq=None):
        self.works, self.kind, self.args, self.row = works, kind, args, row
        self.limit, self.shortened, self.seq = limit, shortened, seq
        self.item_id = None

    def bind(self, item_id):
        if self.item_id is not None or not item_id:
            return
        try:
            self.works._bind(self, item_id)
        except sqlite3.Error:
            return  # 結果を受け取った時に、もう一度結び付ける（done）
        self.item_id = item_id

    def __enter__(self):
        self._use = work_link.use(self)
        self._use.__enter__()
        return self

    def __exit__(self, kind, error, trace):
        self._use.__exit__(kind, error, trace)
        # 応答なしと取消では、処理が続いているかもしれない。取り置きを残す。
        if isinstance(error, Exception) and not isinstance(error, NoResponse) \
                and self.item_id is None:
            self.works._drop(self)
        return False

    def done(self, result):
        """結果を受け取った後の片付け。返す結果に、作業の番号を足す。"""
        if not isinstance(result, dict):
            return result
        works = self.works
        if self.item_id is None:
            ident = result.get({'delegation': 'session_id',
                                'command': 'execution_id'}.get(
                                    self.kind, 'id'))
            if self.kind == 'command' and not ident \
                    and 'exit_code' in result:
                works._finish_short(self, result)
            elif ident and not (result.get('duplicate')
                                and works.work_of(self.kind, ident)):
                self.bind(ident)
            else:
                works._drop(self)
        return works._after(self, result)


class Works:
    def __init__(self, db, items, clean=lambda text: text,
                 retention_days=None, clock=time.time):
        self.db, self.items, self.clean = db, items, clean
        self.retention_days, self.clock = retention_days, clock
        with closing(db()) as c:
            c.executescript(
                'CREATE TABLE IF NOT EXISTS works('
                'id TEXT PRIMARY KEY,owner_id TEXT,source TEXT NOT NULL,'
                'chat_id TEXT,workspace TEXT,goal TEXT NOT NULL,'
                'acceptance TEXT,budget_seconds INTEGER,stopped_at REAL,'
                'stopped_by TEXT,http_request_id TEXT,'
                'created REAL NOT NULL,updated REAL NOT NULL);'
                'CREATE INDEX IF NOT EXISTS works_chat ON works(chat_id);'
                'CREATE TABLE IF NOT EXISTS work_items('
                'seq INTEGER PRIMARY KEY AUTOINCREMENT,'
                'work_id TEXT NOT NULL,kind TEXT NOT NULL,item_id TEXT,'
                'workspace TEXT,label TEXT,limit_seconds INTEGER NOT NULL,'
                'used_seconds REAL,status TEXT NOT NULL,'
                'grouping TEXT NOT NULL,detail TEXT,created REAL NOT NULL,'
                'ended REAL);'
                'CREATE INDEX IF NOT EXISTS work_items_work '
                'ON work_items(work_id);'
                'CREATE UNIQUE INDEX IF NOT EXISTS work_items_item '
                'ON work_items(kind,item_id) WHERE item_id IS NOT NULL;')
            # 番号が付く前に本体が止まった受付。始まったかは分からないが、
            # 前のプロセスはもう無い。使い得た最も長い時間で数える。
            c.execute(
                "UPDATE work_items SET status='interrupted',"
                "grouping='failed',detail='Studio が止まったため、始まったか"
                "分からない',used_seconds=min(limit_seconds,?-created),"
                'ended=? WHERE item_id IS NULL AND ended IS NULL',
                (clock(), clock()))
            c.commit()

    # --- 作る・読む ---
    def _text(self, name, value, required=False):
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value.strip() \
                or len(value) > TEXT_MAX:
            raise ValueError('%s は1〜%d字で指定してください'
                             % (name, TEXT_MAX))
        return self.clean(value.strip())

    @staticmethod
    def _budget(value):
        if value is None:
            return None
        if type(value) is not int or not BUDGET_MIN <= value <= BUDGET_MAX:
            raise ValueError('budget_seconds は%d〜%dの整数で指定してください'
                             % (BUDGET_MIN, BUDGET_MAX))
        return value

    def start(self, scope, goal, acceptance=None, workspace=None,
              budget_seconds=None, source='mcp'):
        """入れ物を作る。中身は、番号を付けて頼まれた分だけ増える。"""
        row = self._new(scope, source, self._text('goal', goal, True),
                        self._text('acceptance', acceptance), workspace,
                        self._budget(budget_seconds))
        if workspace is not None:
            self.items.jobs.workspace_root(workspace)
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            self._prune(c)
            self._insert(c, row)
            c.commit()
        return self.get(scope, row['id'])

    def _new(self, scope, source, goal, acceptance=None, workspace=None,
             budget=None, chat_id=None):
        now = self.clock()
        return dict(zip(_WORK, (
            uuid.uuid4().hex, scope.new_owner_id, source, chat_id, workspace,
            goal, acceptance, budget, None, None, current_request_number(),
            now, now)))

    @staticmethod
    def _insert(c, row):
        c.execute('INSERT INTO works(%s) VALUES(%s)' % (
            ','.join(_WORK), ','.join('?' * len(_WORK))),
            tuple(row[key] for key in _WORK))

    def _prune(self, c):
        """監査ログと同じ日数で消す。日数を読めないときは消さない。"""
        if self.retention_days is None:
            return
        try:
            cutoff = self.clock() - self.retention_days() * 86400
        except Exception:
            return
        old = ('(SELECT id FROM works WHERE updated<? AND NOT EXISTS('
               'SELECT 1 FROM work_items i WHERE i.work_id=works.id '
               'AND i.ended IS NULL))')
        c.execute('DELETE FROM work_items WHERE work_id IN ' + old, (cutoff,))
        c.execute('DELETE FROM works WHERE updated<? AND NOT EXISTS('
                  'SELECT 1 FROM work_items i WHERE i.work_id=works.id)'
                  , (cutoff,))

    def _row(self, work_id):
        if not isinstance(work_id, str):
            return None
        with closing(self.db()) as c:
            row = c.execute('SELECT %s FROM works WHERE id=?'
                            % ','.join(_WORK), (work_id,)).fetchone()
        return dict(zip(_WORK, row)) if row else None

    def own(self, work_id, scope):
        row = self._row(work_id)
        if row is None or not scope.can_access(row['owner_id']):
            raise ValueError(MISSING)
        return row

    def _rows(self, work_id):
        with closing(self.db()) as c:
            return [dict(zip(_ITEM, r)) for r in c.execute(
                'SELECT %s FROM work_items WHERE work_id=? ORDER BY seq'
                % ','.join(_ITEM), (work_id,))]

    def work_of(self, kind, item_id):
        """その委任やジョブが入っている作業の番号。無ければ None。"""
        if not isinstance(item_id, str):
            return None
        with closing(self.db()) as c:
            row = c.execute(
                'SELECT work_id FROM work_items WHERE kind=? AND item_id=?',
                (kind, item_id)).fetchone()
        return row[0] if row else None

    def workspaces_of(self, work_id, scope=None):
        """作業が触れる対象の名前。無い番号と他人の番号は空にする。"""
        try:
            row = self.own(work_id, scope or current_owner_scope())
        except ValueError:
            return []
        return sorted({str(name) for name in [
            row['workspace'], *(i['workspace'] for i in self._rows(work_id))]
            if name})

    def _refresh(self, work_id):
        """終わったものを確かめて、状態と使った時間を書き込む。"""
        rows = self._rows(work_id)
        for row in rows:
            # 候補は、終わった後も承認・却下で変わる。計画は再開できる。
            if row['item_id'] is None or (
                    row['ended'] is not None and row['grouping'] != 'review'
                    and row['kind'] != 'workflow'):
                continue
            seen = self.items.look(row['kind'], row['item_id'],
                                   row['limit_seconds'])
            if seen is None:
                # 記録が無い。止まったとは言えないので、取り置きは戻さない。
                seen = {'status': 'unknown', 'group': 'failed', 'used': None,
                        'ended': False,
                        'detail': '記録が見つからないため、状態は分からない'}
            new = {'status': seen['status'], 'grouping': seen['group'],
                   'detail': self.clean(str(seen['detail']))[:300]
                   if seen['detail'] else None,
                   'used_seconds': seen['used'] if seen['ended'] else None,
                   'ended': (row['ended'] or self.clock())
                   if seen['ended'] else None}
            if any(row[key] != value for key, value in new.items()):
                row.update(new)
                with closing(self.db()) as c:
                    c.execute(
                        'UPDATE work_items SET %s WHERE seq=?' % ','.join(
                            key + '=?' for key in new),
                        (*new.values(), row['seq']))
                    c.commit()
        return rows

    # --- 予算 ---
    @staticmethod
    def _totals(limit, rows):
        """使った分と、まだ終わっていないものに取り置いた分。"""
        used = sum(r['used_seconds'] or 0 for r in rows
                   if r['ended'] is not None)
        held = sum(r['limit_seconds'] for r in rows if r['ended'] is None)
        return {'limit_seconds': limit, 'used_seconds': round(used, 1),
                'reserved_seconds': held,
                'remaining_seconds': None if limit is None
                else max(0, int(limit - used - held))}

    # --- 受け付ける ---
    def admit(self, scope, tool, args, turn=None):
        """この依頼が入る作業を決め、時間を取り置く。作業の外なら None。"""
        kind = kind_of(tool)
        if kind is None or not isinstance(args, dict):
            return None
        explicit = args.get(FIELD)
        args = {k: v for k, v in args.items() if k != FIELD}
        if explicit is not None:
            row = self.own(explicit, scope)
        else:
            row = self._inherited(scope, tool, kind, args)
        if row is None:
            chat = (turn or {}).get('chat_id')
            if not chat or kind == 'command' and not args.get('background'):
                return None
            row = self._chat_work(scope, chat, turn, args)
        if tool == 'resume_development_workflow':
            # 計画は、もう作業に入っている。止めた作業の計画だけを断る。
            if row['stopped_at'] is not None:
                raise self._stopped(row['id'])
            return None
        return self._reserve(row, kind, args)

    def _inherited(self, scope, tool, kind, args):
        """続き・再試行・継承は、元の委任やジョブと同じ作業に入れる。"""
        if tool == 'continue_work_session':
            parent = 'delegation', self.items.delegations.last_delegation(
                args.get('work_session_id'))
        elif kind == 'delegation':
            parent = 'delegation', args.get('session_id')
        elif tool == 'resume_development_workflow':
            parent = 'workflow', args.get('id')
        elif kind in ('job', 'workflow'):
            parent = 'job', args.get('id') \
                if tool == 'retry_development_job' \
                else args.get('parent_job_id')
        else:
            return None
        work_id = self.work_of(*parent) if parent[1] else None
        row = self._row(work_id) if work_id else None
        return row if row and scope.can_access(row['owner_id']) else None

    def _chat_work(self, scope, chat_id, turn, args):
        """チャットごとに1つ。記録は、何かが始まった時に作る。"""
        with closing(self.db()) as c:
            found = c.execute(
                'SELECT %s FROM works WHERE chat_id=? ORDER BY created DESC '
                'LIMIT 1' % ','.join(_WORK), (chat_id,)).fetchone()
        row = dict(zip(_WORK, found)) if found else None
        if row and scope.can_access(row['owner_id']):
            if row['stopped_at'] is None:
                return row
            # 止めた後の新しい発言は、新しい依頼。同じ回答の中では始めない。
            if row['stopped_at'] > turn.get('started', float('inf')):
                raise self._stopped(row['id'])
        goal = turn.get('user_text') or args.get('goal')
        goal = goal.strip() if isinstance(goal, str) else ''
        return {**self._new(scope, 'chat', self.clean(goal)[:500]
                            or 'チャットからの作業', chat_id=chat_id),
                'new': True}

    @staticmethod
    def _stopped(work_id):
        return WorkRefused(
            'work_stopped', 'この作業は止められています。始めていません。'
            '続けるときは、開発画面（/dev）の「作業」で「再開できるように'
            'する」を押してください', work_id)

    def _reserve(self, row, kind, args):
        want = wanted(kind, args, self.items.jobs)
        if row.get('new'):
            return Step(self, kind, args, row, want)
        self._refresh(row['id'])
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            state = c.execute('SELECT budget_seconds,stopped_at FROM works '
                              'WHERE id=?', (row['id'],)).fetchone()
            if state is None:
                raise ValueError(MISSING)
            if state[1] is not None:
                raise self._stopped(row['id'])
            limit = want
            if state[0] is not None:
                totals = self._totals(state[0], [
                    dict(zip(_ITEM, r)) for r in c.execute(
                        'SELECT %s FROM work_items WHERE work_id=?'
                        % ','.join(_ITEM), (row['id'],))])
                left = totals['remaining_seconds']
                if left < min(MINIMUM[kind], max(1, want)):
                    raise WorkRefused(
                        'work_budget_exhausted',
                        'この作業の時間の合計が、上限に達します（上限%d秒、'
                        '使った分%d秒、動いているものの取り置き%d秒）。始めて'
                        'いません。動いているものが終わるのを待つか、開発画面'
                        '（/dev）の「作業」で上限を変えてください' % (
                            state[0], totals['used_seconds'],
                            totals['reserved_seconds']), row['id'], totals)
                limit = min(want, left)
            seq = self._put(c, row['id'], kind, args, limit)
            c.commit()
        short = limit < want
        return Step(self, kind, shorten(kind, args, limit) if short else args,
                    row, limit, short, seq)

    def _put(self, c, work_id, kind, args, limit, item_id=None):
        steps = args.get('steps')
        workspace = args.get('workspace') or (
            steps[0].get('workspace') if isinstance(steps, list) and steps
            and isinstance(steps[0], dict) else None)
        if workspace is None and kind == 'job' and args.get('id'):
            try:
                workspace = self.items.jobs.raw_request(
                    args['id']).get('workspace')
            except (KeyError, ValueError):
                pass
        if workspace is None and kind != 'delegation':
            workspace = 'self'
        overrides = args.get('overrides')
        label = next((v for v in (
            args.get('goal'), overrides.get('goal')
            if isinstance(overrides, dict) else None, args.get('title'),
            args.get('purpose'), args.get('prompt'), args.get('command'))
            if isinstance(v, str) and v.strip()), '')
        now = self.clock()
        seq = c.execute(
            'INSERT INTO work_items(work_id,kind,item_id,workspace,label,'
            'limit_seconds,status,grouping,created) '
            "VALUES(?,?,?,?,?,?,'starting','running',?)",
            (work_id, kind, item_id,
             workspace if isinstance(workspace, str) else None,
             self.clean(' '.join(label.split()))[:LABEL_MAX], limit,
             now)).lastrowid
        c.execute('UPDATE works SET updated=? WHERE id=?', (now, work_id))
        return seq

    def _bind(self, step, item_id):
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            if step.row.get('new'):
                # 同じ回答の中で同時に始まった分は、先にできた作業へ入れる。
                found = c.execute(
                    'SELECT id FROM works WHERE chat_id=? AND owner_id IS ? '
                    'AND stopped_at IS NULL ORDER BY created DESC LIMIT 1',
                    (step.row['chat_id'], step.row['owner_id'])).fetchone()
                if found is None:
                    self._prune(c)
                    self._insert(c, step.row)
                step.row = {**step.row, 'id': found[0] if found
                            else step.row['id'], 'new': False}
            if step.seq is None or c.execute(
                    'UPDATE work_items SET item_id=? WHERE seq=?',
                    (item_id, step.seq)).rowcount != 1:
                step.seq = self._put(c, step.row['id'], step.kind, step.args,
                                     step.limit, item_id)
            c.commit()

    def _drop(self, step):
        if step.seq is None:
            return
        with closing(self.db()) as c:
            c.execute('DELETE FROM work_items WHERE seq=? '
                      'AND item_id IS NULL', (step.seq,))
            c.commit()

    def _finish_short(self, step, result):
        """その場で終わった調査コマンド。番号は無い。"""
        code = result.get('exit_code')
        done = result.get('status') == 'completed'
        if step.seq is None:
            return
        with closing(self.db()) as c:
            c.execute(
                'UPDATE work_items SET status=?,grouping=?,detail=?,'
                'used_seconds=?,ended=? WHERE seq=?',
                (str(result.get('status')), 'done' if done else 'failed',
                 '終了コード %s' % code if code else None,
                 min(result.get('elapsed_seconds') or step.limit, step.limit),
                 self.clock(), step.seq))
            c.commit()

    def check(self, scope, tool, args):
        """承認を頼む前に、番号の誤りと止めた作業を断る。"""
        if kind_of(tool) and args.get(FIELD) is not None:
            row = self.own(args[FIELD], scope)
            if row['stopped_at'] is not None:
                raise self._stopped(row['id'])

    def note_approval(self, tool, args, request_id):
        """承認を待っている操作。承認されて始まると、別の行になる。"""
        if not kind_of(tool) or args.get(FIELD) is None:
            return
        with closing(self.db()) as c:
            c.execute(
                'INSERT OR IGNORE INTO work_items(work_id,kind,item_id,label,'
                'limit_seconds,status,grouping,created) '
                "VALUES(?,'approval',?,?,0,'pending','approval',?)",
                (args[FIELD], request_id, '承認待ちの操作', self.clock()))
            c.commit()

    def _after(self, step, result):
        if step.row.get('new') or step.row['source'] == 'chat':
            return result
        row = self._row(step.row['id'])
        if row is None:
            return result
        # 受け付けた直後に止められた分を、動いたままにしない。
        if row['stopped_at'] is not None and step.item_id is not None:
            try:
                self.items.stop(step.kind, step.item_id)
            except Exception:
                pass
        out = {**result, FIELD: row['id']}
        if row['budget_seconds'] is not None:
            out['work_budget'] = {
                **self._totals(row['budget_seconds'],
                               self._refresh(row['id'])),
                'this_limit_seconds': step.limit,
                'shortened': step.shortened}
        return out

    def run(self, scope, tool, args, call, turn=None):
        """同期の入口。call には、作業の印を外した引数を渡す。"""
        step = self.admit(scope, tool, args, turn)
        if step is None:
            return call(_plain(args))
        with step:
            result = call(step.args)
        return step.done(result)

    async def run_async(self, scope, tool, args, call):
        """ループの上で待つ入口。記録の読み書きは実行枠で行う。"""
        step = await LANES.run('work', tool, self.admit, scope, tool, args)
        if step is None:
            return await call(_plain(args))
        with step:
            result = await call(step.args)
        return await LANES.run('work', tool, step.done, result)

    def run_stage(self, workflow_id, args, call):
        """開発計画の1段階。計画が作業に入っていれば、その分として数える。"""
        work_id = self.work_of('workflow', workflow_id)
        row = self._row(work_id) if work_id else None
        if row is None:
            return call(args)
        step = self._reserve(row, 'job', args)
        with step:
            result = call(step.args)
        step.done(result)
        return result

    # --- 見る ---
    @staticmethod
    def _state(row, rows):
        """つながるものの記録だけから決める。目的を果たしたかは表さない。"""
        groups = [r['grouping'] for r in rows]
        if 'running' in groups:
            return 'running' if row['stopped_at'] is None else 'stopping'
        if row['stopped_at'] is not None:
            return 'stopped'
        if 'approval' in groups:
            return 'awaiting_approval'
        rows = [r for r in rows if r['kind'] != 'approval']
        if not rows:
            return 'empty'
        if 'review' in groups:
            return 'awaiting_review'
        return 'ended' if rows[-1]['grouping'] == 'done' else 'unfinished'

    def _public(self, row, rows):
        return {FIELD: row['id'], 'status': self._state(row, rows),
                **{key: row[key] for key in (
                    'goal', 'acceptance', 'workspace', 'source', 'chat_id',
                    'stopped_by', 'http_request_id', 'created', 'updated')},
                'budget': self._totals(row['budget_seconds'], rows),
                'running': sum(r['grouping'] == 'running' for r in rows),
                'total': sum(r['kind'] != 'approval' for r in rows)}

    def list(self, scope, limit=20, hidden=None):
        """新しい順。止めた対象の行は除く（§86）。"""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit must be an integer 1-100')
        clause, values = scope.sql_filter('owner_id')
        with closing(self.db()) as c:
            rows = [dict(zip(_WORK, r)) for r in c.execute(
                'SELECT %s FROM works WHERE %s ORDER BY updated DESC,'
                'created DESC LIMIT 1000' % (','.join(_WORK), clause),
                values)]
        rows = [r for r in rows if not (hidden and hidden(
            ['workspace:' + n for n in self.workspaces_of(r['id'], scope)]))]
        return {'total': len(rows), 'works': [
            self._public(r, self._refresh(r['id'])) for r in rows[:limit]]}

    def get(self, scope, work_id):
        row = self.own(work_id, scope)
        rows = self._refresh(work_id)
        items = [{
            'kind': r['kind'], 'id': r['item_id'], 'label': r['label'],
            'workspace': r['workspace'], 'status': r['status'],
            'group': r['grouping'], 'detail': r['detail'],
            'created': r['created'], 'used_seconds': r['used_seconds'],
            'limit_seconds': r['limit_seconds']}
            for r in rows if r['kind'] != 'approval'
            or r['grouping'] == 'approval']
        return {**self._public(row, rows), 'items': items,
                'next': self._next(rows)}

    def _next(self, rows):
        """続きを頼むときに引き継げる、いちばん新しい委任と候補。"""
        def last(kind, groups):
            return next((r['item_id'] for r in reversed(rows)
                         if r['kind'] == kind and r['item_id']
                         and r['grouping'] in groups), None)
        return {'session_id': last('delegation', ('done', 'failed',
                                                  'stopped')),
                'parent_job_id': last('job', ('review',))}

    # --- 止める・続ける ---
    def cancel(self, scope, work_id, by='ai', wait_seconds=5):
        """新しく始められなくしてから、動いているものを全部止める。"""
        self.own(work_id, scope)
        with closing(self.db()) as c:
            c.execute('UPDATE works SET stopped_at=?,stopped_by=?,updated=? '
                      'WHERE id=? AND stopped_at IS NULL',
                      (self.clock(), by, self.clock(), work_id))
            c.commit()
        asked, errors = set(), {}
        until = time.monotonic() + wait_seconds
        while True:
            rows = [r for r in self._refresh(work_id)
                    if r['grouping'] == 'running']
            # 計画を先に止める。先にジョブを止めると、代わりのジョブを始める。
            for row in sorted(rows, key=lambda r: r['kind'] != 'workflow'):
                if row['item_id'] is None or row['seq'] in asked:
                    continue
                asked.add(row['seq'])
                try:
                    self.items.stop(row['kind'], row['item_id'])
                except Exception as error:
                    errors[row['seq']] = self.clean(
                        str(error) or type(error).__name__)[:300]
            if not rows or time.monotonic() >= until:
                break
            time.sleep(0.1)
        found = self.get(scope, work_id)
        rows = {r['seq']: r for r in self._rows(work_id)}
        found['stopped_items'] = [
            {'kind': rows[seq]['kind'], 'id': rows[seq]['item_id'],
             'status': rows[seq]['status'],
             'stopped': rows[seq]['grouping'] != 'running',
             **({'error': errors[seq]} if seq in errors else {})}
            for seq in sorted(asked) if seq in rows]
        return found

    def _change(self, scope, work_id, sql, values=()):
        self.own(work_id, scope)
        with closing(self.db()) as c:
            c.execute('UPDATE works SET %s,updated=? WHERE id=?' % sql,
                      (*values, self.clock(), work_id))
            c.commit()
        return self.get(scope, work_id)

    def reopen(self, scope, work_id):
        """止めた作業で、また頼めるようにする。止めたものは動き出さない。"""
        return self._change(scope, work_id, 'stopped_at=NULL,stopped_by=NULL')

    def set_budget(self, scope, work_id, budget_seconds):
        return self._change(scope, work_id, 'budget_seconds=?',
                            (self._budget(budget_seconds),))


def _plain(args):
    return {k: v for k, v in args.items() if k != FIELD} \
        if isinstance(args, dict) else args
