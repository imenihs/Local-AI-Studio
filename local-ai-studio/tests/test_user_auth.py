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
        # 上限超えパスワードは scrypt を回さず不一致(ログイン口の資源枯渇防止)
        self.assertFalse(user_auth.verify_password('x' * 257, stored))
        store = memory_store()
        store.create_user('alice', 'correct horse battery', 'chat')
        self.assertIsNone(store.verify_credentials('alice', 'x' * 100000))
        self.assertIsNone(store.verify_credentials('a' * 100000, 'whatever123'))
        self.assertIsNotNone(store.verify_credentials('alice', 'correct horse battery'))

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


def lose_primary(store):
    """消せない管理者の登録が、いない人を指している状態を作る。"""
    with closing(store.db_factory()) as c:
        c.execute("UPDATE auth_meta SET value='gone' WHERE key='primary_admin'")
        c.commit()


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

    def test_last_admin_concurrent_removal_both_orders(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        for first, second in (('root', 'root2'), ('root2', 'root')):
            for operation in ('demote', 'disable', 'delete'):
                with self.subTest(first=first, operation=operation):
                    store = memory_store()
                    self.addCleanup(store._tmp.cleanup)
                    for name in ('root', 'root2'):
                        store.create_user(name, name+'-password', 'admin')
                    lose_primary(store)
                    tokens = {name: store.create_session(name, 3600)
                              for name in ('root', 'root2')}
                    # 一方の検査と書込を未確定状態で保持し、他方を別接続で開始。
                    started = threading.Event()
                    def remove_second():
                        started.set()
                        try:
                            if operation == 'delete':
                                store.delete_user(second)
                            elif operation == 'disable':
                                store.update_user(second, disabled=True)
                            else:
                                store.update_user(second, role='chat')
                        except UserAuthError as exc:
                            return str(exc)
                        return 'unexpected success'
                    with closing(store.db_factory()) as c:
                        c.execute('BEGIN IMMEDIATE')
                        store._update_user_in_tx(c, first, role='chat')
                        with ThreadPoolExecutor(max_workers=1) as executor:
                            future = executor.submit(remove_second)
                            try:
                                self.assertTrue(started.wait(3))
                                # 先行更新の未確定状態は別接続から見えない。
                                self.assertEqual(store.get_role(first), 'admin')
                            finally:
                                c.commit()
                            self.assertIn('最後の有効な admin', future.result(timeout=10))
                    self.assertEqual(store.get_role(first), 'chat')
                    self.assertEqual(store.get_role(second), 'admin')
                    self.assertIsNone(store.resolve_session(tokens[first]))
                    self.assertEqual(store.resolve_session(tokens[second])['role'], 'admin')

    def test_user_transaction_rollback_and_public_failure(self):
        store = memory_store()
        self.addCleanup(store._tmp.cleanup)
        # 先に登録した人が消せない管理者になるので、変える相手は2人目にする。
        store.create_user('root2', 'root2-password', 'admin')
        store.create_user('root', 'root-password', 'admin')
        token = store.create_session('root', 3600)
        original = store.get_user('root')
        with closing(store.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            result = store._update_user_in_tx(c, 'root', role='chat')
            self.assertEqual(result['role'], 'chat')
            self.assertTrue(c.in_transaction)
            self.assertIsNone(c.execute("SELECT 1 FROM auth_sessions WHERE username='root'").fetchone())
            self.assertEqual(store.get_user('root'), original)
            c.rollback()
        self.assertEqual(store.get_user('root'), original)
        self.assertIsNotNone(store.resolve_session(token))
        with closing(store.db_factory()) as c:
            # 更新後のセッション失効失敗と、失効後のユーザ削除失敗。
            c.execute("""CREATE TRIGGER fail_session BEFORE DELETE ON auth_sessions
                         WHEN OLD.username='root' BEGIN SELECT RAISE(ABORT,'fixture'); END""")
            c.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            store.update_user('root', role='chat')
        self.assertEqual(store.get_user('root'), original)
        self.assertIsNotNone(store.resolve_session(token))
        with closing(store.db_factory()) as c:
            c.execute('DROP TRIGGER fail_session')
            c.execute("""CREATE TRIGGER fail_user BEFORE DELETE ON auth_users
                         WHEN OLD.username='root' BEGIN SELECT RAISE(ABORT,'fixture'); END""")
            c.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            store.delete_user('root')
        self.assertEqual(store.get_user('root'), original)
        self.assertIsNotNone(store.resolve_session(token))
        with closing(store.db_factory()) as c:
            c.execute('DROP TRIGGER fail_user')
            c.commit()
            c.execute('BEGIN IMMEDIATE')
            self.assertTrue(store._delete_user_in_tx(c, 'root')['deleted'])
            self.assertTrue(c.in_transaction)
            c.rollback()
        self.assertEqual(store.get_user('root'), original)
        self.assertIsNotNone(store.resolve_session(token))
        self.assertTrue(store.delete_user('root')['deleted'])
        self.assertIsNone(store.get_user('root'))
        self.assertIsNone(store.resolve_session(token))

    def test_user_internal_transaction_required(self):
        store = memory_store()
        self.addCleanup(store._tmp.cleanup)
        store.create_user('root', 'root-password', 'admin')
        with closing(store.db_factory()) as c:
            with self.assertRaises(UserAuthError):
                store._update_user_in_tx(c, 'root', role='chat')
            with self.assertRaises(UserAuthError):
                store._delete_user_in_tx(c, 'root')
            self.assertFalse(c.in_transaction)
        self.assertEqual(store.get_role('root'), 'admin')

    def test_session_issuance_requires_active_user(self):
        # 無効化・削除後と不存在ユーザには発行せず、残存セッションもない。
        store = memory_store()
        self.addCleanup(store._tmp.cleanup)
        store.create_user('alice', 'alice-password', 'chat')
        store.update_user('alice', disabled=True)
        with self.assertRaises(UserAuthError):
            store.create_session('alice', 3600)
        with self.assertRaises(UserAuthError):
            store.create_session('ghost', 3600)
        store.create_user('bob', 'bob-password', 'chat')
        store.delete_user('bob')
        with self.assertRaises(UserAuthError):
            store.create_session('bob', 3600)
        with closing(store.db_factory()) as c:
            self.assertEqual(c.execute(
                'SELECT COUNT(*) FROM auth_sessions').fetchone()[0], 0)
        with closing(store.db_factory()) as c:
            with self.assertRaises(UserAuthError):
                store._create_session_in_tx(c, 'alice', 'x', 3600)
            self.assertFalse(c.in_transaction)

    def test_session_issuance_race_with_disable_and_delete_both_orders(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        for operation in ('disable', 'delete'):
            with self.subTest(operation=operation):
                store = memory_store()
                self.addCleanup(store._tmp.cleanup)
                store.create_user('alice', 'alice-password', 'chat')
                # 発行を未確定で保持し、無効化・削除を別接続で開始する。
                # 後段操作が確定した時点で発行済みセッションも失効する。
                started = threading.Event()
                def remove_user():
                    started.set()
                    if operation == 'delete':
                        store.delete_user('alice')
                    else:
                        store.update_user('alice', disabled=True)
                    return 'removed'
                with closing(store.db_factory()) as c:
                    c.execute('BEGIN IMMEDIATE')
                    store._create_session_in_tx(c, 'alice', 'race-token', 3600)
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        future = executor.submit(remove_user)
                        try:
                            self.assertTrue(started.wait(3))
                            # 未確定セッションは別接続から見えない（読取のみで確認。
                            # resolve_sessionは期限切れ掃除で書くためロックに当たる）。
                            with closing(store.db_factory()) as other:
                                self.assertIsNone(other.execute(
                                    'SELECT 1 FROM auth_sessions'
                                    " WHERE username='alice'").fetchone())
                        finally:
                            c.commit()
                        self.assertEqual(future.result(timeout=10), 'removed')
                self.assertIsNone(store.resolve_session('race-token'))
                with closing(store.db_factory()) as c:
                    self.assertEqual(c.execute(
                        "SELECT COUNT(*) FROM auth_sessions"
                        " WHERE username='alice'").fetchone()[0], 0)
                # 逆順（無効化・削除が先）では発行自体が拒否される。
                with self.assertRaises(UserAuthError):
                    store.create_session('alice', 3600)

    def test_session_expiry_and_login_limiter_retry_after(self):
        now = [1_800_000_000.0]
        store = memory_store(clock=lambda: now[0])
        store.create_user('alice', 'alice-password', 'chat')
        token = store.create_session('alice', 3600)
        self.assertEqual(store.resolve_session(token)['session_expires'],
                         now[0] + 3600)
        limiter = user_auth.LoginLimiter(per_key=2, total=3, window=600,
                                         clock=lambda: now[0])
        limiter.record('alice|127.0.0.1')
        self.assertEqual(limiter.retry_after('alice|127.0.0.1'), 0)
        now[0] += 100
        limiter.record('alice|127.0.0.1')
        self.assertTrue(limiter.locked('alice|127.0.0.1'))
        self.assertEqual(limiter.retry_after('alice|127.0.0.1'), 500)
        now[0] += 501
        self.assertFalse(limiter.locked('alice|127.0.0.1'))

    def test_last_admin_guard(self):
        # 消せない管理者の登録が崩れていても、最後の1人は残す。
        store = memory_store()
        store.create_user('root', 'root-password', 'admin')
        lose_primary(store)
        # 止めた操作・対象・次アクションが文言で分かる（タスクAW）。
        for change, action in (
                (lambda: store.delete_user('root'), '削除'),
                (lambda: store.update_user('root', disabled=True), '無効化'),
                (lambda: store.update_user('root', role='chat'), '降格'),
                (lambda: store.update_user('root', role='chat',
                                           disabled=True), '降格・無効化')):
            with self.assertRaises(UserAuthError) as ctx:
                change()
            message = str(ctx.exception)
            self.assertIn(f'最後の有効な admin「root」は{action}できません',
                          message)
            self.assertIn('別の有効な admin を追加するか', message)
            self.assertIn('無効化中の admin を有効化', message)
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

        # operator: 第1段階では他PC操作も含め個別開発経路は閉鎖（403）、
        # 設定系も403。チャットは従来どおり可。
        ops = self.client()
        self.assertEqual(ops.post('/api/auth/login', json={
            'username': 'ops', 'password': 'ops-password'}).status_code, 200)
        self.assertEqual(ops.get('/api/chats').status_code, 200)
        r = ops.get('/api/v1/remote/status')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()['code'], 'EXECUTION_NOT_AVAILABLE')
        self.assertEqual(ops.get('/api/v1/remote/settings').status_code, 403)
        self.assertEqual(ops.get('/api/auth/users').status_code, 403)

    def test_auth_error_guidance_and_session_expiry_display(self):
        admin = self.client()
        admin.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        admin.post('/api/auth/users', json={
            'username': 'alice', 'password': 'alice-password',
            'role': 'chat', 'confirm': True})
        # 未ログインと期限切れCookieを区別して案内する（存在有無は漏らさない）
        anon = self.client()
        r = anon.get('/api/chats')
        self.assertEqual((r.status_code, r.json()['code']),
                         (401, 'LOGIN_REQUIRED'))
        self.assertIn('ログイン', r.json()['detail'])
        anon.cookies.set('localai_user_session', 'bogus-token')
        r = anon.get('/api/chats')
        self.assertEqual(r.json()['code'], 'SESSION_EXPIRED_OR_INVALID')
        self.assertIn('期限切れ', r.json()['detail'])
        # ログイン応答と me にセッション期限が出る
        alice = self.client()
        r = alice.post('/api/auth/login', json={
            'username': 'alice', 'password': 'alice-password'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertGreater(r.json()['session_expires_at'], time.time())
        self.assertGreater(r.json()['session_ttl_seconds'], 0)
        me = alice.get('/api/auth/me').json()
        self.assertIsNotNone(me['session_expires_at'])
        self.assertGreater(me['session_expires_in_seconds'], 0)
        # 権限不足は不足権限の日本語名と次アクションを出す（既存項目は維持）
        r = alice.get('/api/auth/users')
        self.assertEqual(r.status_code, 403)
        body = r.json()
        self.assertEqual(body['error'], 'Forbidden')
        self.assertEqual(body['code'], 'INSUFFICIENT_ROLE')
        self.assertEqual(body['required'], 'settings')
        self.assertEqual(body['required_label'], '設定')
        self.assertEqual(body['next_action'], 'contact_admin')
        self.assertIn('設定', body['detail'])
        # 誤Bearer・誤パスワードは理由を区別しない共通コード
        r = alice.get('/api/chats',
                      headers={'Authorization': 'Bearer wrong-key'})
        self.assertEqual(r.json()['code'], 'INVALID_CREDENTIALS')
        r = alice.post('/api/auth/login', json={
            'username': 'ghost', 'password': 'nope-nope'})
        self.assertEqual((r.status_code, r.json()['code']),
                         (401, 'INVALID_CREDENTIALS'))
        # ログイン制限は再試行までの秒数を本文とヘッダで返す
        for _ in range(5):
            alice.post('/api/auth/login', json={
                'username': 'carol', 'password': 'nope-nope'})
        r = alice.post('/api/auth/login', json={
            'username': 'carol', 'password': 'nope-nope'})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()['code'], 'LOGIN_RATE_LIMITED')
        self.assertGreater(r.json()['retry_after_seconds'], 0)
        self.assertEqual(int(r.headers['retry-after']),
                         r.json()['retry_after_seconds'])

    def test_admin_session_via_proxy_can_change_settings_promote_and_git(self):
        # admin ユーザセッションがあれば、プロキシ経由（公開IP＋転送
        # ヘッダー）でも設定変更・正式反映・git操作のゲートを通る。
        # operator はプロキシ経由では不可のまま、許可NW直接は従来どおり。
        admin = self.client()
        admin.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        for username, role in (('root', 'admin'), ('ops', 'operator')):
            r = admin.post('/api/auth/users', json={
                'username': username, 'password': username + '-password',
                'role': role, 'confirm': True})
            self.assertEqual(r.status_code, 201, r.text)
        proxy = {'X-Forwarded-For': '203.0.113.9'}

        root = self.client(host='203.0.113.9')
        self.assertEqual(root.post('/api/auth/login', json={
            'username': 'root', 'password': 'root-password'}).status_code, 200)
        self.assertEqual(root.get(
            '/api/v1/remote/settings', headers=proxy).status_code, 200)
        r = root.put('/api/v1/remote/settings', headers=proxy, json={
            'remote': {'allow_ssh': False}, 'confirm': True})
        self.assertEqual(r.status_code, 200, r.text)
        # adminのみ解禁（2026-12-17）: git操作・正式反映の入口を通る
        # （試験環境ではgit未初期化400・未知ジョブ404等で、403ではない）。
        self.assertNotEqual(root.get(
            '/api/v1/dev/git/status', headers=proxy).status_code, 403)
        self.assertNotEqual(root.post(
            '/api/v1/dev/jobs/no-such-job/promote', headers=proxy,
            json={'confirm': True}).status_code, 403)
        # ユーザ管理だけは従来どおりローカル管理のみ（admin経由でも不可）。
        self.assertEqual(root.get(
            '/api/auth/users', headers=proxy).status_code, 403)

        ops = self.client(host='203.0.113.9')
        self.assertEqual(ops.post('/api/auth/login', json={
            'username': 'ops', 'password': 'ops-password'}).status_code, 200)
        self.assertEqual(ops.get(
            '/api/v1/remote/settings', headers=proxy).status_code, 403)
        self.assertEqual(ops.get(
            '/api/v1/dev/git/status', headers=proxy).status_code, 403)
        self.assertEqual(ops.post(
            '/api/v1/dev/jobs/no-such-job/promote', headers=proxy,
            json={'confirm': True}).status_code, 403)
        # operator の許可ネットワーク直接アクセスでも第1段階は閉鎖のまま
        # （ネットワークは個別主体の実行許可の代用にしない）。
        self.m.CONFIG.setdefault('development', {}).setdefault('remote', {})[
            'config_allowed_networks'] = ['localhost', '192.168.1.0/24']
        ops_lan = self.client(host='192.168.1.20')
        self.assertEqual(ops_lan.post('/api/auth/login', json={
            'username': 'ops', 'password': 'ops-password'}).status_code, 200)
        self.assertEqual(ops_lan.get(
            '/api/v1/dev/git/status').status_code, 403)
        self.assertEqual(ops_lan.post(
            '/api/v1/dev/jobs/no-such-job/promote',
            json={'confirm': True}).status_code, 403)

        # 未ログイン（APIキー）＋プロキシ経由は従来どおり拒否する。
        key_proxy = self.client()
        key_proxy.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY,
                                  **proxy})
        self.assertEqual(key_proxy.get(
            '/api/v1/remote/settings').status_code, 403)
        self.assertEqual(key_proxy.get(
            '/api/v1/dev/git/status').status_code, 403)

    def test_gateway_relayed_principals_gate(self):
        # 中継経由は送信元が localhost に見える。署名付きユーザ申告の
        # admin だけが設定変更等を通り、operator とキーセッション
        # （中継マーカーのみ）は localhost でも拒否される。
        admin = self.client()
        admin.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        for username, role in (('root', 'admin'), ('ops', 'operator')):
            self.assertEqual(admin.post('/api/auth/users', json={
                'username': username, 'password': username + '-password',
                'role': role, 'confirm': True}).status_code, 201)

        def relayed(username=None):
            stamp = str(int(time.time()))
            headers = {'Authorization': 'Bearer ' + self.m.API_KEY,
                       user_auth.GATEWAY_TS_HEADER: stamp,
                       user_auth.GATEWAY_SIG_HEADER:
                           user_auth.sign_gateway_header(self.m.API_KEY, stamp)}
            if username:
                headers.update({
                    user_auth.USER_HEADER: username,
                    user_auth.USER_TS_HEADER: stamp,
                    user_auth.USER_SIG_HEADER: user_auth.sign_user_header(
                        self.m.API_KEY, username, stamp)})
            c = self.client()
            c.headers.update(headers)
            return c

        self.assertEqual(relayed('root').get(
            '/api/v1/remote/settings').status_code, 200)
        # adminのみ解禁: 中継申告のadminは開発経路の入口を通る。
        self.assertNotEqual(relayed('root').get(
            '/api/v1/dev/git/status').status_code, 403)
        self.assertEqual(relayed('ops').get(
            '/api/v1/dev/git/status').status_code, 403)
        self.assertEqual(relayed('ops').post(
            '/api/v1/dev/jobs/no-such-job/promote',
            json={'confirm': True}).status_code, 403)
        # ユーザログインでないキーセッションの中継も拒否する。
        self.assertEqual(relayed().get(
            '/api/v1/remote/settings').status_code, 403)
        self.assertEqual(relayed().get(
            '/api/v1/dev/git/status').status_code, 403)
        # 偽造マーカーは認証失敗にする。
        forged = self.client()
        forged.headers.update({
            'Authorization': 'Bearer ' + self.m.API_KEY,
            user_auth.GATEWAY_TS_HEADER: str(int(time.time())),
            user_auth.GATEWAY_SIG_HEADER: '0' * 64})
        self.assertEqual(forged.get('/api/chats').status_code, 401)
        # is_admin_session の単体判定（APIキーは admin 相当でも含めない）。
        self.assertTrue(user_auth.is_admin_session(
            {'kind': 'user', 'role': 'admin'}))
        self.assertTrue(user_auth.is_admin_session(
            {'kind': 'gateway_user', 'role': 'admin'}))
        for principal in ({'kind': 'gateway_user', 'role': 'operator'},
                          {'kind': 'user', 'role': 'chat'},
                          {'kind': 'api_key', 'role': 'admin'},
                          {'kind': 'gateway_key', 'role': 'admin'},
                          None, {}):
            self.assertFalse(user_auth.is_admin_session(principal), principal)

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

    def test_remote_screen_and_settings_relayed_by_role(self):
        # /remote 画面と設定APIは中継を通る。admin は設定APIまで届き、
        # operator は他PC操作（status）のみ、chat は remote 自体が403。
        # キーセッションは中継マーカー付きで届く（Studio 側で設定変更は
        # admin ユーザセッションでないため拒否される）。
        self.store.create_user('ops', 'ops-password', 'operator')
        self.assertEqual(self.c.get(
            self.prefix + '/remote', headers=self.origin).status_code, 200)
        self.assertEqual(self.upstream[-1].url.path, '/remote')

        self.assertEqual(self.login('alice', 'alice-password').status_code, 204)
        before = len(self.upstream)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/remote/status',
            headers=self.origin).status_code, 403)
        self.assertEqual(len(self.upstream), before)

        self.assertEqual(self.login('ops', 'ops-password').status_code, 204)
        # 第1段階: operatorの他PC操作は中継前で403、上流へ届かない。
        before = len(self.upstream)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/remote/status',
            headers=self.origin).status_code, 403)
        self.assertEqual(len(self.upstream), before)
        before = len(self.upstream)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/remote/settings',
            headers=self.origin).status_code, 403)
        self.assertEqual(len(self.upstream), before)

        self.assertEqual(self.login('root', 'root-password').status_code, 204)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/remote/settings',
            headers=self.origin).status_code, 200)
        sent = self.upstream[-1]
        self.assertEqual(sent.headers['x-localai-user'], 'root')
        self.assertTrue(user_auth.verify_gateway_header(
            'studio-main', sent.headers['x-localai-gateway-ts'],
            sent.headers['x-localai-gateway-sig']))

        # キーセッション: ユーザ申告は無く、中継マーカーだけが付く。
        r = self.c.post(self.prefix + '/session',
                        headers={**self.origin,
                                 'Authorization': 'Bearer web-ui-key'})
        self.assertEqual(r.status_code, 204)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/remote/settings',
            headers=self.origin).status_code, 200)
        sent = self.upstream[-1]
        self.assertNotIn('x-localai-user', sent.headers)
        self.assertTrue(user_auth.verify_gateway_header(
            'studio-main', sent.headers['x-localai-gateway-ts'],
            sent.headers['x-localai-gateway-sig']))

    def test_admin_user_and_key_session_still_work(self):
        # 家族限定解禁: admin個別ユーザはジョブ一覧可、ログインコード発行は不可。
        # 共有保守資格（Web UIキーセッション）は従来どおり使える。
        self.assertEqual(self.login('root', 'root-password').status_code, 204)
        self.assertEqual(self.c.get(
            self.prefix + '/api/v1/dev/jobs', headers=self.origin).status_code, 200)
        self.assertEqual(self.c.get(
            self.prefix + '/session/code', headers=self.origin).status_code, 401)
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
