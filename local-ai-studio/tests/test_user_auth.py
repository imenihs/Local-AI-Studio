# -*- coding: utf-8 -*-
"""ユーザ別ログインとロール権限（studio/user_auth.py + app.py + mcp_gateway.py）のテスト。

確認範囲:
- パスワードハッシュ（平文保存なし）・経路分類・ロール判定の単体
- ユーザ保存・セッション・最後のadmin保護
- Studio 本体: APIキー互換、ユーザログイン、カテゴリ別403、
  ユーザ管理のローカル限定（許可ネットワーク直接のみ）
- 中継: ユーザログイン、ロールで止まる中継、署名付きユーザ申告、
  ログインコード発行の admin 限定
"""
import importlib.util
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

import mcp_gateway
from studio import user_auth
from studio.user_auth import UserAuthError, UserStore


def memory_store(clock=None):
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    db_path = Path(tmp.name) / 'auth.sqlite3'

    def factory():
        conn = sqlite3.connect(db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    store = UserStore(factory, clock=clock or time.time)
    store._tmp = tmp  # テスト終了まで保持
    return store


class HashAndClassificationTest(unittest.TestCase):
    def test_password_hash_roundtrip_and_no_plaintext(self):
        stored = user_auth.hash_password('correct horse battery')
        self.assertTrue(stored.startswith('scrypt$'))
        self.assertNotIn('correct', stored)
        self.assertTrue(user_auth.verify_password('correct horse battery', stored))
        self.assertFalse(user_auth.verify_password('wrong password', stored))
        self.assertFalse(user_auth.verify_password('x', 'not-a-hash'))
        # 改竄された過大パラメータは計算せず不一致
        self.assertFalse(user_auth.verify_password(
            'x', 'scrypt$1073741824$8$1$AAAAAAAAAAAAAAAAAAAAAA==$' + 'A' * 43 + '='))
        with self.assertRaises(UserAuthError):
            user_auth.hash_password('short')

    def test_required_category(self):
        cases = {
            '/api/chats': 'chat', '/api/chat': 'chat',
            '/api/chats/abc/attachments': 'chat',
            '/v1/chat/completions': 'chat', '/api/v1/tasks': 'chat',
            '/api/v1/dev/jobs': 'dev', '/api/v1/delegate': 'dev',
            '/api/v1/vram': 'dev', '/ide/auto/v1/models': 'dev',
            '/api/chats/abc/ide': 'dev',
            '/api/v1/remote/ssh/operation': 'remote',
            '/api/v1/remote/agent/jobs': 'remote',
            '/api/v1/remote/status': 'remote',
            '/api/v1/remote/settings': 'settings',
            '/api/v1/remote/agents': 'settings',
            '/api/v1/remote/agents/x/revoke': 'settings',
            '/api/settings/rules': 'settings',
            '/api/auth/users': 'settings',
            '/api/continue-config': 'settings',
            '/api/remote-login-code': 'settings',
            '/api/auth/me': 'chat', '/api/auth/password': 'chat',
            '/mcp': 'admin', '/api/unknown-new-api': 'admin',
            '/api/../api/chats': 'admin',
        }
        for path, expected in cases.items():
            self.assertEqual(user_auth.required_category(path), expected, path)

    def test_role_matrix(self):
        # chat はただのAIチャット。operator は他PC操作可・設定不可。admin は全部。
        self.assertTrue(user_auth.role_allows('chat', '/api/chats'))
        self.assertFalse(user_auth.role_allows('chat', '/api/v1/dev/jobs'))
        self.assertFalse(user_auth.role_allows('chat', '/api/v1/remote/ssh/operation'))
        self.assertTrue(user_auth.role_allows('operator', '/api/v1/remote/ssh/operation'))
        self.assertTrue(user_auth.role_allows('operator', '/api/v1/dev/jobs'))
        self.assertFalse(user_auth.role_allows('operator', '/api/v1/remote/settings'))
        self.assertFalse(user_auth.role_allows('operator', '/api/auth/users'))
        self.assertFalse(user_auth.role_allows('operator', '/mcp'))
        self.assertTrue(user_auth.role_allows('admin', '/mcp'))
        self.assertFalse(user_auth.role_allows('unknown-role', '/api/chats'))


class UserStoreTest(unittest.TestCase):
    def test_create_verify_disable_and_sessions(self):
        now = [1_800_000_000.0]
        store = memory_store(clock=lambda: now[0])
        store.create_user('alice', 'alice-password', 'chat')
        with self.assertRaises(UserAuthError):
            store.create_user('alice', 'alice-password', 'chat')
        with self.assertRaises(UserAuthError):
            store.create_user('bad name!', 'alice-password', 'chat')
        with self.assertRaises(UserAuthError):
            store.create_user('bob', 'bob-password', 'superuser')
        self.assertEqual(store.verify_credentials('alice', 'alice-password')['role'],
                         'chat')
        self.assertIsNone(store.verify_credentials('alice', 'wrong-password'))
        self.assertIsNone(store.verify_credentials('nobody', 'alice-password'))
        token = store.create_session('alice', 3600)
        self.assertEqual(store.resolve_session(token)['username'], 'alice')
        now[0] += 3601
        self.assertIsNone(store.resolve_session(token))  # 期限切れ
        token = store.create_session('alice', 3600)
        store.update_user('alice', role='operator')  # 変更で旧セッション失効
        self.assertIsNone(store.resolve_session(token))
        self.assertEqual(store.get_role('alice'), 'operator')
        store.update_user('alice', disabled=True)
        self.assertIsNone(store.verify_credentials('alice', 'alice-password'))
        self.assertIsNone(store.get_role('alice'))

    def test_last_admin_guard(self):
        store = memory_store()
        store.create_user('root', 'root-password', 'admin')
        for change in (lambda: store.delete_user('root'),
                       lambda: store.update_user('root', disabled=True),
                       lambda: store.update_user('root', role='chat')):
            with self.assertRaises(UserAuthError):
                change()
        store.create_user('root2', 'root2-password', 'admin')
        store.delete_user('root')  # 2人いれば消せる
        self.assertIsNone(store.get_user('root'))


class StudioAppAuthTest(unittest.TestCase):
    """app.py コピー上で、APIキー互換とユーザログインの両立を確認する。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        base = Path(self.tmp.name)
        src = Path(__file__).parents[1]
        for name in ('app.py', 'config.json'):
            shutil.copy(src / name, base / name)
        spec = importlib.util.spec_from_file_location(
            'user_auth_app_' + str(time.time_ns()), base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        spec.loader.exec_module(self.m)
        self.addCleanup(self.tmp.cleanup)

    def client(self, host='127.0.0.1'):
        c = TestClient(self.m.app, client=(host, 12345))
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_api_key_compat_and_user_roles(self):
        admin = self.client()
        admin.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        # 従来どおり API キーで全権限。ユーザ登録は許可NW直接+confirm必須。
        self.assertEqual(admin.get('/api/chats').status_code, 200)
        r = admin.post('/api/auth/users', json={
            'username': 'alice', 'password': 'alice-password',
            'role': 'chat', 'confirm': True})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertNotIn('password', r.text)
        r = admin.post('/api/auth/users', json={
            'username': 'ops', 'password': 'ops-password',
            'role': 'operator', 'confirm': True})
        self.assertEqual(r.status_code, 201, r.text)
        # confirm 無しは登録できない
        self.assertEqual(admin.post('/api/auth/users', json={
            'username': 'eve', 'password': 'eve-password'}).status_code, 400)

        # chat ユーザ: チャット可、開発/他PC/設定/MCP は403
        alice = self.client()
        r = alice.post('/api/auth/login', json={
            'username': 'alice', 'password': 'alice-password'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['role'], 'chat')
        self.assertIn('httponly', r.headers['set-cookie'].lower())
        self.assertEqual(alice.get('/api/chats').status_code, 200)
        self.assertEqual(alice.get('/api/auth/me').json()['username'], 'alice')
        for path in ('/api/v1/dev/jobs', '/api/v1/remote/status',
                     '/api/v1/remote/settings', '/api/auth/users',
                     '/api/settings/rules', '/mcp'):
            self.assertEqual(alice.get(path).status_code, 403, path)
        # 明示した誤 Bearer はセッションへフォールバックしない
        self.assertEqual(alice.get(
            '/api/chats', headers={'Authorization': 'Bearer wrong'}).status_code, 401)
        # ログアウトでセッション失効
        self.assertEqual(alice.post('/api/auth/logout').status_code, 200)
        self.assertEqual(alice.get('/api/chats').status_code, 401)
        # 誤パスワードは理由を区別しない401
        self.assertEqual(alice.post('/api/auth/login', json={
            'username': 'alice', 'password': 'nope-nope'}).status_code, 401)
        self.assertEqual(alice.post('/api/auth/login', json={
            'username': 'ghost', 'password': 'nope-nope'}).status_code, 401)

        # operator: 他PC操作の入口（status）可、設定系は403
        ops = self.client()
        self.assertEqual(ops.post('/api/auth/login', json={
            'username': 'ops', 'password': 'ops-password'}).status_code, 200)
        self.assertEqual(ops.get('/api/v1/remote/status').status_code, 200)
        self.assertEqual(ops.get('/api/v1/remote/settings').status_code, 403)
        self.assertEqual(ops.get('/api/auth/users').status_code, 403)

    def test_user_management_is_local_only(self):
        # 許可ネットワーク外（公開IP）からは API キーでもユーザ管理できない
        outside = self.client(host='203.0.113.9')
        outside.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        self.assertEqual(outside.get('/api/chats').status_code, 200)
        self.assertEqual(outside.post('/api/auth/users', json={
            'username': 'mallory', 'password': 'mallory-password',
            'role': 'admin', 'confirm': True}).status_code, 403)
        self.assertEqual(outside.get('/api/auth/users').status_code, 403)
        # 転送ヘッダ付き（プロキシ経由）も直接アクセスとみなさない
        local = self.client()
        local.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY,
                              'X-Forwarded-For': '203.0.113.9'})
        self.assertEqual(local.get('/api/auth/users').status_code, 403)


class GatewayUserLoginTest(unittest.TestCase):
    def setUp(self):
        self.store = memory_store()
        self.store.create_user('alice', 'alice-password', 'chat')
        self.store.create_user('root', 'root-password', 'admin')
        app = mcp_gateway.create_gateway(
            b'mcp-remote', 'studio-mcp', 'testclient', b'web-ui-key',
            'studio-main', user_store=self.store)
        self.c = TestClient(app, base_url='https://testserver')
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        self.upstream = []

        def handler(request):
            self.upstream.append(request)
            return httpx.Response(200, stream=httpx.ByteStream(b'[]'),
                                  headers={'content-type': 'application/json'})

        app.state.upstream = httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url='http://127.0.0.1:8765')
        self.origin = {'Origin': 'https://studio.example'}
        self.prefix = mcp_gateway.PREFIX

    def login(self, username, password):
        return self.c.post(self.prefix + '/session', headers=self.origin,
                           json={'username': username, 'password': password})

    def test_chat_user_relayed_with_signed_identity_and_dev_blocked(self):
        self.assertEqual(self.login('alice', 'wrong-password').status_code, 401)
        self.assertEqual(self.login('alice', 'alice-password').status_code, 204)
        r = self.c.get(self.prefix + '/api/chats', headers=self.origin)
        self.assertEqual(r.status_code, 200, r.text)
        sent = self.upstream[-1]
        self.assertEqual(sent.headers['x-localai-user'], 'alice')
        self.assertTrue(user_auth.verify_user_header(
            'studio-main', 'alice', sent.headers['x-localai-user-ts'],
            sent.headers['x-localai-user-sig']))
        # 開発系・設定系は中継前に403で止まり、上流へ届かない
        before = len(self.upstream)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/dev/jobs', headers=self.origin).status_code, 403)
        self.assertEqual(self.c.get(
            self.prefix + '/api/continue-config', headers=self.origin).status_code, 403)
        self.assertEqual(len(self.upstream), before)
        # ログインコード（全権限セッションになる）は chat ユーザに発行しない
        self.assertEqual(self.c.get(
            self.prefix + '/session/code', headers=self.origin).status_code, 401)

    def test_admin_user_and_key_session_still_work(self):
        self.assertEqual(self.login('root', 'root-password').status_code, 204)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/dev/jobs', headers=self.origin).status_code, 200)
        self.assertEqual(self.c.get(
            self.prefix + '/session/code', headers=self.origin).status_code, 200)
        # 従来の Web UI キーセッションもそのまま使える
        r = self.c.post(self.prefix + '/session',
                        headers={**self.origin,
                                 'Authorization': 'Bearer web-ui-key'})
        self.assertEqual(r.status_code, 204)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/dev/jobs', headers=self.origin).status_code, 200)
        self.assertNotIn('x-localai-user', self.upstream[-1].headers)


if __name__ == '__main__':
    unittest.main()
