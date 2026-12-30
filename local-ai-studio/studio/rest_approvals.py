# -*- coding: utf-8 -*-
"""画面のボタンとAPIから、承認要求を作る（機能別認可設計 §88、設計ID D-02）。

処理を「調べる」と「実行する」に分ける。調べる側は、許可・所有者・入力を
確かめてから、実行する関数を返す。「毎回確認」に当たれば実行せず、承認
要求にする。承認された後は、同じ要求で最初から調べ直して1回だけ実行する。
"""
import functools
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import HTTPException

from .approval_context import is_approved
from .approvals import readable, target_state
from .capability_registry import NO_APPROVAL_HERE
from .ownership import request_scope
from .tool_lanes import LANES, LOCAL_SECONDS, refusal

_held = ContextVar('rest_held_decisions', default=None)

# 承認要求の要約に残す項目。DBと監査ログに残るので、本文（パッチや指示、
# コマンドの中身）は入れない。本文は承認カードの「全文」にだけ出す。
_SUMMARY = ('workspace', 'target', 'operation', 'goal', 'title', 'files',
            'new_files', 'deleted_files', 'paths', 'message', 'id', 'job_id',
            'parent_job_id', 'test_profile', 'reason', 'commit', 'source',
            'sha', 'base_sha', 'pr_number', 'agent_id')
# 中身を変えない引数。同じ操作の押し直しを、同じ要求とみなすために除く。
_NOT_CONTENT = ('confirm', 'client_request_id')


def stop_unapproved(decision):
    """「毎回確認」の操作を止める。承認された実行の中なら通す。

    承認要求を作れる入口では、止めた理由を控えて調べ続ける。後の判定で
    拒否が見つかれば、承認要求を作らずに断るため。
    """
    if not decision.get('confirmation_required') or \
            is_approved(decision['operation_id']):
        return
    held = _held.get()
    if held is not None:
        held.append(decision)
        return
    raise HTTPException(403, '共通判定で停止: ' + '; '.join(
        decision['reasons']) + NO_APPROVAL_HERE)


@contextmanager
def _collect():
    held = []
    token = _held.set(held)
    try:
        yield held
    finally:
        _held.reset(token)


def _summary(args):
    out = {}
    for key in _SUMMARY:
        value = args.get(key)
        if isinstance(value, (str, int)):
            out[key] = value if isinstance(value, int) else value[:300]
        elif isinstance(value, list) and all(
                isinstance(item, str) for item in value):
            out[key] = value[:50]
    return out


def approvable(service, jobs, git_for, tool, lane='work', limit=LOCAL_SECONDS,
               missing=None, catch=(KeyError, ValueError, RuntimeError,
                                    OSError)):
    """「調べる」関数を、承認要求にも対応した入口に変える。

    func は調べて、実行する関数を返す（ここで実行してはいけない）。
    service は承認窓口を返す関数。missing は、対象が無いときの文。
    catch は、入力の誤り（400）として返す例外。ほかは不具合なので隠さない。
    """
    def convert(error):
        if isinstance(error, KeyError) and missing:
            return HTTPException(404, missing)
        return refusal(error)

    def wrap(func):
        def check(kwargs):
            with _collect() as held:
                return func(**kwargs), held

        async def perform(action):
            try:
                return await LANES.run(lane, tool, action, limit=limit)
            except HTTPException:
                raise
            except catch as e:
                raise convert(e)

        def register(kwargs, held):
            # 後の判定ほど、対象まで分かっている。
            decision = held[-1]
            if len({item['operation_id'] for item in held}) > 1:
                raise HTTPException(
                    403, '共通判定で停止: 2種類の承認が要る操作は、画面と'
                    'APIからは頼めません: ' + '; '.join(
                        reason for item in held
                        for reason in item['reasons']))
            args = {}
            for key, value in kwargs.items():
                if key != 'request':
                    args.update(value if isinstance(value, dict)
                                and key == 'p' else {key: value})
            args = {key: value for key, value in args.items()
                    if key not in _NOT_CONTENT}

            async def run(_state):
                try:
                    action, again = await LANES.run(
                        lane, tool, check, kwargs, limit=limit)
                    if again:
                        raise ValueError('承認した操作とは別の承認が必要に'
                                         'なったため、実行していません')
                    return {'result': await perform(action)}
                except HTTPException as e:
                    raise ValueError(str(e.detail)) from e
            state, preview = target_state(tool, args, jobs, git_for)
            record = service().request(
                entry='screen', scope=request_scope(kwargs['request']),
                tool=tool, args=args, summary=_summary(args), run=run,
                operation_id=decision['operation_id'],
                resources=decision.get('resource_ids') or (),
                state=lambda: target_state(tool, args, jobs, git_for)[0],
                content=readable(args) + (
                    '\n\n' + preview if preview else ''))
            if args.get('work_id') is not None:
                jobs.works.note_approval(tool, args, record['id'])
            return record

        @functools.wraps(func)
        async def handler(**kwargs):
            action, held = await LANES.run(lane, tool, check, kwargs,
                                           limit=limit)
            if not held:
                return await perform(action)
            try:
                record = await LANES.run(lane, tool, register, kwargs, held,
                                         limit=limit)
            except HTTPException:
                raise
            except catch as e:
                raise convert(e)
            raise HTTPException(403, (
                'この操作は「毎回確認」の設定なので、まだ実行していません。'
                '承認待ちを作りました（番号 %s）。開発管理の画面（/dev）の'
                '「承認待ち」で内容を見て承認すると、1回だけ実行します'
                if record['status'] == 'pending' else
                'まだ新しく実行していません。同じ内容の要求（番号 %s）が進行中'
                'です。開発管理の画面（/dev）の「承認待ち」で確認してください'
            ) % record['id'][:8], headers={
                'X-Error-Code': 'APPROVAL_REQUIRED',
                'X-Approval-Request-Id': record['id']})
        return handler
    return wrap
