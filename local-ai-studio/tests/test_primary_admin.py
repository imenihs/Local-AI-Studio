# -*- coding: utf-8 -*-
"""消せない管理者と招待（§90、M-01・M-03）の回帰テスト。"""
import contextlib
import io
import shutil
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import mcp_gateway
from studio import user_auth, user_auth_cli
from studio.auth_errors import UserAuthError
from studio.invitations import INVITE_TTL, MAX_OPEN, InvitationError
from tests.test_access_audit import BLOCK, Case
from tests.test_user_auth import lose_primary
from tests.test_web_sources import AppCopyCase

PUBLIC = 'https://studio.example/local-ai-studio/'


class PrimaryAdminTest(Case):
    def setUp(self):
        super().setUp()
        self.store.create_user('kid', 'kid-password', 'chat')
        self.store.create_user('root', 'root-password', 'admin')
        self.store.create_user('second', 'second-password', 'admin')

    def test_nobody_can_remove_or_reset_the_primary(self):
        self.assertEqual(self.store.primary_state(),
                         {'username': 'root', 'ok': True, 'reason': None})
        for change in (
                lambda: self.store.delete_user('root'),
                lambda: self.store.update_user('root', disabled=True),
                lambda: self.store.update_user('root', role='chat'),
                lambda: self.store.update_user('root', role='chat',
                                               password_by='self',
                                               password='new-password'),
                lambda: self.store.update_user('root',
                                               password='new-password')):
            with self.assertRaisesRegex(UserAuthError, '消せない管理者'):
                change()
        self.assertIsNotNone(
            self.store.verify_credentials('root', 'root-password'))
        self.store.update_user('root', password='own-password',
                               password_by='self')
        self.assertIsNotNone(
            self.store.verify_credentials('root', 'own-password'))
        # ほかの管理者は、今までどおり変えられる。
        self.store.update_user('second', password='other-password')
        self.store.delete_user('second')

    def test_existing_database_settles_once_and_never_moves(self):
        self.run_sql('DELETE FROM auth_meta')
        reopened = user_auth.UserStore(self.db)
        self.assertEqual(reopened.primary_state()['username'], 'root')
        self.run_sql("UPDATE auth_users SET disabled=1 WHERE username='root'")
        state = user_auth.UserStore(self.db).primary_state()
        self.assertEqual((state['username'], state['ok']), ('root', False))
        self.assertIn('reset-admin.bat', state['reason'])

    def test_promoting_the_first_admin_protects_them(self):
        self.run_sql('DELETE FROM auth_users')
        self.run_sql('DELETE FROM auth_meta')
        self.assertTrue(self.store.primary_state()['ok'])
        self.store.create_user('later', 'later-password', 'chat')
        self.assertFalse(self.store.primary_state()['ok'])
        self.store.update_user('later', role='admin')
        self.assertEqual(self.store.primary_state()['username'], 'later')

    def recovery(self, *answers, password='fresh-password'):
        with mock.patch('builtins.input', side_effect=answers), \
                mock.patch.object(
                    user_auth_cli.getpass, 'getpass', return_value=password,
                    side_effect=None if password else KeyboardInterrupt), \
                contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            user_auth_cli._cli(['--db', str(self.path), 'admin-recovery'])
        return out.getvalue()

    def test_recovery_menu_resets_and_revives_the_primary(self):
        token = self.store.create_session('root', 3600)
        self.run_sql("UPDATE auth_users SET disabled=1, role='chat'"
                     " WHERE username='root'")
        out = self.recovery('1')
        self.assertNotIn('fresh-password', out)
        self.assertTrue(self.store.primary_state()['ok'])
        self.assertIsNone(self.store.resolve_session(token))
        self.assertEqual(self.store.verify_credentials(
            'root', 'fresh-password')['role'], 'admin')
        self.assertEqual(self.rows()[-1], (
            'user_updated', 'succeeded', '設置PCの操作者', 'root'))

    def test_recovery_menu_moves_the_protection(self):
        self.recovery('2', '1')
        self.assertEqual(self.store.primary_state()['username'], 'second')
        self.assertEqual(self.rows()[-1][0], 'primary_admin_changed')
        self.store.delete_user('root')
        with self.assertRaises(SystemExit):
            self.recovery('2', '1')  # 替えられる相手がいない
        before = self.rows()
        self.recovery('0')
        self.recovery(EOFError())
        self.recovery('1', password=None)
        self.assertEqual(self.rows(), before)

    def test_recovery_menu_registers_when_nobody_is_left(self):
        lose_primary(self.store)
        self.recovery('3', 'rescue')
        self.assertEqual(self.store.primary_state(),
                         {'username': 'rescue', 'ok': True, 'reason': None})


