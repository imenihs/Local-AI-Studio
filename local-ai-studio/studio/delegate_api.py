# -*- coding: utf-8 -*-
"""委任の状態を見て、取り消す・続きを頼む・採否を記録するAPI。

自律作業設計 §7.1・§7.2、設計ID AD-02。
外部のAI（MCP）にある回収・取消・継続・採否と同じ処理と同じ判定を、画面から使える
ようにする。新しい許可は作らない。見えるのは本人の記録だけで（§76）、
他人の記録は「無い」と返す。
"""
from fastapi import HTTPException, Request

from .capability_principals import current_owner_scope
from .tool_lanes import off_loop, wait_on_loop

BASE = '/api/v1/dev/delegations'
MISSING = 'Unknown delegation session'


def install_delegations(app, service, screen, capability, resource, hidden,
                        grant, limited, works):
    """screen は承認要求を作れる入口への変換、capability と resource は
    共通判定、hidden は止めた対象の行を除く関数を返す関数、grant は
    その人に作業フォルダーが割り当てられているかの判定、limited は対象を
    割り当てられて使う人（管理者以外）かの判定、works は作業の受付
    （§113）。続きは、元の委任と同じ作業に入る。"""

    def judge(tool, session_id):
        # 操作の許可、本人の記録か、対象の許可の順に確かめる。
        capability(tool)
        try:
            found = service.delegation_detail(session_id)
        except ValueError:
            raise HTTPException(404, MISSING)
        resource(tool, {'session_id': session_id})
        return found

    @app.get(BASE)
    @off_loop('control', 'list_delegation_sessions')
    def delegation_list(limit: int = 10):
        capability('list_delegation_sessions')
        try:
            return service.delegation_overview(limit, hidden=hidden())
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get(BASE + '/{session_id}')
    @off_loop('control', 'get_delegation_session')
    def delegation_detail(session_id: str):
        return judge('get_delegation_session', session_id)

    @app.post(BASE + '/{session_id}/cancel')
    @screen('cancel_delegation_session', lane='control')
    def delegation_cancel(session_id: str, request: Request):
        judge('cancel_delegation_session', session_id)
        # 生成のタスクは元のループの上にあるので、取消もそこで行う。
        return lambda: wait_on_loop(
            lambda: service.cancel_delegation_session(session_id))

    @app.post(BASE + '/{session_id}/outcome')
    @screen('record_delegation_outcome')
    def delegation_outcome(session_id: str, p: dict, request: Request):
        found = judge('record_delegation_outcome', session_id)
        if found['status'] == 'running':
            raise HTTPException(409, 'まだ動いています。終わってから、'
                                     '結果を見て記録してください')
        return lambda: service.record_delegation_outcome(
            session_id, p.get('outcome'), p.get('reason'))

    @app.post(BASE + '/{session_id}/continue')
    @screen('continue_work_session')
    def delegation_continue(session_id: str, p: dict, request: Request):
        found = judge('continue_work_session', session_id)
        work = found.get('work_session_id')
        if found['status'] == 'running':
            raise HTTPException(409, 'まだ動いています。終わるのを待つか、'
                                     '取り消してから続きを頼んでください')
        if not work:
            raise HTTPException(409, 'この委任には、続きに使う作業の記録が'
                                     'ありません。新しく頼んでください')
        # 割り当てが外れた後に、前の作業の続きとして読ませない。
        for name in service.recorded_workspaces(session_id, work):
            grant(request, name)

        scope = current_owner_scope()

        def start():
            # 生成は元のループの上で動かす。終わるまで待たずに受付を返す。
            result = wait_on_loop(lambda: works.run_async(
                scope, 'continue_work_session', {
                    'work_session_id': work, 'prompt': p.get('prompt')},
                lambda args: service.continue_work_session(
                    **args, async_mode=True,
                    may_run=not limited(request))))
            return {key: result.get(key) for key in (
                'session_id', 'work_session_id', 'status')}
        return start
