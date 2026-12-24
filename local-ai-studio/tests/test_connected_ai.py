# -*- coding: utf-8 -*-
"""外のAIを本人のログインでつなぐ（§91、M-04）の回帰テスト。"""
import json
import time
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

import mcp_gateway
from studio import user_auth
from studio.approvals import is_human_session
from studio.auth_errors import UserAuthError
from studio.capability_principals import principal_ids_for
from studio.connections import IDLE_SECONDS
from studio.mcp_person import MEMBER_TOOLS
from studio.mcp_tools import build_mcp_tools
from studio.ownership import scope_from_principal
from studio.resource_grants import WorkspaceGrants
from tests.test_access_audit import Case
from tests.test_oauth_server import (CHALLENGE, ORIGIN, P, REDIRECT,
                                     RESOURCE, VERIFIER, Upstream)
from tests.test_web_sources import AppCopyCase

PEOPLE = {'root': 'admin', 'ops': 'operator', 'dev': 'developer',
          'kid': 'chat'}


def add_people(store):
    for name, role in PEOPLE.items():
        store.create_user(name, name + '-password', role)


class ConnectionStoreTest(Case):
    def setUp(self):
        super().setUp()
        add_people(self.store)

    def user_id(self, name):
        return self.store.get_principal_user(name)['user_id']

    def test_only_developers_can_connect(self):
        for name in ('root', 'ops', 'dev'):
            made = self.store.create_connection(name, 'ChatGPT')
            self.assertEqual(self.store.connection_user(made)['username'],
                             name)
        for name in ('kid', 'nobody'):
            with self.assertRaisesRegex(UserAuthError, '開発の権限'):
                self.store.create_connection(name, 'ChatGPT')

    def test_ends_with_password_role_disable_and_delete(self):
        for change in (
                lambda: self.store.update_user('ops', password='changed-pass'),
                lambda: self.store.update_user('ops', disabled=True),
                lambda: self.store.delete_user('ops')):
            self.store.update_user('ops', disabled=False)
            made = self.store.create_connection('ops', 'Claude')
            change()
            self.assertIsNone(self.store.connection_user(made))
        made = self.store.create_connection('dev', 'Claude')
        self.store.update_user('dev', role='chat')
        self.assertIsNone(self.store.connection_user(made))
        # 戻しても、無効化やパスワード変更で切れた接続は生き返らない。
        self.store.update_user('dev', role='developer', password='changed-pass')
        self.assertIsNone(self.store.connection_user(made))

    def test_unused_connections_expire(self):
        made = self.store.create_connection('ops', 'Claude')
        self.now += IDLE_SECONDS - 10
        self.assertIsNotNone(self.store.connection_user(made))
        self.now += IDLE_SECONDS - 10  # 使うたびに延びる
        self.assertIsNotNone(self.store.connection_user(made))
        self.now += IDLE_SECONDS
        self.assertIsNone(self.store.connection_user(made))
        self.assertEqual(self.store.list_connections(self.user_id('ops')), [])

    def test_people_see_and_cut_only_their_own(self):
        made = self.store.create_connection('ops', 'Claude')
        with self.assertRaises(UserAuthError):
            self.store.revoke_connection(self.user_id('dev'), made)
        self.assertEqual(self.store.list_connections(self.user_id('dev')), [])
        self.store.revoke_connection(self.user_id('ops'), made)
        self.assertIsNone(self.store.connection_user(made))
        self.assertEqual([r[0] for r in self.rows()[-2:]],
                         ['connector_approved', 'connector_revoked'])


