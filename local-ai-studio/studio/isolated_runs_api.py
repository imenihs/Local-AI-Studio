# -*- coding: utf-8 -*-
"""裏で動く調査コマンドの状態を見て、止めるAPI（§3.7、設計ID AK-01）。

外部のAI（MCP）にある照会・取消と、同じ処理と同じ判定を画面から使えるように
する。新しい許可は作らない。見えるのは本人が頼んだ分だけで（§76）、他人の
番号は「無い」と返す。始めるのはAIの側だけで、ここには置かない。
"""
from fastapi import HTTPException, Request

from .capability_principals import current_owner_scope
from .isolated_runs import MISSING
from .tool_lanes import off_loop

BASE = '/api/v1/dev/isolated-runs'


def install_isolated_runs(app, runs, screen, capability, resource, hidden):
    """引数の関数は、委任の画面API（delegate_api.py）と同じもの。"""

    def judge(tool, execution_id):
        # 操作の許可、本人の記録か、対象の許可の順に確かめる。
        capability(tool)
        try:
            runs.own(execution_id, current_owner_scope())
        except ValueError:
            raise HTTPException(404, MISSING)
        resource(tool, {'execution_id': execution_id})

    @app.get(BASE)
    @off_loop('control', 'get_isolated_command')
    def run_list(limit: int = 10):
        capability('get_isolated_command')
        try:
            return runs.list(current_owner_scope(), limit, hidden())
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get(BASE + '/{execution_id}')
    @off_loop('control', 'get_isolated_command')
    def run_detail(execution_id: str, offset: int = 0,
                   stream: str = 'stdout'):
        judge('get_isolated_command', execution_id)
        try:
            return runs.get(current_owner_scope(), execution_id, offset,
                            stream)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post(BASE + '/{execution_id}/cancel')
    @screen('cancel_isolated_command', lane='control')
    def run_cancel(execution_id: str, request: Request):
        judge('cancel_isolated_command', execution_id)
        scope = current_owner_scope()
        return lambda: runs.cancel(scope, execution_id)
