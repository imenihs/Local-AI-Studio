"""8-digit phone login codes: issued and checked by the relay, fetched by the home-PC Studio."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

import failure_limit
import login_code
import mcp_gateway
from tests.test_web_sources import AppCopyCase

P = mcp_gateway.PREFIX
WEB_KEY = b'web-ui-key'
ORIGIN = {'Origin': 'https://studio.example'}


class CodeBookTest(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.book = login_code.CodeBook(clock=lambda: self.now)

    def test_each_issue_is_new_and_single_use(self):
        a, until = self.book.issue()
        b, _ = self.book.issue()
        self.assertRegex(a, r'^\d{8}$')
        self.assertNotEqual(a, b)  # reloading shows a fresh code; the earlier one still works
        self.assertEqual(until, int(self.now) + login_code.TTL)
        self.assertTrue(self.book.redeem(a))
        self.assertFalse(self.book.redeem(a))
        self.assertTrue(self.book.redeem(b))

    def test_expiry_cap_and_bad_input(self):
        a, _ = self.book.issue()
        self.now += login_code.TTL
        self.assertFalse(self.book.redeem(a))
        issued = [self.book.issue()[0] for _ in range(login_code.MAX_LIVE + 3)]
        self.assertEqual(len(self.book.live), login_code.MAX_LIVE)
        self.assertTrue(self.book.redeem(issued[-1]))
        for bad in ('1234567', '123456789', 'abcdefgh', '', None, '１２３４５６７８'):
            self.assertFalse(self.book.redeem(bad))

    def test_normalize(self):
        self.assertEqual(login_code.normalize('１２３４ ５６７８'), '12345678')
        self.assertEqual(login_code.normalize('1234-5678'), '12345678')


class RelayLogin(unittest.TestCase):
    def setUp(self):
        app = mcp_gateway.create_gateway(b'mcp-remote', 'studio-mcp', 'testclient', WEB_KEY, 'studio-main')
        self.c = TestClient(app, base_url='https://testserver')
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        self.upstream = []

        def handler(request):
            self.upstream.append(request)
            return httpx.Response(200, stream=httpx.ByteStream(b'[]'), headers={'content-type': 'application/json'})
        app.state.upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url='http://127.0.0.1:8765')

    def login(self, credential, sender=None):
        forwarded = {'X-Forwarded-For': sender} if sender else {}
        return self.c.post(f'{P}/session', headers={**ORIGIN, **forwarded, 'Authorization': 'Bearer ' + credential})

    def issue(self):
        r = self.c.get(f'{P}/session/code', headers={'Authorization': 'Bearer web-ui-key'})
        self.assertEqual(r.status_code, 200)
        return r.json()['code']

    def test_code_signs_in_once(self):
        code = self.issue()
        r = self.login(code)
        self.assertEqual(r.status_code, 204)
        self.assertIn('localai_web_session', r.headers['set-cookie'])
        self.assertEqual(self.c.get(f'{P}/api/chats').status_code, 200)  # the session cookie works
        self.c.cookies.clear()
        self.assertEqual(self.login(code).status_code, 401)  # single use

    def test_wrong_and_expired_codes_and_lockout(self):
        code = self.issue()
        wrong = str((int(code) + 1) % 10 ** 8).zfill(8)
        for _ in range(10):
            self.assertEqual(self.login(wrong).status_code, 401)
        self.assertEqual(self.login(code).status_code, 429)
        self.assertEqual(self.login('web-ui-key').status_code, 204)  # the full key still works

    def test_lockout_is_per_sender(self):
        code = self.issue()
        wrong = str((int(code) + 1) % 10 ** 8).zfill(8)
        for _ in range(10):
            self.assertEqual(self.login(wrong, '203.0.113.5').status_code, 401)
        self.assertEqual(self.login(code, '203.0.113.5').status_code, 429)
        # A forged leading entry does not help: the proxy appends the real address last.
        self.assertEqual(self.login(code, '198.51.100.1, 203.0.113.5').status_code, 429)
        self.assertEqual(self.login(code, '203.0.113.5, 198.51.100.7').status_code, 204)  # someone else

    def test_code_typed_with_separators(self):
        # Full-width digits are folded in the browser (headers cannot carry them); the relay
        # still tolerates spaces and hyphens.
        code = self.issue()
        self.assertEqual(self.login(code[:4] + '-' + code[4:]).status_code, 204)

    def test_code_needs_same_origin(self):
        code = self.issue()
        r = self.c.post(f'{P}/session', headers={'Origin': 'https://evil.example', 'Authorization': 'Bearer ' + code})
        self.assertEqual(r.status_code, 403)

    def test_signed_in_browser_can_show_a_code(self):
        self.assertEqual(self.c.get(f'{P}/session/code').status_code, 401)
        self.assertEqual(self.login('web-ui-key').status_code, 204)
        r = self.c.get(f'{P}/session/code')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['cache-control'], 'no-store')
        code = r.json()['code']
        self.assertEqual(r.json()['url'], 'https://studio.example/local-ai-studio/')
        self.assertNotEqual(self.c.get(f'{P}/session/code').json()['code'], code)  # reload: a new code
        self.c.cookies.clear()
        self.assertEqual(self.login(code).status_code, 204)  # another device signs in with it
        self.assertEqual(self.login(code).status_code, 401)

    def test_relay_never_forwards_the_code_api(self):
        self.assertEqual(self.login('web-ui-key').status_code, 204)
        self.assertEqual(self.c.get(f'{P}/api/remote-login-code').status_code, 404)
        self.assertEqual(self.upstream, [])


class StudioCodeApi(AppCopyCase):
    def test_code_api_asks_the_relay_with_the_key_file(self):
        seen = []

        def relay(request):
            seen.append(request)
            if request.headers.get('authorization') != 'Bearer web-ui-key':
                return httpx.Response(401)
            return httpx.Response(200, json={'code': '12345678', 'expires': 1, 'url': 'https://studio.example/local-ai-studio/'})
        real = httpx.AsyncClient

        def fake(*args, **kwargs):
            return real(transport=httpx.MockTransport(relay))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(self.m.httpx, 'AsyncClient', fake):
            key_file = Path(tmp) / 'web-ui-connection-key.txt'
            key_file.write_bytes(WEB_KEY + b'\r\n')
            self.m.CONFIG['remote_login'] = {'key_file': str(key_file)}
            self.assertEqual(self.c.get('/api/remote-login-code').status_code, 404)  # no public URL yet
            self.m.CONFIG['remote'] = {'public_url': 'https://studio.example/local-ai-studio/'}
            r = self.c.get('/api/remote-login-code')
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()['code'], '12345678')
            self.assertEqual(str(seen[0].url), 'https://studio.example/local-ai-studio/session/code')
            self.assertEqual(self.c.get('/api/remote-login-code', headers={'Authorization': ''}).status_code, 401)
            key_file.write_bytes(b'wrong')
            self.assertEqual(self.c.get('/api/remote-login-code').status_code, 502)
            self.m.CONFIG['remote_login'] = {'key_file': str(Path(tmp) / 'missing.txt')}
            self.assertEqual(self.c.get('/api/remote-login-code').status_code, 404)


if __name__ == '__main__':
    unittest.main()


class FailureLimitCounts(unittest.TestCase):
    def test_per_sender_total_cap_and_expiry(self):
        now = [1000.0]
        limit = failure_limit.FailureLimit(per_sender=3, total=5, window=60, clock=lambda: now[0])
        for _ in range(3):
            limit.record('a')
        self.assertTrue(limit.locked('a'))
        self.assertFalse(limit.locked('b'))
        limit.record('b')
        limit.record('c')
        self.assertTrue(limit.locked('d'))  # five failures in all stops everyone
        now[0] += 61
        self.assertFalse(limit.locked('a'))
        self.assertEqual(limit.counts, {})

    def test_sender_key(self):
        class Req:
            def __init__(self, forwarded, peer='192.0.2.1'):
                self.headers = {'x-forwarded-for': forwarded} if forwarded is not None else {}
                self.client = type('C', (), {'host': peer})()
        key = failure_limit.client_key
        self.assertEqual(key(Req('198.51.100.1, 203.0.113.5')), '203.0.113.5')
        self.assertEqual(key(Req(None)), '192.0.2.1')
        self.assertEqual(key(Req('2001:db8:1:2:3:4:5:6')), '2001:db8:1:2::/64')
        self.assertEqual(key(Req('2001:db8:1:2:aaaa::1')), key(Req('2001:db8:1:2:bbbb::9')))
        self.assertEqual(key(Req('::ffff:203.0.113.5')), '203.0.113.5')
