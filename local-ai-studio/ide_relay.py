"""Relay the OpenAI-compatible IDE API (VS Code / Continue) from the home server.

This is not MCP. It is mounted into the same relay process as MCP and the Web UI
(mcp_gateway.py) because Apache forwards everything under /local-ai-studio/ to
that one TLS listener. The client holds only the IDE connection key; the relay
swaps in the Studio key, the same way MCP requests are handled.
"""

import re

from fastapi import Request, Response

IDE_CHAT_ID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
IDE_MAX_BODY = 2 * 1024 * 1024  # Same limit Studio enforces on /ide chat completions.


def ide_route_allowed(method, chat, endpoint):
    """Only the two calls an IDE needs, for a well-formed chat id or 'auto' (chat from the
    workspace rule file, resolved by Studio)."""
    if chat != 'auto' and not IDE_CHAT_ID.fullmatch(chat):
        return False
    return (method, endpoint) in (('GET', 'models'), ('POST', 'chat/completions'))


def add_ide_routes(app, prefix, ide_key, studio_key, relay, authorized, unauthorized):
    """Register the IDE route. Call before any catch-all route under the same prefix."""

    @app.api_route(prefix + '/ide/{chat}/v1/{endpoint:path}', methods=['GET', 'POST'])
    async def ide(request: Request, chat: str, endpoint: str):
        if ide_key is None or not ide_route_allowed(request.method, chat, endpoint):
            return Response(status_code=404)
        if not authorized(request, ide_key):
            return unauthorized()
        return await relay(request, f'/ide/{chat}/v1/{endpoint}', studio_key, IDE_MAX_BODY)
