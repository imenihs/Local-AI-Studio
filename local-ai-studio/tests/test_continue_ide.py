"""One Continue profile for every app: /ide/auto/v1 picks the chat from the workspace rule file."""
import json
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

import mcp_gateway
from studio.ide_protocol import compact_ide_results, native_ide_messages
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

    def test_invalid_ide_payload_is_400_and_recorded_in_diagnostics(self):
        cid = self.chat()
        url = f'/ide/{cid}/v1/chat/completions'
        base = {'model': 'qwen', 'messages': [{'role': 'user', 'content': 'hi'}]}
        # function.name欠落は診断記録でのKeyError(500)でなく入口で400。
        r = self.c.post(url, json={**base, 'tools': [{'type': 'function', 'function': {}}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn('function.name', r.json()['error']['message'])
        # streamの文字列"false"をTrueにしない。
        r = self.c.post(url, json={**base, 'stream': 'false'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('stream', r.json()['error']['message'])
        # response_formatの形崩れもKeyErrorの生メッセージでなく400。
        r = self.c.post(url, json={**base, 'response_format': {'type': 'json_schema', 'json_schema': {}}})
        self.assertEqual(r.status_code, 400)
        self.assertIn('json_schema.schema', r.json()['error']['message'])
        history = self.m.dev_jobs.events_store.ide_history()
        errors = [h for h in history if h.get('phase') == 'error']
        self.assertGreaterEqual(len(errors), 3)
        self.assertTrue(all(h.get('model') == 'qwen' and h.get('error_type') for h in errors[:3]))

    def test_team_mode_request_is_recorded_in_diagnostics(self):
        cid = self.chat()

        def fake_payload(chat_id, p, scope=None):
            return ({'messages': [{'role': 'system', 'content': 's'}] + p['messages'],
                     'stream': False, 'max_tokens': 128,
                     '_diagnostics': {'context': 4096, 'input_estimate': 10,
                                      'generation': 128, 'compacted_results': 0}}, False)

        async def fake_completion(req, scope=None):
            return {'ok': True}
        self.m.ide_payload = fake_payload
        self.m.completion = fake_completion
        r = self.c.post(f'/ide/{cid}/v1/chat/completions',
                        json={'model': 'review', 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(r.status_code, 200)
        history = self.m.dev_jobs.events_store.ide_history()
        self.assertTrue(any(h.get('phase') == 'request' and h.get('transport') == 'team'
                            and h.get('model') == 'review' for h in history))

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


class IdeProtocolTest(unittest.TestCase):
    def _round(self, name, cid, text):
        return [{'role': 'assistant', 'content': None,
                 'tool_calls': [{'id': cid, 'type': 'function',
                                 'function': {'name': name, 'arguments': '{}'}}]},
                {'role': 'tool', 'tool_call_id': cid, 'content': text}]

    def test_compact_covers_continue_read_tools_but_keeps_errors(self):
        long_text = 'x' * 2000
        for name in ('file_glob_search', 'ls', 'view_diff', 'fetch_url_content', 'read_skill'):
            messages = (self._round(name, 'a', long_text)
                        + self._round('read_file', 'b', long_text))
            compacted = list(compact_ide_results(messages))
            self.assertEqual(compacted, [1], name)  # 最新ラウンド(b)は残す
            self.assertIn('省略', messages[1]['content'])
            self.assertEqual(messages[3]['content'], long_text)
        # 日本語エラー結果は省略しない(単語境界が効かない問題の回帰)。
        messages = (self._round('read_file', 'a', 'エラーが発生しました\n' + long_text)
                    + self._round('read_file', 'b', long_text))
        self.assertEqual(list(compact_ide_results(messages)), [])
        # 書き込み系は省略しない。
        messages = (self._round('edit_existing_file', 'a', long_text)
                    + self._round('read_file', 'b', long_text))
        self.assertEqual(list(compact_ide_results(messages)), [])

    def test_native_messages_validation(self):
        call = {'id': 'a', 'type': 'function',
                'function': {'name': 'read_file', 'arguments': ''}}
        native = native_ide_messages([
            {'role': 'assistant', 'content': None, 'tool_calls': [call]},
            {'role': 'tool', 'tool_call_id': 'a', 'content': 'ok'}])
        self.assertEqual(native[0]['tool_calls'][0]['function']['arguments'], {})
        self.assertEqual(native[1]['tool_name'], 'read_file')
        # 非assistantのtool_calls、function欠落、不正JSON引数は理由付きValueError。
        for bad in ({'role': 'user', 'content': 'x', 'tool_calls': [call]},
                    {'role': 'assistant', 'content': None,
                     'tool_calls': [{'id': 'a', 'type': 'function'}]},
                    {'role': 'assistant', 'content': None, 'tool_calls': [
                        {'id': 'a', 'type': 'function',
                         'function': {'name': 'read_file', 'arguments': '{bad'}}]}):
            with self.assertRaises(ValueError):
                native_ide_messages([bad])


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