class InvitationStoreTest(Case):
    def setUp(self):
        super().setUp()
        self.root = self.store.create_user('root', 'root-password', 'admin')
        self.root_id = self.store.get_principal_user('root')['user_id']

    def invite(self, role='chat'):
        return self.store.create_invitation(role, None, self.root_id)

    def test_link_works_once_and_is_never_stored(self):
        row, token = self.invite('developer')
        with closing(self.db()) as c:
            self.assertNotIn(token, '\n'.join(c.iterdump()))
        user = self.store.accept_invitation(token, 'guest', 'guest-password')
        self.assertEqual(user['role'], 'developer')
        with self.assertRaises(InvitationError):
            self.store.accept_invitation(token, 'guest2', 'guest-password')
        self.assertEqual(self.store.list_invitations(), [])
        with closing(self.db()) as c:
            self.assertNotIn(token, '\n'.join(c.iterdump()))
        self.assertEqual(self.rows()[-1],
                         ('user_created', 'succeeded', 'guest', 'guest'))
        self.assertIn(row['id'][:8], self.store.audit.rows(1)[0]['detail'])

    def test_input_mistakes_do_not_use_up_the_link(self):
        _, token = self.invite()
        for name, password in (('root', 'guest-password'),
                               ('guest', 'short'), ('だめ', 'guest-password')):
            with self.assertRaises(UserAuthError) as caught:
                self.store.accept_invitation(token, name, password)
            self.assertNotIsInstance(caught.exception, InvitationError)
        self.store.accept_invitation(token, 'guest', 'guest-password')

    def test_expired_revoked_and_orphaned_links_stop(self):
        _, expired = self.invite()
        self.now += INVITE_TTL
        row, revoked = self.invite()
        self.store.revoke_invitation(row['id'])
        with self.assertRaises(UserAuthError):
            self.store.revoke_invitation(row['id'])
        self.store.create_user('second', 'second-password', 'admin')
        second = self.store.get_principal_user('second')['user_id']
        _, orphaned = self.store.create_invitation('admin', None, second)
        self.store.check_invitation(orphaned)
        self.store.update_user('second', role='chat')
        for token in (expired, revoked, orphaned, '', None, 'x' * 5000):
            with self.assertRaises(InvitationError):
                self.store.check_invitation(token)

    def test_open_links_are_limited(self):
        for _ in range(MAX_OPEN):
            self.invite()
        with self.assertRaisesRegex(UserAuthError, '取り消して'):
            self.invite()
        self.now += INVITE_TTL  # 期限切れは数えない
        self.invite()

    def test_two_people_cannot_use_one_link(self):
        _, token = self.invite()
        gate, results = threading.Barrier(2), []

        def use(name):
            gate.wait()
            try:
                results.append(self.store.accept_invitation(
                    token, name, 'guest-password')['username'])
            except InvitationError:
                results.append(None)
        threads = [threading.Thread(target=use, args=(n,)) for n in 'ab']
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(len(results), 2)
        self.assertEqual(results.count(None), 1)
        self.assertEqual(len(self.store.list_users()), 2)

    def test_unrecordable_acceptance_changes_nothing(self):
        _, token = self.invite()
        self.run_sql(BLOCK)
        with self.assertRaises(sqlite3.Error):
            self.store.accept_invitation(token, 'guest', 'guest-password')
        self.assertIsNone(self.store.get_user('guest'))
        self.store.check_invitation(token)


class InvitationRelayTest(Case):
    def setUp(self):
        super().setUp()
        self.store.create_user('root', 'root-password', 'admin')
        self.config = {}
        with mock.patch.object(mcp_gateway.local_config, 'load',
                               lambda: self.config):
            app = mcp_gateway.create_gateway(
                b'mcp-remote', 'studio-mcp', 'testclient', b'web-ui-key',
                'studio-main', user_store=self.store)
        self.c = TestClient(app, base_url='https://testserver')
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        self.c.headers.update({'Origin': 'https://studio.example',
                               'X-Forwarded-For': '198.51.100.7'})

    def post(self, name, body, **headers):
        return self.c.post(mcp_gateway.PREFIX + '/invite/' + name, json=body,
                           headers=headers)

    def test_accept_then_login(self):
        _, token = self.store.create_invitation('chat')
        self.assertEqual(self.post('check', {'token': token}).json()['role'],
                         'chat')
        guest = {'username': 'guest', 'password': 'guest-password'}
        # 開いた人が、ロールを書き足しても効かない。
        r = self.post('accept', {'token': token, **guest, 'role': 'admin'})
        self.assertEqual((r.status_code, r.json()),
                         (200, {'username': 'guest', 'role': 'chat'}))
        self.assertEqual(self.c.post(mcp_gateway.PREFIX + '/session',
                                     json=guest).status_code, 204)
        self.assertEqual(self.post('accept', {
            'token': token, **guest}).status_code, 410)
        row = self.store.audit.rows(1)[0]
        self.assertEqual((row['event'], row['status'], row['client']),
                         ('invitation_used', 'refused', '198.51.100.7'))

    def test_bad_requests_and_repeated_wrong_links(self):
        _, token = self.store.create_invitation('chat')
        good = {'token': token}
        self.assertEqual(self.post(
            'check', good, Origin='https://evil.example').status_code, 403)
        self.assertEqual(self.post(
            'check', {'token': 'x' * 9000}).status_code, 400)
        self.assertEqual(self.post('check', ['x']).status_code, 400)
        for _ in range(10):
            self.assertEqual(self.post(
                'check', {'token': 'wrong'}).status_code, 410)
        self.assertEqual(self.post('check', good).status_code, 429)
        # 止まるのは、失敗を続けた送信元だけ。
        self.assertEqual(self.post('check', good, **{
            'X-Forwarded-For': '198.51.100.8'}).status_code, 200)

    def test_switch_stops_acceptance_without_restart(self):
        _, token = self.store.create_invitation('chat')
        self.config['development'] = {
            'capability_operations': {'admin.user_manage': False}}
        self.assertEqual(self.post('check', {'token': token}).status_code, 403)
        self.config.clear()
        self.assertEqual(self.post('check', {'token': token}).status_code, 200)


