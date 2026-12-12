"""Home-server relay for the OpenAI-compatible IDE API (ide_relay.py via mcp_gateway.py)."""
import json
import unittest

import httpx
from fastapi.testclient import TestClient

import mcp_gateway
from ide_relay import ide_route_allowed

CHAT = '3ee27b2b-f9c1-4b53-9e6b-8de78fa6e0e3'
PREFIX = mcp_gateway.PREFIX
KEYS = dict(remote_key=b'mcp-remote', studio_key='studio-mcp-only', web_key=b'web-ui',
            studio_web_key='studio-main', ide_key=b'ide-remote')


class Upstream:
    def __init__(self):
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if request.url.path.endswith('/models'):
            body = json.dumps({'object': 'list', 'data': [{'id': 'qwen'}]}).encode()
            return httpx.Response(200, stream=httpx.ByteStream(body), headers={'content-type': 'application/json'})
        body = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, stream=httpx.ByteStream(body), headers={'content-type': 'text/event-stream'})


class IdeRelayTest(unittest.TestCase):
    def client(self, proxy_ip='testclient', **overrides):
        keys = {**KEYS, **overrides}
        app = mcp_gateway.create_gateway(keys['remote_key'], keys['studio_key'], proxy_ip,
                                         keys['web_key'], keys['studio_web_key'], keys['ide_key'])
        self.upstream = Upstream()
        client = TestClient(app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        app.state.upstream = httpx.AsyncClient(transport=httpx.MockTransport(self.upstream),
                                               base_url='http://127.0.0.1:8765')
        return client

    def test_chat_completion_is_relayed_with_studio_key(self):
        client = self.client()
        payload = {'model': 'qwen', 'stream': True, 'messages': [{'role': 'user', 'content': 'hi'}]}
        r = client.post(f'{PREFIX}/ide/{CHAT}/v1/chat/completions', json=payload,
                        headers={'Authorization': 'Bearer ide-remote', 'X-Extra': 'drop'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('[DONE]', r.text)
        self.assertEqual(r.headers['content-type'], 'text/event-stream')
        sent, = self.upstream.requests
        self.assertEqual(sent.url.path, f'/ide/{CHAT}/v1/chat/completions')
        self.assertEqual(sent.headers['authorization'], 'Bearer studio-main')
        self.assertNotIn('x-extra', sent.headers)
        self.assertEqual(json.loads(sent.content), payload)

    def test_models_listing(self):
        r = self.client().get(f'{PREFIX}/ide/{CHAT}/v1/models',
                              headers={'Authorization': 'Bearer ide-remote'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['data'][0]['id'], 'qwen')

    def test_other_keys_do_not_open_ide(self):
        client = self.client()
        for header in ({}, {'Authorization': 'Bearer mcp-remote'}, {'Authorization': 'Bearer web-ui'},
                       {'Authorization': 'Bearer studio-main'}, {'Authorization': 'ide-remote'}):
            r = client.post(f'{PREFIX}/ide/{CHAT}/v1/chat/completions', json={}, headers=header)
            self.assertEqual(r.status_code, 401, header)
        self.assertEqual(self.upstream.requests, [])

    def test_ide_key_does_not_open_mcp_or_web_api(self):
        client = self.client()
        auth = {'Authorization': 'Bearer ide-remote'}
        self.assertEqual(client.post(f'{PREFIX}/mcp', json={}, headers=auth).status_code, 401)
        self.assertEqual(client.get(f'{PREFIX}/api/chats', headers=auth).status_code, 401)
        self.assertEqual(self.upstream.requests, [])

    def test_only_two_endpoints_and_valid_chat_ids(self):
        client = self.client()
        auth = {'Authorization': 'Bearer ide-remote'}
        for method, path in (('POST', f'/ide/{CHAT}/v1/embeddings'), ('GET', f'/ide/{CHAT}/v1/chat/completions'),
                             ('POST', f'/ide/{CHAT}/v1/models'), ('POST', f'/ide/{CHAT.upper()}/v1/chat/completions'),
                             ('POST', '/ide/not-a-chat/v1/chat/completions'),
                             ('POST', f'/ide/{CHAT}/v1/chat/completions/extra')):
            r = client.request(method, PREFIX + path, json={}, headers=auth)
            self.assertIn(r.status_code, (404, 405), path)
        self.assertEqual(self.upstream.requests, [])
        self.assertFalse(ide_route_allowed('POST', '..', 'chat/completions'))

    def test_disabled_without_ide_key(self):
        client = self.client(ide_key=None)
        r = client.post(f'{PREFIX}/ide/{CHAT}/v1/chat/completions', json={},
                        headers={'Authorization': 'Bearer ide-remote'})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.upstream.requests, [])

    def test_body_limit(self):
        client = self.client()
        r = client.post(f'{PREFIX}/ide/{CHAT}/v1/chat/completions', content=b'x' * (2 * 1024 * 1024 + 1),
                        headers={'Authorization': 'Bearer ide-remote', 'Content-Type': 'application/json'})
        self.assertEqual(r.status_code, 413)
        self.assertEqual(self.upstream.requests, [])

    def test_only_trusted_proxy_may_connect(self):
        r = self.client(proxy_ip='192.0.2.10').get(f'{PREFIX}/ide/{CHAT}/v1/models',
                                                       headers={'Authorization': 'Bearer ide-remote'})
        self.assertEqual(r.status_code, 403)


if __name__ == '__main__':
    unittest.main()
