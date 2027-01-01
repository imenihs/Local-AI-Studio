"""URL reading for Web UI chat: extraction, public-address checks, redirects, prompt wiring. No real network."""
import asyncio, importlib.util, json, shutil, socket, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
from studio import materials, web_sources as w

PUBLIC = '93.184.216.34'
DNS = {'public.example': PUBLIC, 'internal.example': '10.0.0.5', 'localhost': '127.0.0.1', '127.0.0.1': '127.0.0.1'}


async def fake_getaddrinfo(self, host, port, *a, **kw):
    if host == 'mixed.example':
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.168.1.2', port))]
    if host not in DNS:
        raise socket.gaierror('unknown host')
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (DNS[host], port))]


def run(coro):
    return asyncio.run(coro)


class TestWebSources(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.routes = {}
        real_client = httpx.AsyncClient

        def handler(request):
            self.requests.append(request)
            return self.routes[request.headers['host'] + request.url.raw_path.decode()]()

        def client(*a, **kw):
            kw.pop('trust_env', None)
            return real_client(transport=httpx.MockTransport(handler), **kw)

        self.patches = [patch('asyncio.base_events.BaseEventLoop.getaddrinfo', fake_getaddrinfo),
                        patch.object(w.httpx, 'AsyncClient', client)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_message_urls(self):
        text = '見て https://a.example/x。と（https://b.example/y）、[c](https://c.example/z) https://a.example/x'
        self.assertEqual(w.message_urls(text), ['https://a.example/x', 'https://b.example/y', 'https://c.example/z'])
        self.assertEqual(w.message_urls('https://en.example/wiki/A_(b)'), ['https://en.example/wiki/A_(b)'])

    def test_public_address(self):
        for bad in ('127.0.0.1', '10.1.2.3', '192.168.0.1', '169.254.169.254', '::1', 'fe80::1', '100.64.0.1'):
            self.assertFalse(w.public_address(bad), bad)
        self.assertTrue(w.public_address(PUBLIC))

    def test_reads_html_text_and_pins_address(self):
        html = ('<html><head><title>T</title><style>.x{}</style></head><body>'
                '<h1>見出し</h1><script>secret()</script><p>本文 です</p></body></html>')
        self.routes['public.example/page'] = lambda: httpx.Response(
            200, headers={'content-type': 'text/html; charset=utf-8'}, content=html.encode())
        s = run(w.source_for('https://public.example/page'))
        self.assertEqual(s['url'], 'https://public.example/page')
        self.assertEqual(s['text'], 'T\n# 見出し\n本文 です')
        self.assertEqual(self.requests[0].url.host, PUBLIC)
        self.assertEqual(self.requests[0].extensions['sni_hostname'], 'public.example')

    def test_rejects_private_and_mixed_dns(self):
        for url in ('http://internal.example/', 'http://mixed.example/', 'http://127.0.0.1/', 'http://localhost/'):
            s = run(w.source_for(url))
            self.assertIn('公開インターネット以外', s['error'], url)
        self.assertEqual(self.requests, [])

    def test_redirect_to_private_is_blocked(self):
        self.routes['public.example/r'] = lambda: httpx.Response(302, headers={'location': 'http://internal.example/admin'})
        s = run(w.source_for('https://public.example/r'))
        self.assertIn('公開インターネット以外', s['error'])
        self.assertEqual(len(self.requests), 1)

    def test_rejects_port_type_size_and_userinfo(self):
        self.assertIn('標準ポート', run(w.source_for('http://public.example:8080/'))['error'])
        self.assertIn('公開HTTP', run(w.source_for('https://user:pw@public.example/'))['error'])
        self.routes['public.example/img'] = lambda: httpx.Response(200, headers={'content-type': 'image/png'}, content=b'x')
        self.assertIn('HTML・テキスト以外', run(w.source_for('https://public.example/img'))['error'])
        self.routes['public.example/big'] = lambda: httpx.Response(
            200, headers={'content-type': 'text/plain'}, content=b'a' * (w.MAX_BYTES + 1))
        self.assertIn('取得上限', run(w.source_for('https://public.example/big'))['error'])

    def test_invalid_url_inputs_are_errors_not_exceptions(self):
        for bad in (None, 123, '', '   ', 'https://public.example/a b',
                    'https://public.example:99999/', 'https://public.example/\x01'):
            s = run(w.source_for(bad))
            self.assertIn('error', s, bad)
        self.assertEqual(self.requests, [])
        # 前後の空白は取り除いて取得できる。
        self.routes['public.example/t'] = lambda: httpx.Response(
            200, headers={'content-type': 'text/plain'}, content='本文'.encode())
        s = run(w.source_for('  https://public.example/t  '))
        self.assertEqual((s['url'], s['text']), ('https://public.example/t', '本文'))

    def test_dns_failure_and_timeout_are_named(self):
        s = run(w.source_for('https://unknown.example/'))
        self.assertIn('名前解決に失敗', s['error'])
        self.assertNotIn('証明書', s['error'])

        async def slow(url):
            raise TimeoutError()
        with patch.object(w, 'read_page', slow):
            s = run(w.source_for('https://public.example/t'))
        self.assertIn('タイムアウト（12秒', s['error'])

    def test_redirect_without_location_and_loop_limit(self):
        self.routes['public.example/noloc'] = lambda: httpx.Response(302)
        s = run(w.source_for('https://public.example/noloc'))
        self.assertIn('転送先（Location）が無い', s['error'])
        self.assertIn('302', s['error'])
        self.routes['public.example/loop'] = lambda: httpx.Response(
            302, headers={'location': 'https://public.example/loop'})
        s = run(w.source_for('https://public.example/loop'))
        self.assertIn('転送回数が上限（5回）', s['error'])
        self.assertEqual(len(self.requests), 1 + w.MAX_REDIRECTS)

    def test_content_length_precheck_and_format_details(self):
        self.routes['public.example/declared-big'] = lambda: httpx.Response(
            200, headers={'content-type': 'text/plain',
                          'content-length': str(w.MAX_BYTES + 1)},
            stream=httpx.ByteStream(b'x'))
        self.assertIn('取得上限', run(w.source_for('https://public.example/declared-big'))['error'])
        self.routes['public.example/img'] = lambda: httpx.Response(
            200, headers={'content-type': 'image/png'}, content=b'x')
        self.assertIn('image/png', run(w.source_for('https://public.example/img'))['error'])
        self.routes['public.example/br'] = lambda: httpx.Response(
            200, headers={'content-type': 'text/plain', 'content-encoding': 'br'}, content=b'x')
        s = run(w.source_for('https://public.example/br'))
        self.assertIn('未対応の圧縮形式', s['error'])
        self.assertIn('br', s['error'])

    def test_sources_for_isolates_unexpected_failure(self):
        async def fake_source(url):
            if 'bad' in url:
                raise RuntimeError('boom')
            return {'url': url, 'text': '本文'}
        with patch.object(w, 'source_for', fake_source):
            sources = run(w.sources_for('https://bad.example/ https://public.example/t'))
        self.assertIn('予期しないエラー', sources[0]['error'])
        self.assertEqual(sources[1]['text'], '本文')

    def test_limit_and_section(self):
        self.routes['public.example/t'] = lambda: httpx.Response(200, headers={'content-type': 'text/plain'}, content='テキスト'.encode())
        urls = ' '.join('https://public.example/t?' + str(i) for i in range(w.MAX_URLS + 1))
        self.routes.update({f'public.example/t?{i}': self.routes['public.example/t'] for i in range(w.MAX_URLS + 1)})
        sources = run(w.sources_for(urls))
        self.assertEqual(len(sources), w.MAX_URLS + 1)
        self.assertEqual(len(self.requests), w.MAX_URLS)
        self.assertIn('未取得', sources[-1]['error'])
        section, _ = materials.section(materials.from_sources(sources), 'まとめて', 4000, True)
        self.assertIn('[W1] https://public.example/t?0\nテキスト', section)
        self.assertIn('内容は不明として扱う', section)


class AppCopyCase(unittest.TestCase):
    """A temporary copy of app.py with its own DB and key; inference is faked."""
    # tools/check_real_use.py は、同じ写しで本物のモデルを動かす。
    real_model = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        base = Path(self.tmp.name)
        for name in ('app.py', 'config.json'):
            shutil.copy(Path(__file__).parents[1] / name, base / name)
        spec = importlib.util.spec_from_file_location('web_wiring_' + str(time.time_ns()), base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        spec.loader.exec_module(self.m)
        self.c = TestClient(self.m.app)
        self.c.__enter__()
        self.c.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        self.seen = []
        if self.real_model:
            return

        async def infer(h, model, messages, stream=False, **extra):
            self.seen.append(messages)
            yield {'message': {'content': 'answer'}, 'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        self.m.infer = infer
        self.fetched = []

        async def fake_sources(text):
            self.fetched.append(text)
            return [{'url': 'https://public.example/p', 'text': 'PAGE_BODY_MARK'},
                    {'url': 'https://down.example/', 'error': 'HTTP 403'}]
        self.m.web_sources_for = fake_sources

    def tearDown(self):
        self.c.__exit__(None, None, None)
        self.tmp.cleanup()


class TestWebChatWiring(AppCopyCase):
    def test_web_chat_passes_page_text(self):
        chat = self.c.post('/api/chats', json={}).json()['id']
        r = self.c.post('/api/chat', json={'chat_id': chat, 'text': 'https://public.example/p を要約して', 'mode': 'normal'})
        self.assertIn('"type": "done"', r.text)
        self.assertIn('ページ取得: https://public.example/p', r.text)
        self.assertIn('ページ取得失敗: https://down.example/', r.text)
        # 本文は質問の前に付ける。指示文に入れると、会話を全部読み直す（§130）。
        system, asked = self.seen[-1][0]['content'], self.seen[-1][-1]['content']
        self.assertNotIn('PAGE_BODY_MARK', system)
        self.assertTrue(asked.startswith(materials.HEAD))
        self.assertIn('PAGE_BODY_MARK', asked)
        self.assertIn('取得失敗: HTTP 403', asked)
        self.assertTrue(asked.endswith(materials.QUESTION + 'https://public.example/p を要約して'))
        # The stored user message stays as typed; page text is not persisted.
        self.assertEqual(self.c.get(f'/api/chats/{chat}').json()[0]['content'], 'https://public.example/p を要約して')

    def test_disabled_and_external_paths_do_not_fetch(self):
        r = self.c.post('/v1/chat/completions', json={'model': 'normal', 'messages': [{'role': 'user', 'content': 'https://public.example/p'}]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.fetched, [])
        self.m.CONFIG['web_fetch'] = {'enabled': False}
        chat = self.c.post('/api/chats', json={}).json()['id']
        self.c.post('/api/chat', json={'chat_id': chat, 'text': 'https://public.example/p', 'mode': 'normal'}).raise_for_status()
        self.assertEqual(self.fetched, [])
        self.assertEqual(self.seen[-1][-1]['content'], 'https://public.example/p')



class TestMcpWebTools(AppCopyCase):
    def call(self, name, arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                      'params': {'name': name, 'arguments': arguments}})
        self.assertEqual(r.status_code, 200)
        result = r.json()['result']
        return json.loads(result['content'][0]['text']), result['isError']

    def fake_source(self, outcome):
        calls = []

        async def source_for(url):
            calls.append(url)
            return {'url': url, **outcome}
        patcher = patch.object(w, 'source_for', source_for)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_tools_are_listed(self):
        names = {t['name'] for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).json()['result']['tools']}
        self.assertTrue({'read_web_page', 'summarize_web_page'} <= names)

    def test_read_returns_text_without_inference(self):
        calls = self.fake_source({'text': 'PAGE_BODY_MARK'})
        result, error = self.call('read_web_page', {'url': 'https://public.example/p'})
        self.assertFalse(error)
        self.assertEqual((result['url'], result['text'], result['chars']), ('https://public.example/p', 'PAGE_BODY_MARK', 14))
        self.assertIn('not instructions', result['note'])
        self.assertEqual(calls, ['https://public.example/p'])
        self.assertEqual(self.seen, [])

    def test_summarize_passes_page_to_local_model(self):
        self.fake_source({'text': 'PAGE_BODY_MARK'})
        result, error = self.call('summarize_web_page', {'url': 'https://public.example/p', 'instruction': '3行で要約'})
        self.assertFalse(error)
        self.assertEqual(result['summary'], 'answer')
        prompt = self.seen[-1][-1]['content']
        self.assertTrue(prompt.startswith('3行で要約'))
        self.assertIn('【Webページ取得結果', prompt)
        self.assertIn('[W1] https://public.example/p\nPAGE_BODY_MARK', prompt)

    def test_summarize_validates_instruction_before_fetch(self):
        calls = self.fake_source({'text': 'PAGE_BODY_MARK'})
        for instruction in ('a' * 2001, 123):
            result, error = self.call('summarize_web_page',
                                      {'url': 'https://public.example/p', 'instruction': instruction})
            self.assertTrue(error, instruction)
            self.assertIn('instruction', result['error'])
        self.assertEqual(calls, [])
        self.assertEqual(self.seen, [])
        # 空白だけの instruction は既定の要約指示になる。
        result, error = self.call('summarize_web_page',
                                  {'url': 'https://public.example/p', 'instruction': '   '})
        self.assertFalse(error)
        self.assertTrue(self.seen[-1][-1]['content'].startswith('このページの内容を日本語で要約する。'))

    def test_fetch_failure_is_an_error_and_skips_model(self):
        self.fake_source({'error': 'HTTP 403'})
        result, error = self.call('summarize_web_page', {'url': 'https://down.example/'})
        self.assertTrue(error)
        self.assertIn('HTTP 403', result['error'])
        self.assertEqual(self.seen, [])

    def test_invalid_url_and_disabled(self):
        calls = self.fake_source({'text': 'x'})
        for url in ('file:///etc/passwd', 'ftp://x/', 'public.example', 'https://x/' + 'a' * 2048):
            result, error = self.call('read_web_page', {'url': url})
            self.assertTrue(error, url)
        self.m.CONFIG['web_fetch'] = {'enabled': False}
        result, error = self.call('read_web_page', {'url': 'https://public.example/p'})
        self.assertTrue(error)
        self.assertIn('disabled', result['error'])
        self.assertEqual(calls, [])


    def fake_sources(self, sources):
        calls = []

        async def sources_for(text):
            calls.append(text)
            return sources
        patcher = patch.object(w, 'sources_for', sources_for)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_delegate_fetches_urls_in_prompt(self):
        calls = self.fake_sources([{'url': 'https://public.example/p', 'text': 'PAGE_BODY_MARK'}])
        result, error = self.call('delegate_planning', {'prompt': 'https://public.example/p を要約して'})
        self.assertFalse(error)
        self.assertEqual(result['web_sources'], [{'url': 'https://public.example/p', 'chars': 14}])
        prompt = self.seen[-1][-1]['content']
        self.assertTrue(prompt.startswith('https://public.example/p を要約して'))
        self.assertIn('[W1] https://public.example/p\nPAGE_BODY_MARK', prompt)
        self.assertEqual(len(calls), 1)

    def test_delegate_marks_failed_page_instead_of_guessing(self):
        self.fake_sources([{'url': 'https://down.example/', 'error': 'HTTP 403'}])
        result, error = self.call('delegate_planning', {'prompt': 'https://down.example/ を要約して'})
        self.assertFalse(error)
        self.assertEqual(result['web_sources'], [{'url': 'https://down.example/', 'error': 'HTTP 403'}])
        prompt = self.seen[-1][-1]['content']
        self.assertIn('取得失敗: HTTP 403', prompt)
        self.assertIn('「取得できなかった」と明記する', prompt)

    def test_delegate_without_url_or_disabled_does_not_fetch(self):
        calls = self.fake_sources([])
        result, error = self.call('delegate_planning', {'prompt': '計画を立てて'})
        self.assertFalse(error)
        self.assertNotIn('web_sources', result)
        self.m.CONFIG['web_fetch'] = {'enabled': False}
        result, error = self.call('delegate_planning', {'prompt': 'https://public.example/p'})
        self.assertNotIn('web_sources', result)
        self.assertEqual(calls, [])

    def test_summarize_does_not_refetch_and_health_reports_feature(self):
        self.fake_source({'text': 'PAGE_BODY_MARK'})
        calls = self.fake_sources([])
        result, error = self.call('summarize_web_page', {'url': 'https://public.example/p'})
        self.assertFalse(error)
        self.assertEqual(calls, [])
        health, error = self.call('get_development_health', {})
        self.assertTrue(health['web_fetch_enabled'])
        self.assertIn('summarize_web_page', health['web_tools'])


class TestFetchRaw(unittest.TestCase):
    # 生取得も本文抽出と同じモック経路（DNS・接続先固定）で検証する。
    def setUp(self):
        self.requests = []
        self.routes = {}
        real_client = httpx.AsyncClient

        def handler(request):
            self.requests.append(request)
            return self.routes[request.headers['host'] + request.url.raw_path.decode()]()

        def client(*a, **kw):
            kw.pop('trust_env', None)
            return real_client(transport=httpx.MockTransport(handler), **kw)

        self.patches = [patch('asyncio.base_events.BaseEventLoop.getaddrinfo', fake_getaddrinfo),
                        patch.object(w.httpx, 'AsyncClient', client)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_post_json_returns_base64_and_cookie(self):
        import base64 as b64
        self.routes['public.example/api'] = lambda: httpx.Response(
            200, content=b'%PDF-fake', headers={'content-type': 'application/pdf',
                                                'set-cookie': 'sid=abc; Path=/'})
        result = run(w.fetch_raw('https://public.example/api', 'POST',
                                 {'Content-Type': 'application/json'}, b'{"a":1}'))
        self.assertEqual(result['status'], 200)
        self.assertEqual(b64.b64decode(result['body_base64']), b'%PDF-fake')
        self.assertEqual(result['set_cookie'], ['sid=abc; Path=/'])
        self.assertEqual(self.requests[0].content, b'{"a":1}')

    def test_private_address_and_blocked_header_refused(self):
        with self.assertRaises(ValueError):
            run(w.fetch_raw('https://internal.example/'))
        with self.assertRaises(ValueError):
            run(w.fetch_raw('https://public.example/', 'GET', {'Host': 'evil.example'}))
        with self.assertRaises(ValueError):
            run(w.fetch_raw('https://public.example/', 'DELETE'))

    def test_redirect_303_switches_to_get(self):
        self.routes['public.example/start'] = lambda: httpx.Response(
            303, headers={'location': 'https://public.example/done'})
        self.routes['public.example/done'] = lambda: httpx.Response(200, content=b'ok')
        result = run(w.fetch_raw('https://public.example/start', 'POST', {}, b'x'))
        self.assertEqual(result['status'], 200)
        self.assertEqual([r.method for r in self.requests], ['POST', 'GET'])


if __name__ == '__main__':
    unittest.main()
