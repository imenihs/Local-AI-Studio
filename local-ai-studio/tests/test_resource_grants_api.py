# -*- coding: utf-8 -*-
"""初回帰属確認・管理API・本人一覧の試験。実行入口は開かない。"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from studio import user_auth
from studio.resource_grants import ResourceGrantError, WorkspaceGrants
from studio.resource_grants_api import install_resource_grants


class ConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base = root / 'studio' / 'app'
        self.base.mkdir(parents=True)
        self.a = root / 'alice'
        self.a.mkdir()
        self.database = root / 'db.sqlite3'
        self.config = {'development': {'workspaces': {
            'self': str(self.base), 'a': str(self.a)}}}
        self.grants = WorkspaceGrants(self.db, self.base, self.config)

    def db(self):
        return sqlite3.connect(self.database)

    def test_put_requires_confirmation_then_succeeds(self):
        with self.assertRaises(ResourceGrantError):
            self.grants.replace_with_revision(
                'alice-id', ['a'], 0, actor_id='admin-id',
                require_claim=True)
        issued = self.grants.issue_confirmation('admin-id', 'alice-id', 'a')
        # 確認発行だけでは割当されない。
        self.assertEqual(self.grants.list_for('alice-id'), [])
        with self.assertRaises(ResourceGrantError):
            self.grants.confirm_confirmation('other-admin',
                                             issued['confirmation_id'])
        confirmed = self.grants.confirm_confirmation(
            'admin-id', issued['confirmation_id'])
        self.assertEqual(confirmed['revision'], 1)
        self.assertEqual(self.grants.list_for('alice-id'), [])
        result = self.grants.replace_with_revision(
            'alice-id', ['a'], 1, actor_id='admin-id', require_claim=True)
        self.assertEqual(result['workspaces'], ['a'])
        # 確認IDは再利用できない。
        with self.assertRaises(ResourceGrantError):
            self.grants.confirm_confirmation('admin-id',
                                             issued['confirmation_id'])

    def test_stage1_and_category(self):
        p = {'kind': 'user', 'user_id': 'u1', 'role': 'operator'}
        self.assertIsNone(user_auth.stage1_denial(
            p, 'GET', '/api/v1/dev/resources'))
        self.assertEqual(user_auth.stage1_denial(
            p, 'POST', '/api/v1/dev/resources'), 'EXECUTION_NOT_AVAILABLE')
        self.assertEqual(user_auth.required_category(
            '/api/v1/admin/resource-grants'), 'settings')


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base = root / 'studio' / 'app'
        self.base.mkdir(parents=True)
        self.a = root / 'alice'
        self.a.mkdir()
        self.database = root / 'db.sqlite3'
        config = {'development': {'workspaces': {
            'self': str(self.base), 'a': str(self.a)}}}
        with sqlite3.connect(self.database) as c:
            c.execute('CREATE TABLE auth_users(username TEXT, user_id TEXT,'
                      ' role TEXT, disabled INTEGER)')
            c.executemany('INSERT INTO auth_users VALUES (?,?,?,0)', [
                ('admin', 'admin-id', 'admin'),
                ('alice', 'alice-id', 'operator')])
        app = FastAPI()

        @app.middleware('http')
        async def inject(request: Request, call_next):
            kind = request.headers.get('x-test-kind', 'user')
            role = request.headers.get('x-test-role', 'admin')
            uid = request.headers.get('x-test-uid', 'admin-id')
            request.state.principal = {'kind': kind, 'role': role,
                                       'user_id': uid, 'username': 'x'}
            return await call_next(request)

        install_resource_grants(app, self.db, self.base, config)
        self.client = TestClient(app, client=('127.0.0.1', 12345))

    def db(self):
        return sqlite3.connect(self.database)

    def test_direct_admin_flow_and_personal_list(self):
        r = self.client.get('/api/v1/admin/resource-grants')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['execution_available'])
        # 共有資格・中継キーは管理面を開けない。中継申告adminは可
        # （2026-12-17 adminのみ解禁）。
        r = self.client.get('/api/v1/admin/resource-grants',
                            headers={'x-test-kind': 'gateway_user'})
        self.assertEqual(r.status_code, 200, r.text)
        for kind in ('api_key', 'gateway_key'):
            r = self.client.get('/api/v1/admin/resource-grants',
                                headers={'x-test-kind': kind})
            self.assertEqual(r.status_code, 403, kind)
        # 確認なしPUTは409。
        r = self.client.put('/api/v1/admin/resource-grants/alice-id', json={
            'local_workspace_ids': ['a'], 'expected_revision': 0,
            'confirm': True})
        self.assertEqual(r.status_code, 409, r.text)
        r = self.client.post('/api/v1/admin/resource-grants/confirmations',
                             json={'user_id': 'alice-id', 'workspace': 'a'})
        self.assertEqual(r.status_code, 200, r.text)
        cid = r.json()['confirmation_id']
        r = self.client.post(
            f'/api/v1/admin/resource-grants/confirmations/{cid}/confirm',
            json={'confirm': True})
        self.assertEqual(r.status_code, 200, r.text)
        revision = r.json()['revision']
        r = self.client.put('/api/v1/admin/resource-grants/alice-id', json={
            'local_workspace_ids': ['a'], 'expected_revision': revision,
            'confirm': True})
        self.assertEqual(r.status_code, 200, r.text)
        # 本人一覧は割当済みだけ実行可能、実行前確認必須。
        r = self.client.get('/api/v1/dev/resources', headers={
            'x-test-role': 'operator', 'x-test-uid': 'alice-id'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['resources'][0]['id'], 'a')
        self.assertTrue(r.json()['execution_available'])
        self.assertTrue(r.json()['requires_confirmation'])
        # 他人の一覧は見えない。
        r = self.client.get('/api/v1/dev/resources', headers={
            'x-test-role': 'operator', 'x-test-uid': 'bob-id'})
        self.assertEqual(r.json()['resources'], [])


if __name__ == '__main__':
    unittest.main()
