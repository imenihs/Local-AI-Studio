# 主体×操作の明示拒否（CAPABILITY_AUTH_DESIGN §8・§67、D-01）の
# 回帰テスト。未設定時は既存実効不変、明示拒否だけが対象主体×操作を
# 止め、trueは新規付与しない。主体はサーバ導出のみ。
import unittest

from studio.capability_principals import (current_principal_ids,
                                         principal_ids_for,
                                         reset_current_principal,
                                         set_current_principal)
from studio.capability_registry import (authorize_alias,
                                        authorize_operation,
                                        registry_summary)


def _config(principal_operations=None, **dev):
    development = {'git_tools': True, 'allow_git_push': True,
                   'allow_source_read': True,
                   'workspaces': {'self': 'app', 'project': '.'}}
    development.update(dev)
    if principal_operations is not None:
        development['capability_principal_operations'] = \
            principal_operations
    return {'development': development}


class CapabilityPrincipalTest(unittest.TestCase):
    def test_principal_ids_are_server_derived(self):
        self.assertEqual(
            principal_ids_for({'kind': 'user', 'user_id': 'u1'}),
            ['user:u1'])
        # 中継経由と直接ログインは同一user_idで同一主体。
        self.assertEqual(
            principal_ids_for({'kind': 'gateway_user',
                               'user_id': 'u1'}),
            ['user:u1'])
        self.assertEqual(
            principal_ids_for({'kind': 'mcp_key'}),
            ['service:mcp_key'])
        self.assertEqual(
            principal_ids_for({'kind': 'api_key'}),
            ['service:api_key'])
        self.assertEqual(
            principal_ids_for({'kind': 'gateway_key'}),
            ['service:gateway_key'])
        # public・agent内部配送・主体不明は対象外。
        self.assertEqual(principal_ids_for({'kind': 'public'}), [])
        self.assertEqual(principal_ids_for({'kind': 'agent'}), [])
        self.assertEqual(principal_ids_for(None), [])
        self.assertEqual(
            principal_ids_for({'kind': 'user', 'user_id': None}), [])

    def test_unset_keeps_existing_effective(self):
        decision = authorize_alias(_config(), 'git_push',
                                   principal_ids=['user:u1'])
        self.assertTrue(decision['allowed'])
        self.assertFalse(decision['principal_blocked'])
        self.assertTrue(authorize_alias(
            _config({'user:u2': {'git.push': False}}), 'git_push',
            principal_ids=['user:u1'])['allowed'])

    def test_explicit_deny_blocks_only_that_principal_operation(self):
        config = _config({'user:u1': {'git.push': False}})
        decision = authorize_alias(config, 'git_push',
                                   principal_ids=['user:u1'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['principal_blocked'])
        self.assertEqual(decision['enforcement'], 'common')
        self.assertTrue(any('user:u1' in r
                            for r in decision['reasons']))
        # 他主体・他操作は継続する。
        self.assertTrue(authorize_alias(
            config, 'git_push',
            principal_ids=['service:mcp_key'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_status', principal_ids=['user:u1'])['allowed'])
        # operation単位入口でも同じ判定。
        self.assertFalse(authorize_operation(
            config, 'git.push', principal_ids=['user:u1'])['allowed'])

    def test_deny_blocks_conditional_and_ungated_entries(self):
        config = _config({'service:mcp_key': {
            'candidate.create': False, 'model.delegate': False}})
        self.assertFalse(authorize_alias(
            config, 'submit_development_job',
            principal_ids=['service:mcp_key'])['allowed'])
        self.assertFalse(authorize_alias(
            config, 'delegate_review',
            principal_ids=['service:mcp_key'])['allowed'])

    def test_true_grants_nothing(self):
        config = _config({'user:u1': {'git.push': True}},
                         allow_git_push=False)
        self.assertFalse(authorize_alias(
            config, 'git_push', principal_ids=['user:u1'])['allowed'])

    def test_expiry_active_and_expired(self):
        active = _config({'user:u1': {'git.push': {
            'until': '2999-01-01T00:00:00+09:00'}}})
        self.assertFalse(authorize_alias(
            active, 'git_push', principal_ids=['user:u1'])['allowed'])
        expired = _config({'user:u1': {'git.push': {
            'until': '2000-01-01T00:00:00+09:00'}}})
        self.assertTrue(authorize_alias(
            expired, 'git_push', principal_ids=['user:u1'])['allowed'])
        summary = registry_summary(
            expired, extra_known_principals=['user:u1'])
        self.assertEqual(
            summary['principals']['expired'][0]['principal_id'],
            'user:u1')

    def test_invalid_granularity(self):
        # 操作値不正は当該操作のみ、主体マップ不正は当該主体の全操作、
        # 全体不正は主体指定判定のみ実効無効。
        config = _config({'user:u1': {'git.push': 'no'}})
        self.assertFalse(authorize_alias(
            config, 'git_push', principal_ids=['user:u1'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_status', principal_ids=['user:u1'])['allowed'])
        config = _config({'user:u1': 'no'})
        self.assertFalse(authorize_alias(
            config, 'git_status', principal_ids=['user:u1'])['allowed'])
        config = _config('no')
        self.assertFalse(authorize_alias(
            config, 'git_push', principal_ids=['user:u1'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_push', principal_ids=[])['allowed'])

    def test_unknown_keys_visible_not_enforced(self):
        config = _config({'user:ghost': {'git.push': False},
                          'user:u1': {'no.such': False}})
        summary = registry_summary(
            config, extra_known_principals=['user:u1'])
        principals = summary['principals']
        self.assertIn('service:mcp_key',
                      principals['known_principals'])
        self.assertIn('user:u1', principals['known_principals'])
        self.assertEqual(principals['unknown_principals'],
                         ['user:ghost'])
        self.assertEqual(
            principals['unknown_operations'][0]['operation_id'],
            'no.such')
        self.assertTrue(authorize_alias(
            config, 'git_push', principal_ids=['user:u1'])['allowed'])

    def test_status_read_exempt(self):
        config = _config({'user:u1': {'service.status': False}})
        self.assertTrue(authorize_alias(
            config, 'get_development_health',
            principal_ids=['user:u1'])['allowed'])
        self.assertTrue(authorize_operation(
            config, 'service.status',
            principal_ids=['user:u1'])['allowed'])

    def test_resolver_state_round_trip(self):
        config = _config({'user:u1': {'git.push': False}})
        token = set_current_principal(
            {'kind': 'gateway_user', 'user_id': 'u1'})
        try:
            self.assertEqual(current_principal_ids(), ['user:u1'])
            # 明示引数が無ければResolver状態で判定する。
            self.assertFalse(
                authorize_alias(config, 'git_push')['allowed'])
            # 明示引数が優先する。
            self.assertTrue(authorize_alias(
                config, 'git_push',
                principal_ids=['service:api_key'])['allowed'])
        finally:
            reset_current_principal(token)
        self.assertEqual(current_principal_ids(), [])
        self.assertTrue(authorize_alias(config, 'git_push')['allowed'])


if __name__ == '__main__':
    unittest.main()
