# -*- coding: utf-8 -*-
"""承認窓口のAPI（§72、機能別認可設計 §6）。

一覧・詳細は権限のある主体が読める。決定（承認・拒否）は、ログインした
本人のセッションだけが行える。共有キー・MCPキーでは決定できない。
"""
from fastapi import HTTPException, Request

from .approvals import ApprovalError
from .ownership import request_scope
from .tool_lanes import LANES, off_loop


def install_approvals(app, service):
    def principal(request):
        return getattr(request.state, 'principal', None) or {}

    def fail(e):
        raise HTTPException(e.status, str(e), headers={
            'X-Error-Code': e.code})

    @app.get('/api/v1/dev/approval-requests')
    @off_loop('control', '承認要求の一覧')
    def approval_list(request: Request, chat_id: str | None = None,
                      open_only: bool = False, limit: int = 50):
        return {'requests': service.list(
            request_scope(request), principal(request), chat_id,
            open_only, limit)}

    @app.get('/api/v1/dev/approval-requests/{request_id}')
    @off_loop('control', '承認要求の照会')
    def approval_detail(request: Request, request_id: str):
        try:
            return service.get(request_id, request_scope(request),
                               principal(request), content=True)
        except ApprovalError as e:
            fail(e)

    @app.post('/api/v1/dev/approval-requests/{request_id}/decision')
    async def approval_decision(request: Request, request_id: str, p: dict):
        try:
            record = await LANES.run(
                'control', '承認の決定', service.decide, request_id,
                p.get('decision'), p.get('digest'), principal(request),
                p.get('range'))
        except ApprovalError as e:
            fail(e)
        if record['status'] == 'approved':
            # 長い操作でも応答を待たせない。結果は詳細APIで読む。
            service.start(request_id)
        return record

    # まとめての許可（§93）。一覧は見える人だけ、変更はログインした本人だけ。
    @app.get('/api/v1/dev/approval-ranges')
    @off_loop('control', 'まとめての許可の一覧')
    def approval_ranges(request: Request, chat_id: str | None = None):
        return {'ranges': service.list_ranges(
            request_scope(request), principal(request), chat_id)}

    @app.get('/api/v1/dev/approval-ranges/{range_id}')
    @off_loop('control', 'まとめての許可の照会')
    def approval_range(request: Request, range_id: str):
        try:
            return service.range_detail(range_id, request_scope(request),
                                        principal(request))
        except ApprovalError as e:
            fail(e)

    @app.post('/api/v1/dev/approval-ranges/{range_id}')
    async def approval_range_change(request: Request, range_id: str, p: dict):
        try:
            return await LANES.run('control', 'まとめての許可の変更',
                                   service.change_range, range_id,
                                   p.get('range'), principal(request))
        except ApprovalError as e:
            fail(e)

    @app.delete('/api/v1/dev/approval-ranges/{range_id}')
    async def approval_range_stop(request: Request, range_id: str):
        try:
            return await LANES.run('control', 'まとめての許可の停止',
                                   service.change_range, range_id, 'stop',
                                   principal(request))
        except ApprovalError as e:
            fail(e)
