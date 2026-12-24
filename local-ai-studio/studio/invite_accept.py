# -*- coding: utf-8 -*-
"""招待を受ける入口（マルチユーザー設計 §90、設計ID M-01）。

公開URLの中継（mcp_gateway.py）だけが使う。Studio 本体には置かない。
ログイン前の人が触れるのはこの2つだけで、招待が使えると分かるまで、
重い計算もDBへの書き込みもしない。
"""
import json
import sqlite3
import sys

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

import failure_limit

from .access_audit import WRITE_FAILED
from .auth_errors import UserAuthError
from .capability_registry import require_operation_switch
from .invitations import InvitationError

MAX_BODY = 4096
_HEADERS = {'Cache-Control': 'no-store'}


def _answer(status, detail):
    return JSONResponse({'detail': detail}, status_code=status,
                        headers=_HEADERS)


async def _body(request):
    """小さなJSONだけを受ける。大きすぎる・壊れているときは None。"""
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY:
            return None
    try:
        value = json.loads(bytes(raw))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def add_invite_routes(app, prefix, store, web_origin, load_config):
    """load_config は今の設定を返す関数。止めた設定を、再起動なしで効かせる。"""
    failures = failure_limit.FailureLimit()

    async def guarded(request, action):
        if request.headers.get('origin') != web_origin:
            return _answer(403, 'この画面からは操作できません。'
                                '招待リンクを開き直してください')
        sender = failure_limit.client_key(request)
        by = {'actor': None, 'via': '公開URL', 'client': sender}
        if failures.locked(sender):
            store.audit.refused(
                'invitation_used', None, '失敗が続いたため受付を停止中', by,
                once_seconds=failure_limit.WINDOW)
            return _answer(429, '使えない招待が続いたため、10分ほど受け付けを'
                                '停止しています')
        body = await _body(request)
        if body is None:
            return _answer(400, '入力を読み取れませんでした')
        try:
            # 「操作の許可」で利用者の管理を止めている間は、招待も受けない。
            require_operation_switch(load_config(), 'admin.user_manage')
        except HTTPException:
            return _answer(403, '今は招待を受け付けていません。'
                                '招待した人に確かめてください')
        except Exception as e:  # 設定を読めないときは、通さない側へ倒す
            print('invite: settings unreadable: ' + type(e).__name__,
                  file=sys.stderr, flush=True)
            return _answer(503, '設置PCの設定を読めないため、'
                                '招待を受け付けられません')
        try:
            return JSONResponse(await run_in_threadpool(action, body, by),
                                headers=_HEADERS)
        except InvitationError as e:
            failures.record(sender)
            store.audit.refused('invitation_used', None,
                                '使えない招待リンク', by)
            return _answer(410, str(e))
        except UserAuthError as e:
            return _answer(400, str(e))
        except sqlite3.Error as e:
            print('invite: database error: ' + type(e).__name__,
                  file=sys.stderr, flush=True)
            return _answer(503, WRITE_FAILED)

    @app.post(prefix + '/invite/check')
    async def invite_check(request: Request):
        return await guarded(
            request, lambda p, by: store.check_invitation(p.get('token')))

    @app.post(prefix + '/invite/accept')
    async def invite_accept(request: Request):
        def accept(p, by):
            user = store.accept_invitation(
                p.get('token'), p.get('username'), p.get('password'), by)
            return {'username': user['username'], 'role': user['role']}
        return await guarded(request, accept)
