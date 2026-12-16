# -*- coding: utf-8 -*-
"""HTTP リクエスト本文のサイズ上限（ASGI ミドルウェア）。

dict 入力（p:dict）のエンドポイントは Pydantic のフィールド上限を通らず、
FastAPI/Starlette が本文全体をメモリへ読み込んでから JSON 解析するため、
上限が無いと巨大本文でそのままメモリを圧迫する（/api/render、ログイン、
開発ジョブ投入、remote 設定など）。ここで本文を上限までだけ読み、
超過は下流（認証・ハンドラ）へ渡さず 413 で止める。

上限の根拠（正常系を壊さないための既存上限との整合）:
- 既定 4 MiB: 開発ジョブ/ワークフロー投入の内部上限 1.5 MB、MCP 入口の
  2,000,000 バイト、エージェント結果の 2 MiB、remote 操作の
  8 ファイル×200 KB、render の 200,000 文字切り捨て、いずれも収まる。
  /mcp と IDE 入口はハンドラ側のより厳しい上限が従来どおり効く。
- multipart 21 MiB: 添付アップロードのファイル上限 20 MiB＋境界等の余白。
- OpenAI 互換の補完系 16 MiB: messages は最大 100 件×30,000 文字まで
  スキーマ上許容されるため、既定値では正常系を切りかねない。
本文は上限までバッファして下流へ再生する。ストリーミング要求は
このアプリに無い（応答ストリームには影響しない）。
"""
import json

DEFAULT_LIMIT = 4 * 1024 * 1024
MULTIPART_LIMIT = 21 * 1024 * 1024
COMPLETION_LIMIT = 16 * 1024 * 1024
_COMPLETION_PATHS = {'/v1/chat/completions', '/api/v1/tasks'}


def limit_for(path, content_type):
    """経路と Content-Type から本文上限（バイト）を決める。"""
    if (content_type or '').lower().startswith('multipart/form-data'):
        return MULTIPART_LIMIT
    if path in _COMPLETION_PATHS:
        return COMPLETION_LIMIT
    return DEFAULT_LIMIT


class BodyLimitMiddleware:
    """本文を上限までだけ読んで下流へ渡す純 ASGI ミドルウェア。

    認証ミドルウェア（app.protect）より外側に置くこと。内側だと
    BaseHTTPMiddleware 経由で例外が伝播し 413 に写像できないため、
    ここで完結させて応答する。413 にも protect と同じ防御ヘッダを付ける。
    """

    def __init__(self, app):
        self.app = app

    async def _reject(self, send, limit):
        body = json.dumps(
            {'error': 'Request body too large', 'limit_bytes': limit}).encode()
        await send({'type': 'http.response.start', 'status': 413, 'headers': [
            (b'content-type', b'application/json'),
            (b'content-length', str(len(body)).encode()),
            (b'cache-control', b'no-store'),
            (b'x-content-type-options', b'nosniff'),
            (b'x-frame-options', b'DENY'),
        ]})
        await send({'type': 'http.response.body', 'body': body})

    async def __call__(self, scope, receive, send):
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get('headers', [])}
        limit = limit_for(scope.get('path', ''),
                          headers.get(b'content-type', b'').decode('latin-1'))
        # Content-Length が上限超えなら本文を読まずに即拒否する。
        declared = headers.get(b'content-length', b'')
        if declared.isdigit() and int(declared) > limit:
            await self._reject(send, limit)
            return
        # 本文の無い読み取り系は素通しし、切断検知などの従来挙動を変えない。
        if scope.get('method') in ('GET', 'HEAD', 'OPTIONS') \
                and b'content-length' not in headers \
                and b'transfer-encoding' not in headers:
            await self.app(scope, receive, send)
            return
        # chunked 等で長さ不明でも、上限＋αまでしか溜めない。
        body = bytearray()
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            if message['type'] != 'http.request':
                continue
            chunk = message.get('body', b'')
            if len(body) + len(chunk) > limit:
                await self._reject(send, limit)
                return
            body += chunk
            if not message.get('more_body'):
                break
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': bytes(body),
                        'more_body': False}
            # 再生後は元の受信口へ戻し、応答中の切断検知を従来どおりにする。
            return await receive()

        await self.app(scope, replay, send)
