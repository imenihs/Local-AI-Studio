"""One Continue profile for every app: /ide/auto/v1 picks the chat from the workspace rule file."""
import json
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

import mcp_gateway
from tests.test_web_sources import AppCopyCase

P = mcp_gateway.PREFIX


class WorkspaceChat(AppCopyCase):
    def chat(self):
        return self.c.post('/api/chats', json={}).json()['id']

    def test_marker_lookup(self):
        cid = '3ee27b2b-f9c1-4b53-9e6b-8de78fa6e0e3'
        find = self.m.ide_workspace_chat
        self.assertEqual(find([{'role': 'system', 'content': f'rules...\nLocalAI-Chat: {cid}\n'}]), cid)
        self.assertEqual(find([{'role': 'developer', 'content': [{'type': 'text', 'text': f'LocalAI-Chat:{cid}'}]}]), cid)
        self.assertIsNone(find([{'role': 'user', 'content': f'LocalAI-Chat: {cid}'}]))  # pasted text does not route
        self.assertIsNone(find([{'role': 'system', 'content': 'no marker'}]))
        self.assertIsNone(find(None))

    def test_rule_file_round_trip(self):
        cid = self.chat()
        r = self.c.get(f'/api/chats/{cid}/continue-rule')
        self.assertEqual(r.status_code, 200)
        self.assertIn('local-ai-studio.md', r.headers['content-disposition'])
        self.assertIn('alwaysApply: true', r.text)
        self.assertEqual(self.m.ide_workspace_chat([{'role': 'system', 'content': r.text}]), cid)
        self.assertEqual(self.c.get('/api/chats/00000000-0000-0000-0000-000000000000/continue-rule').status_code, 404)

    def test_auto_route_uses_the_marked_chat(self):
        cid = self.chat()
        seen = []

        def fake_payload(chat_id, p, scope=None):
            seen.append(chat_id)
            raise ValueError('stopped in test')
        self.m.ide_payload = fake_payload
        url = '/ide/auto/v1/chat/completions'
        body = {'model': 'qwen', 'messages': [{'role': 'system', 'content': f'LocalAI-Chat: {cid}'},
                                              {'role': 'user', 'content': 'hi'}]}
        r = self.c.post(url, json=body)
        self.assertEqual((r.status_code, seen), (400, [cid]))
        self.assertIn('stopped in test', r.text)
        r = self.c.post(url, json={'model': 'qwen', 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn('.continue/rules/local-ai-studio.md', r.json()['error']['message'])
        body['messages'][0]['content'] = 'LocalAI-Chat: 00000000-0000-0000-0000-000000000000'
        self.assertEqual(self.c.post(url, json=body).status_code, 404)
        self.assertEqual(self.c.get('/ide/auto/v1/models').status_code, 200)
        self.assertEqual(seen, [cid])

    def test_profile_download(self):
        key_file = Path(self.tmp.name) / 'ide-key.txt'
        self.m.CONFIG['remote_ide'] = {'key_file': str(key_file)}
        self.m.CONFIG['remote'] = {'public_url': ''}
        key_file.write_text('k', encoding='utf-8')
        self.assertEqual(self.c.get('/api/continue-config').status_code, 404)  # no public URL yet
        key_file.unlink()
        self.m.CONFIG['remote'] = {'public_url': 'https://studio.example/local-ai-studio'}
        self.assertEqual(self.c.get('/api/continue-config').status_code, 404)
        key_file.write_text('ide-key-value\r\n', encoding='utf-8')
        r = self.c.get('/api/continue-config')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['cache-control'], 'no-store')
        profile = json.loads(r.text)
        self.assertEqual(profile['name'], 'Local AI Studio')
        names = [m['name'] for m in profile['models']]
        self.assertEqual(names, ['Qwen Agent', 'Mellum Edit', 'Gemma Review', 'Coding Team', 'Review Team'])
        for model in profile['models']:
            self.assertEqual(model['apiBase'], 'https://studio.example/local-ai-studio/ide/auto/v1')
            self.assertEqual(model['apiKey'], 'ide-key-value')
            self.assertNotEqual(model['apiKey'], self.m.API_KEY)
        self.assertEqual(profile['models'][0]['capabilities'], ['tool_use'])

    def test_context_length_leaves_room_for_studio(self):
        # What Continue may send, in Studio's estimate, plus Studio's own system prompt,
        # minimum output and margin must stay within the model limit.
        for cap in (8192, 16384, 32768):
            for system in (300, 2000):
                max_tokens = min(4096, cap // 4)
                length = self.m.continue_context_length(cap, system, max_tokens)
                sent = length - min(1000, length * 0.02) - min(1000, max_tokens)
                self.assertLessEqual(sent * self.m.CONTINUE_TOKEN_RATIO + system + 512 + 256, cap, (cap, system))
                self.assertGreater(length, cap * 0.55)


class RelayAllowsAuto(unittest.TestCase):
    def setUp(self):
        app = mcp_gateway.create_gateway(b'mcp-remote', 'studio-mcp', 'testclient', b'web-ui-key', 'studio-main',
                                         ide_key=b'ide-key')
        self.c = TestClient(app, base_url='https://testserver')
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        self.paths = []

        def handler(request):
            self.paths.append((request.url.path, request.headers.get('authorization')))
            return httpx.Response(200, stream=httpx.ByteStream(b'{}'), headers={'content-type': 'application/json'})
        app.state.upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url='http://127.0.0.1:8765')

    def test_auto_and_profile(self):
        ide = {'Authorization': 'Bearer ide-key'}
        self.assertEqual(self.c.get(f'{P}/ide/auto/v1/models', headers=ide).status_code, 200)
        self.assertEqual(self.c.get(f'{P}/ide/other/v1/models', headers=ide).status_code, 404)
        self.assertEqual(self.c.get(f'{P}/ide/auto/v1/models').status_code, 401)
        web = {'Authorization': 'Bearer web-ui-key'}
        self.assertEqual(self.c.get(f'{P}/api/continue-config', headers=web).status_code, 200)
        self.assertEqual(self.c.get(f'{P}/api/continue-config', headers=ide).status_code, 401)
        self.assertEqual(self.paths, [('/ide/auto/v1/models', 'Bearer studio-main'),
                                      ('/api/continue-config', 'Bearer studio-main')])


if __name__ == '__main__':
    unittest.main()