class PrimaryRoutesTest(AppCopyCase):
    """Studio 本体の入口。"""

    def key(self):
        c = TestClient(self.m.app, client=('127.0.0.1', 50000))
        c.headers['Authorization'] = 'Bearer ' + self.m.API_KEY
        return c

    def login(self, name):
        c = TestClient(self.m.app, client=('127.0.0.1', 50000))
        self.assertEqual(c.post('/api/auth/login', json={
            'username': name, 'password': name + '-password'}).status_code, 200)
        return c

    def prepare(self):
        for name in ('root', 'second'):
            self.m.S.user_store.create_user(name, name + '-password', 'admin')

    def test_other_admins_and_shared_key_cannot_change_the_primary(self):
        self.prepare()
        body = {'password': 'stolen-password', 'confirm': True}
        for c in (self.key(), self.login('second')):
            self.assertEqual(c.patch('/api/auth/users/root',
                                     json=body).status_code, 400)
            self.assertEqual(c.delete('/api/auth/users/root').status_code, 400)
        root = self.login('root')
        self.assertEqual(root.get('/api/auth/users').json()['primary'],
                         {'username': 'root', 'ok': True, 'reason': None})
        self.assertEqual(root.patch('/api/auth/users/root', json={
            'password': 'my-own-password', 'confirm': True}).status_code, 200)

    def test_problem_is_shown_to_admins_only(self):
        self.prepare()
        self.m.S.user_store.create_user('kid', 'kid-password', 'chat')
        lose_primary(self.m.S.user_store)
        self.assertIn('reset-admin.bat', self.login('second').get(
            '/api/auth/me').json()['primary_problem'])
        self.assertIsNone(self.login('kid').get(
            '/api/auth/me').json()['primary_problem'])

    def test_outside_failures_do_not_lock_the_local_login(self):
        self.prepare()
        lan = TestClient(self.m.app, client=('203.0.113.9', 50000))
        relayed = TestClient(self.m.app, client=('127.0.0.1', 50000))
        relayed.headers[user_auth.GATEWAY_SIG_HEADER] = 'x'
        for c in (lan, relayed):
            codes = [c.post('/api/auth/login', json={
                'username': 'root', 'password': 'x' * 300}).status_code
                for _ in range(6)]
            self.assertEqual(codes, [401] * 5 + [429])
        self.login('root')

    def test_invitation_routes(self):
        self.prepare()
        root = self.login('root')
        self.m.S.CONFIG.pop('remote', None)
        self.m.S.CONFIG.pop('remote_login', None)
        url = '/api/auth/invitations'
        self.assertFalse(root.get('/api/auth/users').json()['can_invite'])
        self.assertEqual(root.post(url, json={'role': 'chat'}).status_code, 400)
        self.m.S.CONFIG['remote'] = {'public_url': PUBLIC}
        made = root.post(url, json={'role': 'chat'})
        self.assertEqual(made.status_code, 201)
        link = made.json()['url']
        self.assertTrue(link.startswith(PUBLIC + 'invite#'))
        listed = root.get(url)
        self.assertNotIn(link.split('#')[1], listed.text)
        self.assertEqual(root.post(url, json={'role': 'x'}).status_code, 400)
        outside = TestClient(self.m.app, client=('203.0.113.9', 50000))
        outside.headers['Authorization'] = 'Bearer ' + self.m.API_KEY
        self.assertEqual(outside.post(url, json={'role': 'chat'}
                                      ).status_code, 403)
        self.assertEqual(root.delete(
            url + '/' + made.json()['id']).status_code, 200)
        self.assertEqual(root.get(url).json(), {'invitations': []})

    def test_page_shell_is_public_and_listed_in_both_places(self):
        self.assertEqual(set(self.m.PUBLIC_PAGES),
                         set(mcp_gateway.PUBLIC_PAGES))
        static = Path(self.tmp.name) / 'static'
        static.mkdir()
        for name in ('invite.html', 'invite.js', 'invite.css',
                     'index-invite.js'):
            shutil.copy(Path(__file__).parents[1] / 'static' / name, static)
        c = TestClient(self.m.app)
        for path in ('/invite', '/static/invite.js', '/static/invite.css',
                     '/assets/index-invite.js'):
            self.assertEqual(c.get(path).status_code, 200, path)
