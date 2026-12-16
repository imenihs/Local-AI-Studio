"""mcp_bridge.py がRPCをバイト列のまま素通しすることのテスト。

Windowsのcp932コンソールでも、UTF-8の日本語・絵文字入りJSON-RPCが
文字化けや符号化エラーで失われないことを実挙動で固定する。
"""
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import mcp_bridge  # noqa: E402


class _FakeStream:
    """bufferだけを持つ標準入出力の代わり。"""

    def __init__(self, data=b''):
        self.buffer = io.BytesIO(data)


class _FakeResponse:
    """urlopenの戻り値（with文で使えるバイト列応答）の代わり。"""

    def __init__(self, raw):
        self._raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._raw


def _run_bridge(request_line, fake_urlopen):
    """入出力を差し替えてmcp_bridge.main()を実行し、(標準出力, 標準エラー)を返す。"""
    stdin = _FakeStream(request_line)
    stdout, stderr = _FakeStream(), _FakeStream()
    env = {'LOCALAI_MCP_API_KEY': 'test-key', 'LOCALAI_URL': 'http://127.0.0.1:8765'}
    with mock.patch.dict(os.environ, env), \
            mock.patch.object(sys, 'stdin', stdin), \
            mock.patch.object(sys, 'stdout', stdout), \
            mock.patch.object(sys, 'stderr', stderr), \
            mock.patch('urllib.request.urlopen', fake_urlopen):
        mcp_bridge.main()
    return stdout.buffer.getvalue(), stderr.buffer.getvalue()


class McpBridgeBytePassthroughTest(unittest.TestCase):
    def test_utf8_response_passes_through_unmodified(self):
        raw = json.dumps(
            {'jsonrpc': '2.0', 'id': 1, 'result': {'text': '日本語と絵文字🙂'}},
            ensure_ascii=False,
        ).encode('utf-8')
        sent = {}

        def fake_urlopen(req, timeout=900):
            sent['data'] = req.data
            return _FakeResponse(raw)

        line = json.dumps(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
             'params': {'text': '依頼🙂'}},
            ensure_ascii=False,
        ).encode('utf-8') + b'\n'
        out, err = _run_bridge(line, fake_urlopen)
        self.assertEqual(out, raw + b'\n')
        self.assertEqual(err, b'')
        self.assertIn('依頼🙂', sent['data'].decode('utf-8'))

    def test_broken_line_and_notification_do_not_reuse_previous_id(self):
        # 壊れた行で前回のidへ応答したり、id:null通知へ応答したりしない。
        def fake_urlopen(req, timeout=900):
            if b'"id": 1' in req.data:
                return _FakeResponse(b'{"jsonrpc":"2.0","id":1,"result":{}}')
            raise urllib.error.URLError('down')

        lines = (b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
                 b'not json\n'
                 b'\n'
                 b'{"jsonrpc":"2.0","id":null,"method":"ping"}\n'
                 b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        out, err = _run_bridge(lines, fake_urlopen)
        self.assertEqual(out, b'{"jsonrpc":"2.0","id":1,"result":{}}\n')
        self.assertNotEqual(err, b'')  # 壊れた行・通知の失敗は標準エラー側へ

    def test_error_response_is_ascii_json(self):
        def fake_urlopen(req, timeout=900):
            raise urllib.error.URLError('接続できない🙂')

        line = b'{"jsonrpc":"2.0","id":7,"method":"ping"}\n'
        out, err = _run_bridge(line, fake_urlopen)
        self.assertTrue(all(b < 128 for b in out))
        payload = json.loads(out.decode('ascii'))
        self.assertEqual(payload['id'], 7)
        self.assertEqual(payload['error']['code'], -32000)
        self.assertEqual(err, b'')


if __name__ == '__main__':
    unittest.main()
