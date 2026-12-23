# -*- coding: utf-8 -*-
"""ログインと利用者変更の監査（M-03、マルチユーザー設計 §83）の回帰テスト。

記録と変更が一緒に確定・取り消しになること、拒否は記録の失敗で成功に
変わらないこと、秘密や登録の無い名前を残さないことを確かめる。
"""
import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import mcp_gateway
from studio import access_audit, ownership, user_auth, user_auth_cli
from studio.access_audit import MAX_REFUSED_PER_HOUR, UNKNOWN_NAME
from studio.audit_api import AuditSearchError, search_audit
from studio.resource_grants import WorkspaceGrants
from studio.storage import initialize_chat_db
from tests import test_user_auth

CONFIG = {'development': {'remote': {'audit_retention_days': 90}}}
BLOCK = ("CREATE TRIGGER audit_block BEFORE INSERT ON auth_audit"
         " BEGIN SELECT RAISE(ABORT,'disk full'); END")


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'studio' / 'chats.sqlite3'
        self.path.parent.mkdir()
        self.now = 1_800_000_000.0
        self.store = user_auth.UserStore(self.db, clock=lambda: self.now)

    def db(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def run_sql(self, sql):
        with closing(self.db()) as c:
            c.execute(sql)
            c.commit()

    def rows(self, store=None):
        """古い順の (event, status, actor, target)。"""
        return [(r['event'], r['status'], r['actor'], r['target'])
                for r in reversed((store or self.store).audit.rows(1000))]


class StoreAuditTest(Case):
    BY = {'actor': 'root', 'via': '直接', 'client': '127.0.0.1'}

    def test_every_change_is_recorded_without_secrets(self):
        s = self.store
        s.create_user('root', 'root-password', 'admin', by=self.BY)
        s.create_user('alice', 'alice-password', 'chat', by=self.BY)
        s.update_user('alice', role='operator', password='alice-password-2',
                      by=self.BY)
        s.update_user('alice', disabled=True, by=self.BY)
        s.update_user('alice', disabled=False, by=self.BY)
        token = s.create_session('alice', 3600)
        s.delete_user('alice', by=self.BY)
        self.assertEqual([r[0] for r in self.rows()], [
            'user_created', 'user_created', 'user_updated', 'user_updated',
            'user_updated', 'login', 'user_deleted'])
        details = [r['detail'] for r in reversed(s.audit.rows(100))]
        self.assertEqual(details[2], 'ロール: chat → operator、パスワード変更')
        self.assertEqual(details[3:5], ['無効化', '有効化'])
        self.assertEqual(self.rows()[-1],
                         ('user_deleted', 'succeeded', 'root', 'alice'))
        stored = json.dumps([dict(r) for r in s.audit.rows(100)])
        for secret in ('root-password', 'alice-password', token, 'scrypt'):
            self.assertNotIn(secret, stored)

    def test_change_is_undone_when_it_cannot_be_recorded(self):
        s = self.store
        s.create_user('root', 'root-password', 'admin')
        s.create_user('alice', 'alice-password', 'chat')
        self.run_sql(BLOCK)
        for action in (lambda: s.create_user('bob', 'bob-password'),
                       lambda: s.update_user('alice', role='admin'),
                       lambda: s.delete_user('alice'),
                       lambda: s.create_session('alice', 3600)):
            with self.assertRaises(sqlite3.Error):
                action()
        self.assertEqual([(u['username'], u['role']) for u in s.list_users()],
                         [('alice', 'chat'), ('root', 'admin')])
        with closing(self.db()) as c:
            self.assertEqual(c.execute(
                'SELECT count(*) FROM auth_sessions').fetchone()[0], 0)
        # 拒否とログアウトの記録は、失敗しても例外にしない。
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertFalse(s.audit.refused('login'))
            self.assertFalse(s.audit.note('logout'))
        self.assertIn('audit write failed', err.getvalue())

    def test_refusals_are_capped_and_the_gap_is_recorded(self):
        for _ in range(MAX_REFUSED_PER_HOUR + 50):
            self.store.audit.refused('login', UNKNOWN_NAME)
        events = [r[0] for r in self.rows()]
        self.assertEqual(events.count('login'), MAX_REFUSED_PER_HOUR)
        self.assertEqual(events.count('refusals_omitted'), 1)
        # 上限に達していても、成功した操作は必ず残る。
        self.store.create_user('root', 'root-password', 'admin')
        self.assertEqual(self.rows()[-1][0], 'user_created')
        # 1時間たてば、また残る。
        self.now += 3601
        self.store.audit.refused('login', UNKNOWN_NAME)
        self.assertEqual([r[0] for r in self.rows()].count('login'),
                         MAX_REFUSED_PER_HOUR + 1)

    def test_locked_attempts_are_recorded_once(self):
        by = {'client': '203.0.113.9'}
        for _ in range(3):
            self.store.audit.refused('login', None, '停止中', by, 600)
        self.assertEqual(len(self.rows()), 1)
        self.store.audit.refused('login', None, '停止中',
                                 {'client': '203.0.113.10'}, 600)
        self.now += 601
        self.store.audit.refused('login', None, '停止中', by, 600)
        self.assertEqual(len(self.rows()), 3)

    def test_expired_rows_are_removed_only_with_a_known_period(self):
        grants = WorkspaceGrants(self.db, self.path.parent, {})
        with closing(self.db()) as c:
            for at in (self.now - 91 * 86400, self.now - 89 * 86400):
                c.execute('INSERT INTO dev_grant_audit(at,operation,'
                          "result_code) VALUES (?,'replace','OK')", (at,))
            c.commit()
        self.assertTrue(grants)
        audit = self.store.audit

        def grant_rows():
            with closing(self.db()) as c:
                return c.execute('SELECT count(*) FROM dev_grant_audit'
                                 ).fetchone()[0]
        audit.record('login', target='old')
        self.now += 91 * 86400
        audit.record('login', target='relay')  # 中継は消さない
        self.assertEqual((len(self.rows()), grant_rows()), (2, 2))

        def broken():
            raise ValueError('config.local.json')
        audit.retention_days = broken  # 日数が読めなければ消さない
        audit.record('login', target='broken')
        self.assertEqual((len(self.rows()), grant_rows()), (3, 2))
        audit.retention_days = lambda: 90
        audit.record('login', target='new')
        self.assertEqual([r[3] for r in self.rows()],
                         ['relay', 'broken', 'new'])
        self.assertEqual(grant_rows(), 0)

    def test_retention_follows_the_saved_setting(self):
        base = Path(self.tmp.name) / 'app'
        base.mkdir()
        (base / 'config.json').write_text('{}', encoding='utf-8')
        days = access_audit.configured_retention(base)
        self.assertEqual(days(), 90)
        (base / 'config.local.json').write_text(json.dumps(
            {'development': {'remote': {'audit_retention_days': 365}}}),
            encoding='utf-8')
        self.assertEqual(days(), 365)

    def test_local_cli_changes_are_recorded(self):
        initialize_chat_db(self.db)
        with closing(self.db()) as c:
            c.execute('INSERT INTO chats(id,title)'
                      " VALUES ('c1','秘密の題名')")
            c.commit()
        with mock.patch.object(user_auth_cli.getpass, 'getpass',
                               return_value='root-password'), \
                contextlib.redirect_stdout(io.StringIO()):
            for args in (['add', 'root', '--role', 'admin'],
                         ['reset-password', 'root'],
                         ['assign-unowned', 'root', '--chats']):
                user_auth_cli._cli(['--db', str(self.path), *args])
        self.assertEqual(self.rows(), [
            (event, 'succeeded', '設置PCの操作者', 'root')
            for event in ('user_created', 'user_updated', 'owner_assigned')])
        last = self.store.audit.rows(1)[0]
        self.assertEqual((last['via'], last['detail']),
                         ('ローカルCLI', 'チャット1件、プロジェクト0件'))
        # 引き継ぎも、記録できなければ取り消す。
        self.run_sql('UPDATE chats SET owner_id=NULL')
        self.run_sql(BLOCK)
        with self.assertRaises(sqlite3.Error):
            ownership.assign_unowned(self.db, 'root', chats=True)
        with closing(self.db()) as c:
            self.assertIsNone(c.execute(
                'SELECT owner_id FROM chats').fetchone()[0])


class SearchTest(Case):
    def setUp(self):
        super().setUp()
        self.base = self.path.parent
        runtime = Path(self.tmp.name) / 'runtime'
        runtime.mkdir()
        self.store.create_user('root', 'root-password', 'admin')

        def stamp(offset):
            return datetime.fromtimestamp(self.now + offset).astimezone(
                ).strftime('%Y-%m-%dT%H:%M:%S%z')
        day = datetime.fromtimestamp(self.now).date().isoformat()
        (runtime / f'remote-audit-{day}.jsonl').write_text(json.dumps(
            {'ts': stamp(-10), 'event': 'finished', 'operation': 'probe',
             'status': 'succeeded', 'target': 'pc'}) + '\n', encoding='utf-8')
        (runtime / f'remote-settings-audit-{day}.jsonl').write_text(
            json.dumps({'ts': stamp(10), 'action': 'settings_saved',
                        'client': 'admin:root',
                        'summary': {'note': 'token=should-not-leak'}})
            + '\n{broken\n', encoding='utf-8')
        WorkspaceGrants(self.db, self.base, {}).record_denial_audit(
            self.store.get_user('root')['user_id'], 'gone-user-id',
            'replace', 'RESOURCE_BUSY')

    def search(self, **params):
        return search_audit(self.base, CONFIG, params, self.store)

    def test_all_sources_are_merged_newest_first(self):
        result = self.search()
        # 割当の記録だけは実際の時刻で書くので、並びの確認から外す。
        self.assertEqual([e['source'] for e in result['entries']
                          if e['source'] != 'grants'],
                         ['settings', 'access', 'remote'])
        self.assertEqual((result['total'], result['skipped_corrupt']), (4, 1))
        self.assertNotIn('should-not-leak', json.dumps(result))
        self.assertEqual(self.search(q='should-not-leak')['total'], 0)

    def test_filters_and_japanese_words(self):
        self.assertEqual(self.search(source='access')['total'], 1)
        entry = self.search(q='利用者の追加 root')['entries'][0]
        self.assertEqual((entry['operation'], entry['event'],
                          entry['status'], entry['target']),
                         ('user_created', 'finished', 'succeeded', 'root'))
        entry = self.search(source='grants')['entries'][0]
        self.assertEqual((entry['actor'], entry['target'], entry['event'],
                          entry['detail']),
                         ('root', '削除済み（gone-use）', 'refused',
                          'RESOURCE_BUSY'))
        with self.assertRaises(AuditSearchError):
            self.search(source='chat')

    def test_unreadable_database_is_an_error_not_an_empty_list(self):
        self.run_sql('DROP TABLE auth_audit')
        for source in ('', 'access'):
            with self.assertRaises(AuditSearchError) as ctx:
                self.search(source=source)
            self.assertEqual((ctx.exception.code, ctx.exception.status),
                             ('AUDIT_READ_FAILED', 503))
        self.assertEqual(self.search(source='remote')['total'], 1)


class StudioRoutesTest(unittest.TestCase):
    """app.py の写しで、画面が使う経路の記録を確かめる。"""

    setUp = test_user_auth.StudioAppAuthTest.setUp
    client = test_user_auth.StudioAppAuthTest.client

    def rows(self):
        return Case.rows(self, self.m.S.user_store)

    def sql(self, text):
        with closing(self.m.S.db()) as c:
            c.execute(text)
            c.commit()

    def test_login_logout_password_and_management(self):
        key = self.client()
        key.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        self.assertEqual(key.post('/api/auth/users', json={
            'username': 'root', 'password': 'root-password', 'role': 'admin',
            'confirm': True}).status_code, 201)
        root = self.client()

        def login(name, password):
            return root.post('/api/auth/login', json={
                'username': name, 'password': password}).status_code
        self.assertEqual(login('root', 'wrong-password'), 401)
        # 名前の欄に打ち間違えたパスワードは残さない。
        self.assertEqual(login('my-secret-password', 'x'), 401)
        self.assertEqual(login('root', 'root-password'), 200)
        self.assertEqual(root.post('/api/auth/password', json={
            'current_password': 'wrong', 'new_password': 'new-password-1'}
            ).status_code, 401)
        self.assertEqual(root.post('/api/auth/password', json={
            'current_password': 'root-password',
            'new_password': 'new-password-1'}).status_code, 200)
        # 最後の管理者を消す操作は拒否され、理由も残る。
        self.assertEqual(root.delete('/api/auth/users/root').status_code, 400)
        self.assertEqual(root.post('/api/auth/logout').status_code, 200)
        self.assertEqual(self.rows(), [
            ('user_created', 'succeeded', '共有キー', 'root'),
            ('login', 'refused', 'root', 'root'),
            ('login', 'refused', UNKNOWN_NAME, UNKNOWN_NAME),
            ('login', 'succeeded', 'root', 'root'),
            ('user_updated', 'refused', 'root', 'root'),
            ('user_updated', 'succeeded', 'root', 'root'),
            ('user_deleted', 'refused', 'root', 'root'),
            ('logout', 'succeeded', 'root', 'root')])
        stored = json.dumps([dict(r) for r in
                             self.m.S.user_store.audit.rows(100)],
                            ensure_ascii=False)
        self.assertNotIn('password', stored)
        self.assertIn('最後の有効な admin', stored)
        # 画面の検索からも読める。
        found = key.get('/api/v1/admin/audit/search',
                        params={'source': 'access', 'event': 'refused'}).json()
        self.assertEqual(found['total'], 4)
        self.assertEqual(found['entries'][0]['label'], '利用者の削除')

    def test_unrecordable_changes_answer_503_and_change_nothing(self):
        key = self.client()
        key.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        new = {'username': 'root', 'password': 'root-password',
               'role': 'admin', 'confirm': True}
        key.post('/api/auth/users', json=new)
        self.sql(BLOCK)
        with contextlib.redirect_stderr(io.StringIO()):
            r = key.post('/api/auth/users', json={**new, 'username': 'bob'})
            self.assertEqual(r.status_code, 503)
            self.assertIn('取り消しました', r.json()['detail'])
            r = key.post('/api/auth/login', json={
                'username': 'root', 'password': 'root-password'})
            self.assertEqual(r.status_code, 503)
            self.assertNotIn('set-cookie', r.headers)
            # 拒否は、記録できなくても拒否のまま。
            self.assertEqual(key.post('/api/auth/login', json={
                'username': 'root', 'password': 'nope'}).status_code, 401)
        self.assertEqual([u['username'] for u in
                          self.m.S.user_store.list_users()], ['root'])

    def test_refused_routes_are_recorded(self):
        outside = self.client(host='203.0.113.9')
        outside.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        self.assertEqual(outside.post('/api/auth/users', json={
            'username': 'mallory', 'password': 'mallory-password',
            'role': 'admin', 'confirm': True}).status_code, 403)
        row = self.m.S.user_store.audit.rows(1)[0]
        self.assertEqual((row['event'], row['status'], row['target'],
                          row['client'], row['detail']),
                         ('user_created', 'refused', UNKNOWN_NAME,
                          '203.0.113.9', '許可されていない経路'))


class RelayAuditTest(Case):
    def setUp(self):
        super().setUp()
        self.store.create_user('alice', 'alice-password', 'chat')
        app = mcp_gateway.create_gateway(
            b'mcp-remote', 'studio-mcp', 'testclient', b'web-ui-key',
            'studio-main', oauth_key=b'oauth-signing-key-for-tests',
            user_store=self.store)
        self.c = TestClient(app, base_url='https://testserver')
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        self.p = mcp_gateway.PREFIX
        self.c.headers.update({'Origin': 'https://studio.example',
                               'X-Forwarded-For': '198.51.100.7'})

    def session(self, bearer=None, **body):
        return self.c.post(
            self.p + '/session', json=body or None,
            headers={'Authorization': 'Bearer ' + bearer} if bearer else {})

    def test_each_way_in_is_recorded(self):
        self.assertEqual(self.session('wrong-key').status_code, 401)
        self.assertEqual(self.session('00000000').status_code, 401)
        self.assertEqual(self.session(
            username='alice', password='nope').status_code, 401)
        self.assertEqual(self.session(
            username='alice', password='alice-password').status_code, 204)
        self.assertEqual(self.c.delete(self.p + '/session').status_code, 204)
        self.assertEqual(self.session('web-ui-key').status_code, 204)
        code = self.c.get(self.p + '/session/code').json()['code']
        self.assertEqual(self.session(code).status_code, 204)
        self.assertEqual(self.rows()[1:], [
            ('login', 'refused', None, None),
            ('login', 'refused', None, None),
            ('login', 'refused', 'alice', 'alice'),
            ('login', 'succeeded', 'alice', 'alice'),
            ('logout', 'succeeded', 'alice', 'alice'),
            ('login', 'succeeded', '共有キー', '共有キー'),
            ('login_code_issued', 'succeeded', '共有キー', '共有キー'),
            ('login', 'succeeded', '共有キー', '共有キー')])
        rows = self.store.audit.rows(100)
        self.assertEqual({(r['via'], r['client']) for r in rows[:-1]},
                         {('公開URL', '198.51.100.7')})
        stored = json.dumps(rows, ensure_ascii=False)
        for secret in (code, 'web-ui-key', 'wrong-key', 'alice-password'):
            self.assertNotIn(secret, stored)

    def test_login_without_a_record_does_not_open(self):
        self.assertEqual(self.session('web-ui-key').status_code, 204)
        self.run_sql(BLOCK)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                self.c.get(self.p + '/session/code').status_code, 503)
            # ログアウトは、記録できなくても通す。
            r = self.c.delete(self.p + '/session')
            self.assertEqual(r.status_code, 204)
            for body in ({'bearer': 'web-ui-key'},
                         {'username': 'alice', 'password': 'alice-password'}):
                r = self.session(**body)
                self.assertEqual(r.status_code, 503)
                self.assertNotIn('set-cookie', r.headers)

    def approve(self, key):
        redirect = 'https://chatgpt.com/connector_platform_oauth_redirect'
        client = self.c.post(self.p + '/oauth/register', json={
            'client_name': 'ChatGPT', 'redirect_uris': [redirect]}).json()
        return self.c.post(self.p + '/oauth/authorize', data={
            'response_type': 'code', 'client_id': client['client_id'],
            'redirect_uri': redirect, 'code_challenge': 'a' * 43,
            'code_challenge_method': 'S256', 'key': key,
            'action': 'approve'}, follow_redirects=False)

    def test_connector_approval_is_recorded(self):
        self.assertEqual(self.approve('wrong').status_code, 401)
        self.assertEqual(self.approve('mcp-remote').status_code, 303)
        self.assertEqual(self.rows()[1:], [
            ('connector_approved', 'refused', None, None),
            ('connector_approved', 'succeeded', '共有キー', 'ChatGPT')])
        self.run_sql(BLOCK)
        with contextlib.redirect_stderr(io.StringIO()):
            r = self.approve('mcp-remote')
        self.assertEqual(r.status_code, 503)
        self.assertNotIn('location', r.headers)


if __name__ == '__main__':
    unittest.main()
