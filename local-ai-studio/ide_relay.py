"""Relay the OpenAI-compatible IDE API (VS Code / Continue) from the home server.

This is not MCP. It is mounted into the same relay process as MCP and the Web UI
(mcp_gateway.py) because Apache forwards everything under /local-ai-studio/ to
that one TLS listener. The client holds only the IDE connection key; the relay
swaps in the Studio key, the same way MCP requests are handled.
"""

import re

from fastapi import Request, Response

# 役割: VS Code/Continue向けOpenAI互換IDE APIの中継(MCPとは別物)。
# クライアントはIDE用キーだけを持ち、Studio用キーへの差し替えは中継側で行う。
IDE_CHAT_ID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
IDE_MAX_BODY = 2 * 1024 * 1024  # Same limit Studio enforces on /ide chat completions.


# 通すのはIDEに必要な2操作だけ。chat ID形式も検証し、任意経路への中継を防ぐ。
# 'auto'はワークスペース規則からStudio側が解決する特別値。
def ide_route_allowed(method, chat, endpoint):
    """Only the two calls an IDE needs, for a well-formed chat id or 'auto' (chat from the
    workspace rule file, resolved by Studio)."""
    if chat != 'auto' and not IDE_CHAT_ID.fullmatch(chat):
        return False
    return (method, endpoint) in (('GET', 'models'), ('POST', 'chat/completions'))


# IDE経路を中継へ組み込む。Web UIのcatch-allより前に登録する必要がある。
# IDEキーが未設定なら経路自体を404にし、機能の存在を外へ見せない。
def add_ide_routes(app, prefix, ide_key, studio_key, relay, authorized, unauthorized):
    """Register the IDE route. Call before any catch-all route under the same prefix."""

    @app.api_route(prefix + '/ide/{chat}/v1/{endpoint:path}', methods=['GET', 'POST'])
    async def ide(request: Request, chat: str, endpoint: str):
        if ide_key is None or not ide_route_allowed(request.method, chat, endpoint):
            return Response(status_code=404)
        if not authorized(request, ide_key):
            return unauthorized()
        return await relay(request, f'/ide/{chat}/v1/{endpoint}', studio_key, IDE_MAX_BODY)
