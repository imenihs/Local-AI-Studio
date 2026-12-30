# -*- coding: utf-8 -*-
"""承認窓口（§72）を実際のアプリの入口から通して確かめる。

一時フォルダに Studio のコピーと、送り先付きの git リポジトリを作り、
MCP の依頼 → 画面のボタンと同じAPI → 実際の git push まで動かす。
"""
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import mcp_gateway

URL = '/api/v1/dev/approval-requests'
KEY = 'service:api_key'


class ApprovalEntryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.top = Path(self.tmp.name) / 'repo'
        self.remote = Path(self.tmp.name) / 'remote.git'
        base = self.top / 'studio'
        base.mkdir(parents=True)
        source = Path(__file__).parents[1]
        for name in ('app.py', 'config.json'):
            shutil.copy(source / name, base / name)
        shutil.copytree(source / 'static', base / 'static')
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'tester')
        self.git('config', 'user.email', 'tester@example.invalid')
        self.git('init', '-q', '--bare', str(self.remote))
        self.git('remote', 'add', 'origin', str(self.remote))
        self.commit('one')
        self.git('push', '-q', '-u', 'origin', 'main')
        self.commit('two')
        spec = importlib.util.spec_from_file_location(
            'approvals_api_' + str(time.time_ns()), base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(self.m)
        self.dev = self.m.CONFIG['development']
        self.dev.update(
            enabled=True, git_tools=True, allow_git_push=True,
            allow_source_read=True,
            workspaces={'self': str(base), 'project': str(self.top)})
        self.key = self.client()
        self.key.headers['Authorization'] = 'Bearer ' + self.m.API_KEY

    def git(self, *args):
        return subprocess.run(
            ['git', '-C', str(self.top), *args], check=True,
            capture_output=True, encoding='utf-8').stdout.strip()

    def commit(self, text):
        (self.top / 'a.txt').write_text(text, encoding='utf-8')
        self.git('add', 'a.txt')
        self.git('commit', '-q', '-m', text)

    def remote_head(self):
        return subprocess.run(
            ['git', '-C', str(self.remote), 'rev-parse', 'main'], check=True,
            capture_output=True, encoding='utf-8').stdout.strip()

    def client(self):
        c = TestClient(self.m.app, client=('127.0.0.1', 50000))
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def login(self, name, role):
        r = self.key.post('/api/auth/users', json={
            'username': name, 'password': name + '-password',
            'role': role, 'confirm': True})
        self.assertEqual(r.status_code, 201, r.text)
        c = self.client()
        r = c.post('/api/auth/login', json={
            'username': name, 'password': name + '-password'})
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def grant(self, operation, effect='confirm'):
        self.dev['capability_principal_operations'] = {
            KEY: {operation: effect}}

    def call(self, name, args=None):
        r = self.key.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': name, 'arguments': args or {}}})
        result = r.json()['result']
        return result['isError'], json.loads(result['content'][0]['text'])

    def finished(self, client, request_id):
        for _ in range(200):
            record = client.get(URL + '/' + request_id).json()
            if record['status'] not in ('pending', 'approved', 'running'):
                return record
            time.sleep(0.05)
        self.fail('承認後の実行が終わらない')

    def decide(self, client, record, decision='approve', **kwargs):
        return client.post(URL + '/' + record['id'] + '/decision', json={
            'decision': decision, 'digest': record['digest']}, **kwargs)

    def test_mcp_push_runs_once_only_after_admin_session_approves(self):
        self.grant('git.push')
        before = self.remote_head()
        # confirm の有無にかかわらず実行されず、要求は1つにまとまる。
        ids = set()
        for args in ({}, {'confirm': True}):
            error, body = self.call('git_push', args)
            self.assertFalse(error, body)
            self.assertEqual(body['status'], 'confirmation_required')
            ids.add(body['approval_request_id'])
        self.assertEqual(len(ids), 1)
        rid = ids.pop()
        self.assertEqual(self.remote_head(), before)

        # 共有キーは内容を読めるが、決定はできない。
        record = self.key.get(URL + '/' + rid).json()
        self.assertFalse(record['can_decide'])
        self.assertIn('two', record['content'])
        self.assertEqual(self.decide(self.key, record).status_code, 403)
        # operator には、所有者のいない要求の存在も見せない。
        operator = self.login('ops', 'operator')
        self.assertEqual(operator.get(URL).json(), {'requests': []})
        self.assertEqual(operator.get(URL + '/' + rid).status_code, 404)
        self.assertEqual(self.decide(operator, record).status_code, 404)
        self.assertEqual(self.remote_head(), before)

        # ログインした管理者のボタンで、元の依頼に confirm が無くても進む。
        admin = self.login('root', 'admin')
        shown = admin.get(URL).json()['requests'][0]
        self.assertTrue(shown['can_decide'])
        self.assertEqual(self.decide(admin, shown).status_code, 200)
        done = self.finished(admin, rid)
        self.assertEqual(done['status'], 'executed', done)
        self.assertEqual(self.remote_head(), self.git('rev-parse', 'HEAD'))
        # 2回目の承認は受け付けない。結果はMCPから照会できる。
        self.assertEqual(self.decide(admin, shown).status_code, 409)
        error, body = self.call('get_approval_request',
                                {'approval_request_id': rid})
        self.assertFalse(error, body)
        self.assertEqual(body['status'], 'executed')

    def test_mcp_denied_and_moved_target_do_not_push(self):
        self.grant('git.push')
        before = self.remote_head()
        admin = self.login('root', 'admin')
        self.call('git_push')
        record = admin.get(URL).json()['requests'][0]
        self.assertEqual(
            self.decide(admin, record, 'deny').json()['status'], 'denied')
        # 提示した後にコミットが増えたら、見せていない内容なので送らない。
        self.call('git_push')
        record = admin.get(URL, params={'open_only': True}
                           ).json()['requests'][0]
        self.commit('three')
        self.assertEqual(self.decide(admin, record).status_code, 200)
        self.assertEqual(self.finished(admin, record['id'])['status'],
                         'invalidated')
        self.assertEqual(self.remote_head(), before)

    def test_operation_disabled_by_settings_makes_no_request(self):
        # 設定で止めてある操作は、承認を求めずに断る（MCP・画面・チャット）。
        self.grant('git.commit')
        admin = self.login('root', 'admin')
        args = {'workspace': 'project', 'paths': ['a.txt'], 'message': 'x'}
        error, body = self.call('git_commit', args)
        self.assertTrue(error, body)
        self.assertGreaterEqual(admin.post(
            '/api/v1/dev/git/commit', json=args).status_code, 400)
        self.assertEqual(admin.get(URL).json(), {'requests': []})

    def test_failed_run_is_reported_and_stays_readable(self):
        self.grant('git.push')
        self.call('git_push')
        admin = self.login('root', 'admin')
        record = admin.get(URL).json()['requests'][0]
        shutil.rmtree(self.remote, ignore_errors=True)
        self.decide(admin, record)
        done = self.finished(admin, record['id'])
        self.assertEqual(done['status'], 'failed', done)
        self.assertTrue(done['reason'])
        self.assertIsNone(done['result'])

    def test_explicit_deny_wins_over_confirm_grant(self):
        # 承認しても解除できない拒否は、承認要求にせず理由を返す。
        self.grant('git.push')
        self.dev['capability_resource_operations'] = {
            'workspace:project': {'git.push': False}}
        error, body = self.call('git_push')
        self.assertTrue(error)
        self.assertIn('workspace:project', body['error'])
        self.assertEqual(self.key.get(URL).json(), {'requests': []})

    def test_deny_added_after_the_request_stops_the_approved_call(self):
        self.grant('git.push')
        before = self.remote_head()
        admin = self.login('root', 'admin')
        self.call('git_push')
        record = admin.get(URL).json()['requests'][0]
        self.dev['capability_resource_operations'] = {
            'workspace:project': {'git.push': False}}
        self.decide(admin, record)
        self.assertEqual(self.finished(admin, record['id'])['status'],
                         'invalidated')
        self.assertEqual(self.remote_head(), before)

    def test_rest_entry_stops_and_shows_the_route(self):
        self.grant('git.status')
        r = self.key.get('/api/v1/dev/git/status')
        self.assertEqual(r.status_code, 403, r.text)
        self.assertIn('承認要求', r.json()['detail'])

    def test_decision_needs_login_and_remote_user_session_works(self):
        self.grant('git.status')
        self.call('git_status')
        record = self.key.get(URL).json()['requests'][0]
        anonymous = self.client()
        self.assertEqual(anonymous.get(URL).status_code, 401)
        self.assertEqual(self.decide(anonymous, record).status_code, 401)
        chat = self.login('kid', 'chat')
        self.assertEqual(self.decide(chat, record).status_code, 403)
        admin = self.login('root', 'admin')
        self.assertEqual(
            self.decide(admin, record).json()['status'], 'approved')
        self.assertEqual(
            self.finished(admin, record['id'])['status'], 'executed')

    def test_card_assets_are_public_on_both_entries(self):
        anonymous = self.client()
        for name in ('/static/approvals.js', '/static/approvals.css'):
            self.assertEqual(anonymous.get(name).status_code, 200, name)
            self.assertIn(name, mcp_gateway.PUBLIC_PAGES)


if __name__ == '__main__':
    unittest.main()