class ConnectedPrincipalTest(Case):
    def test_it_is_not_a_human_session_and_reads_no_chats(self):
        who = {'kind': user_auth.CONNECTED_KIND, 'username': 'root',
               'user_id': 'u1', 'role': 'admin'}
        self.assertFalse(is_human_session(who))
        self.assertFalse(user_auth.is_admin_session(who))
        self.assertEqual(scope_from_principal(who).kind, 'denied')
        self.assertEqual(user_auth.stage1_denial(who, 'GET', '/api/chats'),
                         'EXECUTION_NOT_AVAILABLE')
        # 「つないだAI」への制限は、本人のログインに替えても外れない。
        self.assertEqual(principal_ids_for(who),
                         ['user:u1', 'service:mcp_key'])


class RelayConnectionTest(Case):
    """承認画面からトークン、Studio への申告まで。"""

    def setUp(self):
        super().setUp()
        self.now = time.time()
        add_people(self.store)
        app = mcp_gateway.create_gateway(
            b'mcp-remote', 'studio-mcp', 'testclient', b'web-ui-key',
            'studio-main', oauth_key=b'oauth-signing-key',
            user_store=self.store)
        self.c = TestClient(app, base_url='https://testserver')
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        self.upstream = Upstream()
        app.state.upstream = httpx.AsyncClient(
            transport=httpx.MockTransport(self.upstream),
            base_url='http://127.0.0.1:8765')
        self.uri = REDIRECT

    def register(self, uri=REDIRECT):
        r = self.c.post(P + '/oauth/register', json={
            'redirect_uris': [uri], 'client_name': 'Some AI'})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['client_id']

    def params(self, client_id, uri=REDIRECT):
        return {'response_type': 'code', 'client_id': client_id,
                'redirect_uri': uri, 'code_challenge': CHALLENGE,
                'code_challenge_method': 'S256', 'state': 's',
                'resource': RESOURCE}

    def approve(self, client_id, uri=REDIRECT, **fields):
        return self.c.post(P + '/oauth/authorize', data={
            **self.params(client_id, uri), 'action': 'approve', **fields},
            headers=ORIGIN, follow_redirects=False)

    def tokens(self, client_id, uri=REDIRECT, **fields):
        r = self.approve(client_id, uri, **fields)
        self.assertEqual(r.status_code, 303, r.text)
        code = parse_qs(urlsplit(r.headers['location']).query)['code'][0]
        return self.c.post(P + '/oauth/token', data={
            'grant_type': 'authorization_code', 'code': code,
            'client_id': client_id, 'redirect_uri': uri,
            'code_verifier': VERIFIER}).json()

    def mcp(self, tokens, **headers):
        return self.c.post(P + '/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, headers={
                'Authorization': 'Bearer ' + tokens['access_token'],
                **headers}).status_code

    def refresh(self, client_id, tokens):
        return self.c.post(P + '/oauth/token', data={
            'grant_type': 'refresh_token', 'client_id': client_id,
            'refresh_token': tokens['refresh_token']})

    def test_login_makes_the_person_the_owner(self):
        client = self.register()
        tokens = self.tokens(client, username='ops', password='ops-password')
        self.assertEqual(self.mcp(tokens, **{'X-LocalAI-User': 'root'}), 200)
        sent = self.upstream.requests[-1].headers
        self.assertEqual((sent['authorization'], sent['x-localai-user']),
                         ('Bearer studio-mcp', 'ops'))
        # MCPキーの持ち主が名乗れないよう、署名は別の鍵で行う。
        signed = (sent['x-localai-user-ts'], sent['x-localai-user-sig'])
        self.assertTrue(user_auth.verify_user_header(
            'studio-main', 'ops', *signed))
        self.assertFalse(user_auth.verify_user_header(
            'studio-mcp', 'ops', *signed))
        self.assertEqual(self.refresh(client, tokens).status_code, 200)
        row = self.store.audit.rows(1)[0]
        self.assertEqual((row['event'], row['actor'], row['target'],
                          row['via']),
                         ('connector_approved', 'ops', 'Some AI', '公開URL'))
        self.store.update_user('ops', password='changed-pass')
        self.assertEqual(self.mcp(tokens), 401)
        self.assertEqual(self.refresh(client, tokens).status_code, 400)

    def test_shared_key_connection_stays_ownerless(self):
        tokens = self.tokens(self.register(), key='mcp-remote')
        self.assertEqual(self.mcp(tokens, **{'X-LocalAI-User': 'root'}), 200)
        self.assertNotIn('x-localai-user', self.upstream.requests[-1].headers)

    def test_signed_in_browser_connects_as_that_person(self):
        self.assertEqual(self.approve(self.register()).status_code, 401)
        self.assertEqual(self.c.post(P + '/session', headers=ORIGIN, json={
            'username': 'dev', 'password': 'dev-password'}).status_code, 204)
        tokens = self.tokens(self.register())
        self.assertEqual(self.mcp(tokens), 200)
        self.assertEqual(self.upstream.requests[-1].headers['x-localai-user'],
                         'dev')

    def test_refusals(self):
        client = self.register()
        r = self.approve(client, username='kid', password='kid-password')
        self.assertEqual(r.status_code, 403)
        self.assertIn('開発の権限', r.text)
        codes = [self.approve(client, username='ops', password='wrong'
                              ).status_code for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        # 同じ失敗の数を、画面のログインとも共有する。
        self.assertEqual(self.c.post(P + '/session', headers=ORIGIN, json={
            'username': 'ops', 'password': 'ops-password'}).status_code, 429)
        self.assertNotIn('wrong', json.dumps(self.store.audit.rows(50)))

    def test_known_addresses_only(self):
        claude = 'https://claude.ai/api/mcp/auth_callback'
        self.tokens(self.register(claude), claude, username='ops',
                    password='ops-password')
        # 本人のPCへ戻るアプリは、毎回ちがうポートで待つ。
        client = self.register('http://localhost/callback')
        now = 'http://localhost:3118/callback'
        page = self.c.get(P + '/oauth/authorize',
                          params=self.params(client, now))
        self.assertIn('この端末で動いているアプリ', page.text)
        self.assertIn('http://localhost:3118',
                      page.headers['content-security-policy'])
        self.tokens(client, now, username='ops', password='ops-password')
        for other in ('http://127.0.0.1:3118/callback',
                      'http://localhost:3118/other',
                      'http://localhost:3118@evil.example/callback'):
            self.assertEqual(self.c.get(P + '/oauth/authorize', params=self
                                        .params(client, other)).status_code,
                             400, other)
        for bad in ('http://localhost.evil.example/callback',
                    'http://192.0.2.1:3118/callback',
                    'https://claude.ai/api/mcp/auth_callback/x',
                    'https://claude.ai.evil.example/api/mcp/auth_callback'):
            self.assertEqual(self.c.post(P + '/oauth/register', json={
                'redirect_uris': [bad]}).status_code, 400, bad)

    def test_password_change_ends_browser_sessions_too(self):
        self.c.post(P + '/session', headers=ORIGIN, json={
            'username': 'ops', 'password': 'ops-password'})
        self.assertEqual(self.c.get(P + '/api/chats').status_code, 200)
        self.store.update_user('ops', password='changed-pass')
        self.assertEqual(self.c.get(P + '/api/chats').status_code, 401)


class StudioConnectionTest(AppCopyCase):
    """Studio 側で、持ち主と範囲がどう決まるか。"""

    def setUp(self):
        super().setUp()
        self.store = self.m.S.user_store
        add_people(self.store)
        self.ids = {n: self.store.get_principal_user(n)['user_id']
                    for n in PEOPLE}
        import os
        env = mock.patch.dict(os.environ, {'LOCALAI_MCP_API_KEY': 'mcp-test'})
        env.start()
        self.addCleanup(env.stop)

    def headers(self, name=None, key=None):
        h = {'Authorization': 'Bearer mcp-test'}
        if name:
            stamp = str(int(time.time()))
            h.update({user_auth.USER_HEADER: name,
                      user_auth.USER_TS_HEADER: stamp,
                      user_auth.USER_SIG_HEADER: user_auth.sign_user_header(
                          key or self.m.API_KEY, name, stamp)})
        return h

    def rpc(self, person, rpc_method, **params):
        return self.c.post('/mcp', headers=self.headers(person), json={
            'jsonrpc': '2.0', 'id': 1, 'method': rpc_method, 'params': params})

    def call(self, person, tool, **args):
        r = self.rpc(person, 'tools/call', name=tool, arguments=args)
        self.assertEqual(r.status_code, 200, r.text)
        result = r.json()['result']
        return result['isError'], json.loads(result['content'][0]['text'])

    def job(self, job_id, owner):
        request = {'goal': 'g', 'files': [], 'workspace': 'self'}
        if owner:
            request['owner_id'] = self.ids[owner]
        with self.m.S.db() as c:
            c.execute('INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,?,?)', (
                job_id, 'failed', 'done', json.dumps(request), None, None,
                time.time(), time.time()))

    def test_identity_needs_the_relay_signature(self):
        for h in (self.headers('root', 'mcp-test'), self.headers('kid'),
                  self.headers('nobody')):
            self.assertEqual(self.c.post('/mcp', headers=h, json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}).status_code, 401)
        # 接続の資格で開けるのは /mcp だけ。
        self.assertEqual(self.c.get('/api/chats', headers=self.headers(
            'root')).status_code, 401)

    def test_tool_lists(self):
        every = {t['name'] for t in build_mcp_tools()}
        self.assertLessEqual(MEMBER_TOOLS, every)

        def names(who):
            return {t['name'] for t in self.rpc(who, 'tools/list').json()[
                'result']['tools']}
        self.assertEqual(names(None), every)
        self.assertEqual(names('root'), every)
        self.assertEqual(names('ops'), MEMBER_TOOLS)
        for tool in ('git_push', 'studio_restart', 'run_isolated_command',
                     'submit_development_workflow', 'fetch_url_raw'):
            error, got = self.call('ops', tool)
            self.assertTrue(error)
            self.assertIn('管理者がつないだ', got['error'])

    def test_members_reach_only_their_jobs_and_workspaces(self):
        for job_id, owner in (('mine', 'ops'), ('theirs', 'dev'),
                              ('shared', None)):
            self.job(job_id, owner)
        for tool in ('get_development_job', 'get_development_diff',
                     'get_development_events', 'cancel_development_job',
                     'retry_development_job'):
            for other in ('theirs', 'shared', 'missing'):
                self.assertEqual(self.call('ops', tool, id=other),
                                 (True, {'error': 'Unknown job'}))
        self.assertFalse(self.call('ops', 'get_development_job',
                                   id='mine')[0])
        listed = self.call('ops', 'list_development_jobs')[1]
        self.assertNotIn('theirs', json.dumps(listed))
        self.assertIn('mine', json.dumps(listed))
        self.assertIn('theirs', json.dumps(
            self.call('root', 'list_development_jobs')[1]))
        for tool, args in (
                ('read_workspace_source', {'file': 'app.py'}),
                ('list_workspace_files', {}),
                ('submit_development_job', {'goal': 'g', 'files': ['app.py']}),
                ('delegate_code', {'prompt': 'p', 'files': ['app.py']}),
                ('delegate_code', {'prompt': 'p', 'workspace': 'self'})):
            error, got = self.call('ops', tool, **args)
            self.assertTrue(error)
            self.assertIn('割り当てられていません', got['error'])
        error, got = self.call('ops', 'submit_development_job', goal='g',
                               files=['app.py'], auto_promote=True)
        self.assertIn('auto_promote', got['error'])

    def test_owner_comes_from_the_connection(self):
        seen = []
        jobs = self.m.S.dev_jobs

        def submit(request, owner_id=None, reserve=True):
            seen.append((owner_id, reserve))
            return {'id': 'x', 'status': 'queued'}
        jobs.submit = submit
        patched = mock.patch.object(WorkspaceGrants, 'list_for',
                                    lambda grants, owner: ['self'])
        patched.start()
        self.addCleanup(patched.stop)
        args = {'goal': 'g', 'files': ['app.py']}
        for who in ('root', 'ops', None):
            self.assertFalse(self.call(who, 'submit_development_job',
                                       **args)[0])
        self.assertEqual(seen, [(self.ids['root'], False),
                                (self.ids['ops'], True), (None, True)])

    def test_owner_cannot_be_written_in_the_request(self):
        jobs = self.m.S.dev_jobs
        jobs.config.setdefault('development', {}).update(enabled=True)
        for extra in ({'owner_id': self.ids['root']},
                      {'owner_unreserved': True}):
            for who in ('root', None):
                error, got = self.call(who, 'submit_development_job',
                                       goal='g', files=['app.py'], **extra)
                self.assertTrue(error, extra)
        with self.m.S.db() as c:
            self.assertEqual(c.execute(
                'SELECT count(*) FROM dev_jobs').fetchone()[0], 0)

    def test_retry_cannot_change_the_owner(self):
        jobs = self.m.S.dev_jobs
        jobs.config.setdefault('development', {}).update(enabled=True)
        jobs._start = lambda *a: None
        self.job('mine', 'ops')
        with self.m.S.db() as c:
            c.execute("UPDATE dev_jobs SET status='failed'")
        for extra in ({'owner_id': self.ids['root']},
                      {'owner_unreserved': True}):
            with self.assertRaises(ValueError):
                jobs.retry('mine', extra)
        with self.m.S.db() as c:
            self.assertEqual(c.execute(
                'SELECT count(*) FROM dev_jobs').fetchone()[0], 1)

    def test_admin_job_is_owned_without_an_assignment(self):
        jobs = self.m.S.dev_jobs
        jobs.config.setdefault('development', {}).update(enabled=True)
        jobs._start = lambda *a: None
        made = jobs.submit({'goal': 'g', 'files': ['app.py']},
                           owner_id=self.ids['root'], reserve=False)
        self.assertEqual(jobs.raw_request(made['id'])['owner_id'],
                         self.ids['root'])
        with self.m.S.db() as c:
            self.assertEqual(c.execute(
                'SELECT count(*) FROM dev_resource_reservations'
                ).fetchone()[0], 0)
            c.execute("UPDATE dev_jobs SET status='failed'")
        again = jobs.retry(made['id'])
        self.assertEqual(jobs.raw_request(again['id'])['owner_id'],
                         self.ids['root'])

    def test_members_cannot_build_on_other_candidates(self):
        self.job('theirs', 'dev')
        jobs = self.m.S.dev_jobs
        jobs.config.setdefault('development', {}).update(enabled=True)
        with self.assertRaisesRegex(KeyError, 'Unknown job'):
            jobs.submit({'goal': 'g', 'files': ['app.py'],
                         'parent_job_id': 'theirs'},
                        owner_id=self.ids['ops'])

    def test_person_manages_connections_on_the_screen(self):
        made = self.store.create_connection('ops', 'Claude')
        url = '/api/auth/connections'
        self.assertEqual(self.c.get(url).status_code, 403)  # 共有キー

        def login(name):
            c = TestClient(self.m.app, client=('127.0.0.1', 50000))
            c.post('/api/auth/login', json={
                'username': name, 'password': name + '-password'})
            return c
        self.assertEqual(login('dev').get(url).json(), {'connections': []})
        self.assertEqual(login('dev').delete(url + '/' + made).status_code,
                         404)
        ops = login('ops')
        self.assertEqual([k['client'] for k in ops.get(url).json()[
            'connections']], ['Claude'])
        self.assertEqual(ops.delete(url + '/' + made).status_code, 200)
        self.assertIsNone(self.store.connection_user(made))
