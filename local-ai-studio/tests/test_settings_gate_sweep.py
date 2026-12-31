# -*- coding: utf-8 -*-
"""設定を変える入口が、許可範囲の外から1つも使えないこと（W-01）。

状態を変える入口の一覧はアプリ自身から取る。どれが設定かをここに書き、
書かれていない新しい入口は失敗にする。分類しないまま、範囲の外から
変えられる入口が増えるのを防ぐ。
"""
import re
import unittest

from fastapi.testclient import TestClient

from tests.test_web_sources import AppCopyCase

OUTSIDE, INSIDE = '203.0.113.9', '127.0.0.1'
# 設定・管理の操作。許可ネットワークからの直接接続か、admin のログインだけ。
SETTINGS = {
    ('PUT', '/api/settings/rules'),
    ('PUT', '/api/v1/remote/settings'),
    ('PUT', '/api/v1/admin/backup/settings'),
    ('POST', '/api/v1/admin/backup/create'),
    ('POST', '/api/v1/admin/models/update'),
    ('POST', '/api/auth/users'),
    ('PATCH', '/api/auth/users/{username}'),
    ('DELETE', '/api/auth/users/{username}'),
    ('POST', '/api/auth/users/{username}/unowned'),
    ('POST', '/api/auth/invitations'),
    ('DELETE', '/api/auth/invitations/{invitation_id}'),
    ('POST', '/api/v1/remote/agents'),
    ('POST', '/api/v1/remote/agents/{agent_id}/rename'),
    ('POST', '/api/v1/remote/agents/{agent_id}/revoke'),
    ('POST', '/api/v1/remote/isolated-exec/check'),
    ('POST', '/api/v1/dev/jobs/{id}/promote'),
    ('POST', '/api/v1/dev/jobs/{id}/rollback'),
    ('POST', '/api/v1/dev/release-guard/copy'),
    ('POST', '/api/v1/dev/git/diff'),
    ('POST', '/api/v1/dev/git/commit'),
    ('POST', '/api/v1/dev/git/revert'),
}
# 場所によらず、本人のログインが要る操作。接続キーでは使えない。
LOGIN_ONLY = {
    ('PATCH', '/api/v1/admin/capabilities'),
    ('POST', '/api/v1/admin/resource-grants/confirmations'),
    ('POST', '/api/v1/admin/resource-grants/confirmations/'
             '{confirmation_id}/confirm'),
    ('PUT', '/api/v1/admin/resource-grants/{user_id}'),
    ('POST', '/api/v1/admin/resource-grants/transfers/check'),
    ('POST', '/api/v1/admin/resource-grants/transfers'),
    ('POST', '/api/v1/dev/approval-requests/{request_id}/decision'),
    ('POST', '/api/v1/dev/approval-ranges/{range_id}'),
    ('DELETE', '/api/v1/dev/approval-ranges/{range_id}'),
}
# 設定ではない操作。操作ごとの許可・所有者・承認で守る。
OPERATIONS = (
    r'/api/auth/(login|logout|password)', r'/api/chats?(/.*)?',
    # 本人が、自分のつないだ外のAIを切る操作。外出先からも切れるようにする。
    r'/api/auth/connections/\{connection_id\}',
    # 本人だけのデータ。外出先でも、覚えた内容を直せて消せるようにする。
    r'/api/local-rules/.*',
    r'/api/projects(/.*)?', r'/api/render', r'/api/v1/tasks(/.*)?',
    r'/api/v1/agent/.*', r'/api/v1/(delegate|verify|vram/benchmark)',
    r'/api/v1/dev/(read-source|workflows(/.*)?)',
    r'/api/v1/dev/jobs(/\{id\}(/(retry|source|reject))?)?',
    r'/api/v1/dev/delegations/\{session_id\}/(cancel|continue|outcome)',
    # 本人が頼んだ調査コマンドを止める操作。
    r'/api/v1/dev/isolated-runs/\{execution_id\}/cancel',
    # 本人の作業を始める・止める・続ける・時間の上限を変える操作。
    r'/api/v1/dev/works(/\{work_id\}/(cancel|reopen|budget))?',
    r'/api/v1/remote/(ssh|github|agent)/.*',
    r'/ide/.*', r'/mcp', r'/v1/.*')


class SettingsGateSweepTest(AppCopyCase):
    def client(self, host, **headers):
        return TestClient(self.m.app, client=(host, 50000), headers={
            'Authorization': 'Bearer ' + self.m.API_KEY, **headers})

    def changing(self):
        for route in self.m.app.routes:
            for method in (getattr(route, 'methods', None) or set()) \
                    - {'GET', 'HEAD', 'OPTIONS'}:
                yield method, route.path

    @staticmethod
    def call(client, method, path):
        body = {'rules': 'CHANGED'} if path.endswith('/rules') else {}
        return client.request(
            method, re.sub(r'\{[^}]+\}', 'none', path), json=body)

    def test_every_changing_route_is_classified(self):
        found = set(self.changing())
        self.assertEqual((SETTINGS | LOGIN_ONLY) - found, set())
        unknown = [r for r in sorted(found - SETTINGS - LOGIN_ONLY)
                   if not any(re.fullmatch(p, r[1]) for p in OPERATIONS)]
        self.assertEqual(unknown, [], '設定かどうかを、この検査に書くこと')

    def test_settings_cannot_be_changed_from_outside(self):
        clients = {
            '範囲の外': self.client(OUTSIDE),
            # 送信元を偽っても、直接つないだ相手で判定する。
            '送信元の偽装': self.client(
                OUTSIDE, **{'X-Forwarded-For': INSIDE}),
            # 中継を通ると、送信元が localhost に見える。
            '中継の経由': self.client(
                INSIDE, **{'X-Forwarded-For': OUTSIDE}),
        }
        for method, path in sorted(SETTINGS | LOGIN_ONLY):
            for name, client in clients.items():
                with self.subTest(f'{method} {path}', by=name):
                    reply = self.call(client, method, path)
                    self.assertEqual(reply.status_code, 403, reply.text[:200])
        self.assertEqual(self.client(INSIDE).get(
            '/api/settings/rules').json(), {'rules': ''})

    def test_settings_open_from_inside(self):
        """範囲の中からは止めない。止めると設定する手段がなくなる。"""
        inside = self.client(INSIDE)
        for method, path in sorted(SETTINGS):
            with self.subTest(f'{method} {path}'):
                if path in ('/api/v1/admin/backup/create',
                            '/api/v1/admin/models/update'):
                    continue  # 実際に動き出す操作。それぞれの検査で確かめる。
                self.assertNotEqual(
                    self.call(inside, method, path).status_code, 403)
        self.assertEqual(inside.get('/api/settings/rules').json(),
                         {'rules': 'CHANGED'})

    def test_rules_follow_the_login_role(self):
        for role, status in (('chat', 403), ('developer', 403),
                             ('operator', 403), ('admin', 200)):
            with self.subTest(role=role):
                self.m.S.user_store.create_user(
                    'u-' + role, 'password-1-' + role, role)
                client = TestClient(self.m.app, client=(OUTSIDE, 50000))
                client.post('/api/auth/login', json={
                    'username': 'u-' + role, 'password': 'password-1-' + role
                }).raise_for_status()
                self.assertEqual(client.put('/api/settings/rules', json={
                    'rules': role}).status_code, status)


if __name__ == '__main__':
    unittest.main()
