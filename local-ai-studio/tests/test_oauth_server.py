"""OAuth 2.1 for ChatGPT connectors in the home-server relay (oauth_server.py via mcp_gateway.py)."""
import base64
import hashlib
import json
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

import mcp_gateway
import oauth_server

P = mcp_gateway.PREFIX
ISSUER = 'https://studio.example/local-ai-studio'
RESOURCE = ISSUER + '/mcp'
REDIRECT = 'https://chatgpt.com/connector_platform_oauth_redirect'
ORIGIN = {'Origin': 'https://studio.example'}
VERIFIER = 'v' * 20 + 'erifier-0123456789_abcdefghijklmnopq'
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b'=').decode()


class Upstream:
    def __init__(self):
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b'{"jsonrpc":"2.0","id":1,"result":{}}'),
                              headers={'content-type': 'application/json'})


class OAuthTest(unittest.TestCase):
    def setUp(self):
        app = mcp_gateway.create_gateway(b'mcp-remote', 'studio-mcp', 'testclient', b'web-ui', 'studio-main',
                                         b'ide-remote', b'oauth-signing-key')
        self.app = app
        self.upstream = Upstream()
        self.c = TestClient(app, base_url='https://testserver')  # Secure session cookie needs https
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        app.state.upstream = httpx.AsyncClient(transport=httpx.MockTransport(self.upstream),
                                               base_url='http://127.0.0.1:8765')

    # --- helpers -------------------------------------------------------------------
    def register(self, **extra):
        r = self.c.post(f'{P}/oauth/register', json={'redirect_uris': [REDIRECT], 'client_name': 'ChatGPT', **extra})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def auth_params(self, client_id, **extra):
        return {'response_type': 'code', 'client_id': client_id, 'redirect_uri': REDIRECT,
                'code_challenge': CHALLENGE, 'code_challenge_method': 'S256', 'state': 'st-1',
                'scope': 'mcp', 'resource': RESOURCE, **extra}

    def approve(self, client_id, key='mcp-remote', **extra):
        return self.c.post(f'{P}/oauth/authorize', data={**self.auth_params(client_id, **extra), 'key': key,
                                                         'action': 'approve'},
                           headers=ORIGIN, follow_redirects=False)

    def code_for(self, client_id):
        r = self.approve(client_id)
        self.assertEqual(r.status_code, 303, r.text)
        query = parse_qs(urlsplit(r.headers['location']).query)
        self.assertEqual(query['state'], ['st-1'])
        self.assertEqual(query['iss'], [ISSUER])
        return query['code'][0]

    def exchange(self, client_id, code, **extra):
        return self.c.post(f'{P}/oauth/token', data={'grant_type': 'authorization_code', 'code': code,
                                                    'client_id': client_id, 'redirect_uri': REDIRECT,
                                                    'code_verifier': VERIFIER, 'resource': RESOURCE, **extra})

    def mcp(self, token):
        return self.c.post(f'{P}/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                           headers={'Authorization': 'Bearer ' + token})

    # --- discovery -----------------------------------------------------------------
    def test_401_points_to_metadata_and_metadata_is_consistent(self):
        r = self.c.post(f'{P}/mcp', json={})
        self.assertEqual(r.status_code, 401)
        challenge = r.headers['www-authenticate']
        self.assertIn(f'resource_metadata="{RESOURCE}/.well-known/oauth-protected-resource"', challenge)
        self.assertNotIn('invalid_token', challenge)
        self.assertIn('invalid_token', self.mcp('bogus').headers['www-authenticate'])
        for path in ('/mcp/.well-known/oauth-protected-resource', '/.well-known/oauth-protected-resource',
                     '/.well-known/oauth-protected-resource/mcp'):
            prm = self.c.get(P + path).json()
            self.assertEqual((prm['resource'], prm['authorization_servers']), (RESOURCE, [ISSUER]))
        for path in ('/.well-known/oauth-authorization-server', '/.well-known/openid-configuration'):
            asm = self.c.get(P + path).json()
            self.assertEqual(asm['issuer'], ISSUER)
            self.assertEqual(asm['code_challenge_methods_supported'], ['S256'])
            self.assertTrue(asm['authorization_response_iss_parameter_supported'])
            self.assertEqual(asm['token_endpoint'], ISSUER + '/oauth/token')
        self.assertEqual(self.upstream.requests, [])

    # --- registration --------------------------------------------------------------
    def test_registration_accepts_only_chatgpt_redirects(self):
        self.register()
        self.register(redirect_uris=['https://chatgpt.com/connector/oauth/abc_DEF-123'])
        for uris in (['https://evil.example/cb'], ['https://chatgpt.com/connector/oauth/../x'],
                     ['https://chatgpt.com.evil.example/connector_platform_oauth_redirect'],
                     ['https://chatgpt.com/connector/oauth/a?x=1'], [], 'https://chatgpt.com/x'):
            r = self.c.post(f'{P}/oauth/register', json={'redirect_uris': uris})
            self.assertEqual(r.status_code, 400, uris)

    # --- full flow -----------------------------------------------------------------
    def test_full_flow_then_mcp_with_token(self):
        client = self.register()
        page = self.c.get(f'{P}/oauth/authorize', params=self.auth_params(client['client_id']))
        self.assertEqual(page.status_code, 200)
        self.assertIn('承認する', page.text)
        self.assertEqual(page.headers['x-frame-options'], 'DENY')
        # With no-referrer, browsers send 'Origin: null' on the consent form POST (seen as HTTP 403 in Chrome).
        self.assertEqual(page.headers['referrer-policy'], 'same-origin')
        null = self.c.post(f'{P}/oauth/authorize', data={**self.auth_params(client['client_id']), 'key': 'mcp-remote',
                                                         'action': 'approve'}, headers={'Origin': 'null'}, follow_redirects=False)
        self.assertEqual(null.status_code, 403)
        tokens = self.exchange(client['client_id'], self.code_for(client['client_id'])).json()
        self.assertEqual((tokens['token_type'], tokens['scope']), ('Bearer', 'mcp'))
        r = self.mcp(tokens['access_token'])
        self.assertEqual(r.status_code, 200)
        sent, = self.upstream.requests
        self.assertEqual(sent.url.path, '/mcp')
        self.assertEqual(sent.headers['authorization'], 'Bearer studio-mcp')
        # Refresh issues a new working access token.
        refreshed = self.c.post(f'{P}/oauth/token', data={'grant_type': 'refresh_token', 'client_id': client['client_id'],
                                                         'refresh_token': tokens['refresh_token']}).json()
        self.assertEqual(self.mcp(refreshed['access_token']).status_code, 200)

    def test_web_ui_key_and_session_can_approve_but_ide_key_cannot(self):
        cid = self.register()['client_id']
        self.assertEqual(self.approve(cid, key='web-ui').status_code, 303)
        self.assertEqual(self.approve(cid, key='ide-remote').status_code, 401)
        self.assertEqual(self.approve(cid, key='').status_code, 401)
        login = self.c.post(f'{P}/session', headers={**ORIGIN, 'Authorization': 'Bearer web-ui'})
        self.assertEqual(login.status_code, 204)
        self.assertEqual(self.approve(cid, key='').status_code, 303)

    def test_code_is_single_use_and_pkce_and_binding_are_checked(self):
        cid = self.register()['client_id']
        other = self.register()['client_id']
        code = self.code_for(cid)
        self.assertEqual(self.exchange(cid, code, code_verifier='x' * 50).json()['error'], 'invalid_grant')
        code = self.code_for(cid)
        self.assertEqual(self.exchange(other, code).json()['error'], 'invalid_grant')
        code = self.code_for(cid)
        self.assertEqual(self.exchange(cid, code, resource='https://other.example/mcp').json()['error'], 'invalid_target')
        code = self.code_for(cid)
        self.assertEqual(self.exchange(cid, code).status_code, 200)
        self.assertEqual(self.exchange(cid, code).json()['error'], 'invalid_grant')

    def test_code_expires(self):
        cid = self.register()['client_id']
        code = self.code_for(cid)
        with mock.patch.object(oauth_server.time, 'time', return_value=time.time() + oauth_server.CODE_TTL + 1):
            self.assertEqual(self.exchange(cid, code).json()['error'], 'invalid_grant')

    def test_bad_authorization_requests(self):
        cid = self.register()['client_id']
        # Unknown client or redirect: an error page, never a redirect.
        for params in (self.auth_params('lsc.forged.mac'), self.auth_params(cid, redirect_uri='https://evil.example/cb')):
            r = self.c.get(f'{P}/oauth/authorize', params=params, follow_redirects=False)
            self.assertEqual(r.status_code, 400)
        # Known client: errors go back to the client.
        for extra, error in (({'code_challenge_method': 'plain'}, 'invalid_request'), ({'code_challenge': 'short'}, 'invalid_request'),
                             ({'response_type': 'token'}, 'unsupported_response_type'), ({'resource': 'https://x/mcp'}, 'invalid_target')):
            r = self.c.get(f'{P}/oauth/authorize', params=self.auth_params(cid, **extra), follow_redirects=False)
            self.assertEqual(r.status_code, 303, extra)
            self.assertEqual(parse_qs(urlsplit(r.headers['location']).query)['error'], [error])
        deny = self.c.post(f'{P}/oauth/authorize', data={**self.auth_params(cid), 'action': 'deny'}, headers=ORIGIN,
                           follow_redirects=False)
        self.assertIn('error=access_denied', deny.headers['location'])
        cross = self.c.post(f'{P}/oauth/authorize', data={**self.auth_params(cid), 'key': 'mcp-remote', 'action': 'approve'},
                            headers={'Origin': 'https://evil.example'}, follow_redirects=False)
        self.assertEqual(cross.status_code, 403)

    def test_repeated_wrong_keys_lock_out(self):
        cid = self.register()['client_id']
        for _ in range(oauth_server.MAX_FAILURES):
            self.assertEqual(self.approve(cid, key='wrong').status_code, 401)
        self.assertEqual(self.approve(cid).status_code, 429)

    def test_lockout_is_per_sender(self):
        cid = self.register()['client_id']
        params = {**self.auth_params(cid), 'action': 'approve'}

        def approve(key, sender):
            return self.c.post(f'{P}/oauth/authorize', data={**params, 'key': key},
                               headers={**ORIGIN, 'X-Forwarded-For': sender}, follow_redirects=False)
        for _ in range(oauth_server.MAX_FAILURES):
            self.assertEqual(approve('wrong', '203.0.113.5').status_code, 401)
        self.assertEqual(approve('mcp-remote', '203.0.113.5').status_code, 429)
        self.assertEqual(approve('mcp-remote', '198.51.100.7').status_code, 303)

    def test_tokens_are_bound_and_tamper_proof(self):
        cid = self.register()['client_id']
        tokens = self.exchange(cid, self.code_for(cid)).json()
        access, refresh = tokens['access_token'], tokens['refresh_token']
        kind, body, mac = access.split('.')
        forged = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
        forged['exp'] += 10 ** 6
        forged_body = base64.urlsafe_b64encode(json.dumps(forged).encode()).rstrip(b'=').decode()
        self.assertEqual(self.mcp(f'{kind}.{forged_body}.{mac}').status_code, 401)
        self.assertEqual(self.mcp(refresh).status_code, 401)  # refresh token is not an access token
        with mock.patch.object(oauth_server.time, 'time', return_value=time.time() + oauth_server.ACCESS_TTL + 1):
            self.assertEqual(self.mcp(access).status_code, 401)
        other = self.register()['client_id']
        r = self.c.post(f'{P}/oauth/token', data={'grant_type': 'refresh_token', 'client_id': other, 'refresh_token': refresh})
        self.assertEqual(r.json()['error'], 'invalid_grant')
        # A different signing key (rotation) invalidates everything.
        rotated = mcp_gateway.create_gateway(b'mcp-remote', 'studio-mcp', 'testclient', b'web-ui', 'studio-main',
                                             b'ide-remote', b'rotated-key')
        with TestClient(rotated) as c2:
            self.assertEqual(c2.post(f'{P}/mcp', json={}, headers={'Authorization': 'Bearer ' + access}).status_code, 401)

    def test_confidential_client_needs_secret(self):
        client = self.register(token_endpoint_auth_method='client_secret_post')
        cid, secret = client['client_id'], client['client_secret']
        self.assertEqual(self.exchange(cid, self.code_for(cid)).status_code, 401)
        self.assertEqual(self.exchange(cid, self.code_for(cid), client_secret=secret).status_code, 200)
        basic = base64.b64encode(f'{cid}:{secret}'.encode()).decode()
        r = self.c.post(f'{P}/oauth/token', headers={'Authorization': 'Basic ' + basic},
                        data={'grant_type': 'authorization_code', 'code': self.code_for(cid), 'redirect_uri': REDIRECT,
                              'code_verifier': VERIFIER})
        self.assertEqual(r.status_code, 200, r.text)

    def test_static_key_still_works_and_oauth_optional(self):
        r = self.c.post(f'{P}/mcp', json={}, headers={'Authorization': 'Bearer mcp-remote'})
        self.assertEqual(r.status_code, 200)
        plain = mcp_gateway.create_gateway(b'mcp-remote', 'studio-mcp', 'testclient', b'web-ui', 'studio-main')
        with TestClient(plain) as c2:
            self.assertEqual(c2.get(f'{P}/.well-known/oauth-authorization-server').status_code, 404)
            self.assertEqual(c2.post(f'{P}/mcp', json={}).headers['www-authenticate'], 'Bearer')


if __name__ == '__main__':
    unittest.main()
