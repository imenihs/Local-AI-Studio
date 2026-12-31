# -*- coding: utf-8 -*-
"""第1段階（共通認可・所有者境界・個別開発経路の fail closed）の試験。

docs/設計/確定設計/マルチユーザー設計.md 第6.1節の実装分割1に対応する。入口種別
（REST直接・中継申告・MCP・共有資格発行）ごとに、個別ユーザ主体が
未隔離の開発実行と共有資格発行へ到達できないこと、共有保守資格の
既存経路が維持されること、主体不明時は拒否に倒れることを固定する。
HTTP経由の実assertは test_user_auth.py 側（app/gateway）でも行う。
"""
import unittest
from pathlib import Path

from studio import ownership, user_auth
from tests.static_text import read_static

EXEC = 'EXECUTION_NOT_AVAILABLE'
ISSUE = 'SHARED_CREDENTIAL_ISSUANCE_CLOSED'

# 家族限定で開く実行経路（割当・所有者・確認は integration 側で判定）。
FAMILY_OPEN_PATHS = (
    ('GET', '/api/v1/dev/health'),
    ('GET', '/api/v1/dev/resources'),
    ('GET', '/api/v1/dev/workspaces/self/files'),
    ('POST', '/api/v1/dev/read-source'),
    ('POST', '/api/v1/dev/jobs'),
    ('GET', '/api/v1/dev/jobs'),
    ('GET', '/api/v1/dev/jobs/some-id'),
    ('GET', '/api/v1/dev/jobs/some-id/events'),
    ('POST', '/api/v1/dev/jobs/some-id/retry'),
    ('POST', '/api/v1/dev/jobs/some-id/reject'),
    ('POST', '/api/v1/dev/jobs/some-id/source'),
    ('GET', '/api/v1/dev/jobs/some-id/diff'),
    ('DELETE', '/api/v1/dev/jobs/some-id'),
    ('POST', '/api/v1/delegate'),
    ('POST', '/api/v1/verify'),
)
# 個別ユーザへ閉じたままの開発経路。
DEV_PATHS = (
    ('POST', '/api/v1/dev/jobs/some-id/promote'),
    ('POST', '/api/v1/dev/workflows'),
    ('GET', '/api/v1/dev/workflows'),
    ('POST', '/api/v1/dev/workflows/some-id/resume'),
    ('DELETE', '/api/v1/dev/workflows/some-id'),
    ('GET', '/api/v1/dev/git/status'),
    ('POST', '/api/v1/dev/git/diff'),
    ('POST', '/api/v1/dev/git/commit'),
    ('POST', '/api/v1/dev/git/revert'),
    ('GET', '/api/v1/dev/ide-diagnostics'),
    ('GET', '/api/v1/vram'),
    ('GET', '/api/v1/vram/policy'),
    ('GET', '/api/v1/vram/history'),
    ('POST', '/api/v1/vram/benchmark'),
    ('GET', '/api/v1/dev/workflows/some-id'),
    ('GET', '/ide/some-chat/v1/models'),
    ('POST', '/ide/some-chat/v1/chat/completions'),
    ('GET', '/api/chats/some-chat/ide'),
    ('PUT', '/api/chats/some-chat/ide'),
)
# 他PC操作経路（remote の操作系）。
REMOTE_PATHS = (
    ('GET', '/api/v1/remote/status'),
    ('POST', '/api/v1/remote/ssh/plan'),
    ('POST', '/api/v1/remote/ssh/operation'),
    ('GET', '/api/v1/remote/agent/jobs'),
    ('POST', '/api/v1/remote/agent/jobs'),
    ('DELETE', '/api/v1/remote/agent/jobs/some-id'),
    ('POST', '/api/v1/remote/github/verify'),
    ('POST', '/api/v1/remote/github/exit-status'),
    ('POST', '/api/v1/remote/github/branch/create'),
    ('POST', '/api/v1/remote/github/pull-request/create'),
    ('POST', '/api/v1/remote/github/pull-request/merge'),
    ('POST', '/api/v1/remote/github/branch/delete'),
)
# 共有資格の発行・配布経路。
ISSUANCE_PATHS = (
    ('GET', '/api/continue-config'),
    ('POST', '/api/v1/remote/agents'),
)
# MCP と未知経路（既定拒否）。
UNKNOWN_PATHS = (
    ('POST', '/mcp'),
    ('GET', '/mcp'),
    ('GET', '/api/v1/unknown-thing'),
    ('POST', '/api/new-feature'),
    ('GET', '/api/v1/dev/../remote/status'),
)
# 個別ユーザに残す経路（チャット系・管理面の設定系）。
# ロール判定と各ハンドラのゲートは別途効く前提で、第1段階では止めない。
ALLOWED_PATHS = (
    ('GET', '/api/chats'),
    ('POST', '/api/chat'),
    ('GET', '/api/projects'),
    ('GET', '/api/auth/me'),
    ('POST', '/api/auth/password'),
    ('GET', '/api/auth/users'),
    ('GET', '/api/v1/remote/settings'),
    ('PUT', '/api/v1/remote/settings'),
    ('POST', '/api/v1/remote/agents/some-id/revoke'),
    ('POST', '/api/v1/remote/agents/some-id/rename'),
    ('GET', '/api/settings/rules'),
)


