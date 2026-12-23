# -*- coding: utf-8 -*-
"""委任の状態を見て、取り消すAPI（自律作業設計 §7、設計ID AD-02）。

外部のAI（MCP）にある回収・取消と同じ処理と同じ判定を、画面から使える
ようにする。新しい許可は作らない。見えるのは本人の記録だけで（§76）、
他人の記録は「無い」と返す。
"""
from fastapi import HTTPException, Request

from .tool_lanes import off_loop, wait_on_loop

BASE = '/api/v1/dev/delegations'
MISSING = 'Unknown delegation session'


def install_delegations(app, service, screen, capability, resource, hidden):
    """screen は承認要求を作れる入口への変換、capability と resource は
    共通判定、hidden は止めた対象の行を除く関数を返す関数。"""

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
