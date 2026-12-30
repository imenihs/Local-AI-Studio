# -*- coding: utf-8 -*-
"""作業につながる委任・ジョブなどの状態を読み、止める（§113・§114）。

状態は、それぞれの実行側の記録だけから決める。モデルが「完了」と書いた文では
変えない。使った時間は、終わった証拠があるときだけ返す。
"""
import time

from .delegation_session import EXTENSION_RATIO, resolve_budget
from .isolated_exec import DEFAULT_SECONDS as COMMAND_SECONDS
from .isolated_runs import long_limit, wants_background
from .ownership import INTERNAL
from .tool_lanes import wait_on_loop

# 実行側の状態を、作業の表示に使う大きな分け方へ写す。
GROUPS = {
    'job': {'queued': 'running', 'running': 'running',
            'awaiting_review': 'review', 'recovery_required': 'review',
            'integrated': 'done', 'cancelled': 'stopped'},
    'workflow': {'queued': 'running', 'running': 'running',
                 'completed': 'done', 'cancelled': 'stopped'},
    'delegation': {'running': 'running', 'complete': 'done',
                   'cancelled': 'stopped'},
    'command': {'running': 'running', 'completed': 'done',
                'cancelled': 'stopped'},
    'approval': {'pending': 'approval', 'approved': 'approval',
                 'running': 'approval'},
}
# これより短い残り時間では、始めても何もできない。委任は予算の下限5秒と
# 延長分、ジョブは設定できる下限。
MINIMUM = {'delegation': 8, 'job': 30, 'workflow': 1, 'command': 1}


def with_extension(seconds):
    """委任の予算に、進んでいるときの延長分を足した、最も長い時間。"""
    return int(-(-seconds * (1 + EXTENSION_RATIO) // 1))


def wanted(kind, args, jobs):
    """この依頼が使い得る、最も長い時間（秒）。"""
    if kind == 'delegation':
        return with_extension(resolve_budget(
            args.get('budget_class'), args.get('budget_seconds'))[0])
    if kind == 'job':
        return jobs.job_limit()
    if kind == 'command':
        seconds = args.get('timeout_seconds')
        if type(seconds) is int:
            return max(1, seconds)
        return long_limit(jobs.config) if wants_background(args) \
            else COMMAND_SECONDS
    return 0  # 開発計画は、段階のジョブごとに数える


def shorten(kind, args, limit):
    """残り時間に合わせた引数。ジョブは work_link.time_limit で渡す。"""
    if kind == 'delegation':
        return {**args, 'budget_seconds':
                max(5, int(limit / (1 + EXTENSION_RATIO)))}
    if kind == 'command':
        return {**args, 'timeout_seconds': limit}
    return args


class WorkItems:
    def __init__(self, jobs, workflows, delegations, runs, approvals,
                 clock=time.time):
        self.jobs, self.workflows = jobs, workflows
        self.delegations, self.runs = delegations, runs
        self.approvals = approvals      # 承認窓口を返す関数
        self.clock = clock

    def look(self, kind, item_id, limit):
        """今の状態。記録が消えていれば None。

        ended は、処理が残っていない証拠があるか。used は使った秒数で、
        分からないときは、上限と実際の経過の短い方にする。
        """
        try:
            found = getattr(self, '_' + kind)(item_id, limit)
        except (KeyError, ValueError):
            return None
        found['group'] = GROUPS[kind].get(found['status'], 'failed')
        if found['used'] is not None:
            found['used'] = round(max(0.0, min(found['used'], limit)
                                      if found.pop('bounded', False)
                                      else found['used']), 1)
        found.pop('bounded', None)
        return found

    def _job(self, item_id, limit):
        row = self.jobs.get(item_id)
        status = row['status']
        ended = status not in ('queued', 'running') \
            and item_id not in self.jobs.active
        used = None
        found = {'detail': row.get('error') if status == 'failed' else None}
        if ended:
            clock = self.jobs.job_time(item_id)
            used = 0.0 if clock is None else clock['worked']
            if used is None:
                # 途中で本体が止まった。働いた長さは残っていない。
                used, found['bounded'] = \
                    row['updated'] - clock['started'], True
        if status == 'needs_review':
            status = row.get('category') or 'awaiting_review'
        return {**found, 'status': status, 'ended': ended, 'used': used}

    def _workflow(self, item_id, limit):
        row = self.workflows.get(item_id)
        return {'status': row['status'], 'used': 0.0,
                'ended': row['status'] not in ('queued', 'running'),
                'detail': row.get('error')}

    def _delegation(self, item_id, limit):
        row = self.delegations.record(item_id)
        ended = row['status'] != 'running' \
            and item_id not in self.delegations._active
        used, bounded = row.get('counted_seconds'), False
        if ended and used is None:
            used, bounded = row.get('elapsed_seconds') or 0.0, True
        return {'status': row['status'], 'ended': ended,
                'used': used if ended else None, 'bounded': bounded,
                'detail': row.get('error') or row.get('failure_code')}

    def _command(self, item_id, limit):
        row = self.runs.own(item_id, INTERNAL)
        ended = row['status'] != 'running'
        used, bounded = row['seconds'], False
        if ended and used is None:
            used, bounded = 0.0, False
            if row['status'] == 'interrupted':
                used, bounded = row['finished'] - row['created'], True
        return {'status': row['status'], 'ended': ended,
                'used': used if ended else None, 'bounded': bounded,
                'detail': '終了コード %d' % row['exit_code']
                if row['exit_code'] else row['note']}

    def _approval(self, item_id, limit):
        row = self.approvals().get(item_id, INTERNAL)
        return {'status': row['status'], 'used': 0.0, 'detail': None,
                'ended': row['status'] not in ('pending', 'approved',
                                               'running')}

    def stop(self, kind, item_id):
        """止めるよう頼む。止まったかは、後で look で確かめる。"""
        if kind == 'job':
            self.jobs.cancel(item_id)
        elif kind == 'workflow':
            self.workflows.cancel(item_id)
        elif kind == 'command':
            self.runs.cancel(INTERNAL, item_id, wait_seconds=5)
        elif kind == 'delegation':
            # 生成のタスクは元のループの上にある。
            wait_on_loop(lambda: self.delegations.cancel_delegation_session(
                item_id, wait_seconds=5))