class Stage1DenialTest(unittest.TestCase):
    def principals(self):
        for kind in ('user', 'gateway_user'):
            for role in ('chat', 'operator', 'admin'):
                yield {'kind': kind, 'username': 'someone',
                       'user_id': 'uid-1', 'role': role}

    def test_family_execution_paths_open_at_route_layer(self):
        for principal in self.principals():
            for method, path in FAMILY_OPEN_PATHS:
                self.assertIsNone(
                    user_auth.stage1_denial(principal, method, path),
                    (principal, method, path))

    def test_individual_dev_and_remote_paths_closed(self):
        # admin以外の個別ユーザーは閉じたまま（家族範囲不変）。
        for principal in self.principals():
            if principal['role'] == 'admin':
                continue
            for method, path in DEV_PATHS + REMOTE_PATHS:
                self.assertEqual(
                    user_auth.stage1_denial(principal, method, path), EXEC,
                    (principal, method, path))

    def test_admin_dev_and_remote_open(self):
        # 所有者adminのみ dev/remote（git・正式反映含む）を解禁する。
        for kind in ('user', 'gateway_user'):
            principal = {'kind': kind, 'username': 'owner',
                         'user_id': 'uid-admin', 'role': 'admin'}
            for method, path in DEV_PATHS + REMOTE_PATHS + FAMILY_OPEN_PATHS:
                self.assertIsNone(
                    user_auth.stage1_denial(principal, method, path),
                    (principal, method, path))

    def test_shared_credentials_only_for_admin_at_the_pc(self):
        # 設置PCへ直接ログインした admin だけ。中継と他のロールは閉じる（§123）。
        for principal in self.principals():
            opened = principal['kind'] == 'user' \
                and principal['role'] == 'admin'
            for method, path in ISSUANCE_PATHS:
                self.assertEqual(
                    user_auth.stage1_denial(principal, method, path),
                    None if opened else ISSUE, (principal, method, path))

    def test_individual_mcp_and_unknown_paths_closed(self):
        for principal in self.principals():
            for method, path in UNKNOWN_PATHS:
                self.assertEqual(
                    user_auth.stage1_denial(principal, method, path), EXEC,
                    (principal, method, path))

    def test_individual_chat_and_settings_not_blocked_by_stage1(self):
        for principal in self.principals():
            for method, path in ALLOWED_PATHS:
                self.assertIsNone(
                    user_auth.stage1_denial(principal, method, path),
                    (principal, method, path))

    def test_shared_maintenance_credentials_unchanged(self):
        # 保守資格の既存経路は第1段階では閉じない（個人経路と分離する）。
        for kind in ('api_key', 'mcp_key', 'gateway_key'):
            principal = {'kind': kind, 'username': None,
                         'user_id': None, 'role': 'admin'}
            for method, path in (DEV_PATHS + REMOTE_PATHS
                                 + ISSUANCE_PATHS + UNKNOWN_PATHS):
                self.assertIsNone(
                    user_auth.stage1_denial(principal, method, path),
                    (kind, method, path))

    def test_unknown_subject_fails_closed(self):
        for principal in (None, {}, {'kind': 'public'},
                          {'kind': 'agent'}, {'kind': 'mystery'}):
            self.assertEqual(
                user_auth.stage1_denial(principal, 'GET', '/api/chats'),
                EXEC, principal)


class OwnershipBoundaryTest(unittest.TestCase):
    def test_individual_scope_is_own_data_only(self):
        scope = ownership.scope_from_principal(
            {'kind': 'user', 'username': 'alice', 'user_id': 'uid-a',
             'role': 'admin'})
        self.assertTrue(scope.can_access('uid-a'))
        self.assertFalse(scope.can_access('uid-b'))
        # 所有者なし（共有資格・移行前）データは個別ユーザに見せない。
        self.assertFalse(scope.can_access(None))
        self.assertEqual(scope.new_owner_id, 'uid-a')
        where, args = scope.sql_filter('owner_id')
        self.assertEqual((where, args), ('owner_id=?', ('uid-a',)))

    def test_user_without_immutable_id_is_denied(self):
        # username だけでは同名再作成と区別できないため安全側に倒す。
        for principal in (
                {'kind': 'user', 'username': 'alice', 'role': 'admin'},
                {'kind': 'gateway_user', 'username': 'alice',
                 'user_id': '', 'role': 'admin'}):
            scope = ownership.scope_from_principal(principal)
            self.assertEqual(scope.kind, 'denied')
            self.assertFalse(scope.can_access('uid-a'))
            self.assertEqual(scope.sql_filter('owner_id'), ('1=0', ()))

    def test_shared_scope_stays_unrestricted_and_unowned(self):
        for kind in ('api_key', 'mcp_key', 'gateway_key'):
            scope = ownership.scope_from_principal(
                {'kind': kind, 'username': None, 'user_id': None,
                 'role': 'admin'})
            self.assertTrue(scope.unrestricted)
            self.assertIsNone(scope.new_owner_id)


class ChatInitAlertTest(unittest.TestCase):
    def test_init_does_not_alert_on_denied_api(self):
        # 初期化時の拒否APIで alert を出さない（401だけログインへ誘導）。
        text = read_static('index.js')
        init = text.split('async function init(){', 1)[1].split(
            "$('accountSettings')", 1)[0]
        self.assertNotIn('alert(', init)
        self.assertIn('e.status===401', init)


if __name__ == '__main__':
    unittest.main()
