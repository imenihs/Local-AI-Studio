"""個別ユーザの管理権限とデータ所有権を分離する契約。"""
import unittest
from studio.ownership import scope_from_principal, DENIED, SHARED


class TestPersonalScopeContract(unittest.TestCase):
    def test_personal_admin_direct_and_relayed(self):
        for kind in ('user', 'gateway_user'):
            with self.subTest(kind=kind):
                scope = scope_from_principal({
                    'kind': kind, 'role': 'admin', 'user_id': 'alice-id'})
                self.assertEqual(scope.kind, 'user')
                self.assertTrue(scope.can_access('alice-id'))
                self.assertFalse(scope.can_access('bob-id'))
                self.assertFalse(scope.can_access(None))
                self.assertEqual(scope.new_owner_id, 'alice-id')
                self.assertEqual(scope.sql_filter('owner_id'),
                                 ('owner_id=?', ('alice-id',)))

    def test_invalid_id_denied(self):
        for kind in ('user', 'gateway_user'):
            for value in (None, '', 1, [], {}):
                with self.subTest(kind=kind, value=value):
                    scope = scope_from_principal({
                        'kind': kind, 'role': 'admin', 'user_id': value})
                    self.assertIs(scope, DENIED)
                    self.assertFalse(scope.can_access('alice-id'))

    def test_shared_unchanged(self):
        for kind in ('api_key', 'mcp_key', 'gateway_key'):
            self.assertIs(scope_from_principal({'kind': kind}), SHARED)
