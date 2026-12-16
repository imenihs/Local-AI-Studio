# -*- coding: utf-8 -*-
"""本文サイズ上限(studio/body_limit.py): dict入力でも巨大本文を413で止める。"""
import unittest

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from studio.body_limit import (COMPLETION_LIMIT, DEFAULT_LIMIT,
                               MULTIPART_LIMIT, BodyLimitMiddleware, limit_for)


def make_client():
    app = FastAPI()

    # app.py の protect(BaseHTTPMiddleware) と同じ登録順を再現する:
    # 先に http ミドルウェア、後から BodyLimit を外側へ追加する。
    @app.middleware('http')
    async def dummy_protect(request, call_next):
        return await call_next(request)

    @app.post('/api/render')
    def render(p: dict):
        return {'chars': len(str(p.get('text', '')))}

    @app.get('/api/status')
    def status():
        return {'ok': True}

    app.add_middleware(BodyLimitMiddleware)
    return TestClient(app, raise_server_exceptions=False)


class BodyLimitTest(unittest.TestCase):
    def test_limit_selection(self):
        self.assertEqual(limit_for('/api/render', 'application/json'),
                         DEFAULT_LIMIT)
        self.assertEqual(limit_for('/api/chats/x/attachments',
                                   'multipart/form-data; boundary=abc'),
                         MULTIPART_LIMIT)
        self.assertEqual(limit_for('/v1/chat/completions', 'application/json'),
                         COMPLETION_LIMIT)
        self.assertEqual(limit_for('/api/v1/tasks', 'application/json'),
                         COMPLETION_LIMIT)

    def test_normal_dict_body_passes(self):
        with make_client() as c:
            r = c.post('/api/render', json={'text': 'こんにちは'})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()['chars'], 5)
            self.assertEqual(c.get('/api/status').status_code, 200)

    def test_oversized_dict_body_rejected_413(self):
        with make_client() as c:
            big = '{"text":"' + 'x' * DEFAULT_LIMIT + '"}'
            r = c.post('/api/render', content=big.encode(),
                       headers={'Content-Type': 'application/json'})
            self.assertEqual(r.status_code, 413)
            self.assertEqual(r.json()['limit_bytes'], DEFAULT_LIMIT)
            self.assertEqual(r.headers.get('x-content-type-options'), 'nosniff')

    def test_chunked_oversized_body_rejected_413(self):
        # Content-Length 無し(chunked)でも上限で止まること。
        def chunks():
            yield b'{"text":"'
            yield b'x' * DEFAULT_LIMIT
            yield b'"}'

        with make_client() as c:
            r = c.post('/api/render', content=chunks(),
                       headers={'Content-Type': 'application/json'})
            self.assertEqual(r.status_code, 413)


if __name__ == '__main__':
    unittest.main()
