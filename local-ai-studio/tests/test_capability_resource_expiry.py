# 期限付きgrant（DESIGN_RECORD §64、設計ID D-01）の回帰テスト。
# 資源×操作の明示拒否へ {"until": ISO8601} で期限を付ける。
import unittest

from studio.capability_registry import (authorize_alias,
                                        authorize_operation,
                                        registry_summary)

FUTURE = '2999-01-01T00:00:00+09:00'
PAST = '2000-01-01T00:00:00+09:00'


def _config(resource_operations=None):
    development = {'git_tools': True, 'allow_git_push': True,
                   'allow_source_read': True,
                   'workspaces': {'self': 'app', 'project': '.'},
                   'remote': {'allow_ssh': True,
                              'ssh_targets': {'host-a': {}},
                              'github_sources': {'repo-a': {}}}}
    if resource_operations is not None:
        development['capability_resource_operations'] = \
            resource_operations
    return {'development': development}


class CapabilityResourceExpiryTest(unittest.TestCase):
    def test_active_until_denies_only_that_resource_operation(self):
        config = _config({'workspace:self': {'git.push': {'until': FUTURE}}})
        decision = authorize_alias(config, 'git_push', ['workspace:self'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['resource_blocked'])
        self.assertTrue(any(FUTURE in r for r in decision['reasons']))
        # 他資源・他操作は継続する。
        self.assertTrue(authorize_alias(
            config, 'git_push', ['workspace:project'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_status', ['workspace:self'])['allowed'])

    def test_expired_until_returns_to_existing_effective(self):
        config = _config({'workspace:self': {'git.push': {'until': PAST}}})
        decision = authorize_alias(config, 'git_push', ['workspace:self'])
        self.assertTrue(decision['allowed'])
        self.assertFalse(decision['resource_blocked'])
        resources = registry_summary(config)['resources']
        self.assertEqual(resources['denied'], [])
        self.assertEqual(resources['expired'],
                         [{'resource_id': 'workspace:self',
                           'operation_id': 'git.push', 'until': PAST}])

    def test_denied_row_carries_until(self):
        config = _config({'workspace:self': {'git.push': {'until': FUTURE},
                                             'git.status': False}})
        resources = registry_summary(config)['resources']
        self.assertIn({'resource_id': 'workspace:self',
                       'operation_id': 'git.push', 'until': FUTURE},
                      resources['denied'])
        self.assertIn({'resource_id': 'workspace:self',
                       'operation_id': 'git.status', 'until': None},
                      resources['denied'])
        self.assertEqual(resources['expired'], [])

    def test_invalid_until_blocks_only_that_operation(self):
        for value in ({'until': 'not-a-date'}, {'until': ''}, {},
                      {'until': FUTURE, 'effect': False},
                      {'expires': FUTURE}, {'until': 123}):
            config = _config({'workspace:self': {'git.push': value}})
            decision = authorize_alias(config, 'git_push',
                                       ['workspace:self'])
            self.assertFalse(decision['allowed'], value)
            self.assertTrue(decision['resource_blocked'], value)
            self.assertTrue(authorize_alias(
                config, 'git_status', ['workspace:self'])['allowed'],
                value)

    def test_bool_form_unchanged(self):
        config = _config({'workspace:self': {'git.push': False,
                                             'git.status': True}})
        self.assertFalse(authorize_alias(
            config, 'git_push', ['workspace:self'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_status', ['workspace:self'])['allowed'])
        self.assertTrue(authorize_alias(
            _config(), 'git_push', ['workspace:self'])['allowed'])

    def test_operation_level_expiry(self):
        config = _config({'ssh:host-a': {'exec.inspect': {'until': FUTURE}}})
        decision = authorize_operation(config, 'exec.inspect', ['ssh:host-a'])
        self.assertFalse(decision['allowed'])
        config = _config({'ssh:host-a': {'exec.inspect': {'until': PAST}}})
        self.assertTrue(authorize_operation(
            config, 'exec.inspect', ['ssh:host-a'])['allowed'])

    def test_status_read_exempt(self):
        config = _config({'workspace:self': {'service.status': {'until': FUTURE}}})
        self.assertTrue(authorize_alias(
            config, 'get_development_health', ['workspace:self'])['allowed'])


if __name__ == '__main__':
    unittest.main()
