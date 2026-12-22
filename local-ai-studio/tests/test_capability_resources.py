# 資源×操作の明示拒否（DESIGN_RECORD §61、設計ID D-01）の回帰テスト。
import unittest

from studio.capability_registry import (authorize_alias,
                                        authorize_operation,
                                        registry_summary,
                                        resource_ids_for_alias)


def _config(resource_operations=None, **dev):
    development = {'git_tools': True, 'allow_git_push': True,
                   'allow_source_read': True,
                   'workspaces': {'self': 'app', 'project': '.'},
                   'remote': {'allow_ssh': True,
                              'ssh_targets': {'host-a': {}},
                              'github_sources': {'repo-a': {}}}}
    development.update(dev)
    if resource_operations is not None:
        development['capability_resource_operations'] = \
            resource_operations
    return {'development': development}


class CapabilityResourceTest(unittest.TestCase):
    def test_unset_keeps_existing_effective(self):
        # 未設定・定義なしは既存実効の維持。欠如を拒否と解釈しない。
        decision = authorize_alias(_config(), 'git_push',
                                   ['workspace:self'])
        self.assertTrue(decision['allowed'])
        self.assertFalse(decision['resource_blocked'])
        self.assertTrue(authorize_alias(
            _config({'workspace:project': {'git.push': False}}),
            'git_push', ['workspace:self'])['allowed'])

    def test_explicit_deny_blocks_only_that_resource_operation(self):
        config = _config({'workspace:self': {'git.push': False}})
        decision = authorize_alias(config, 'git_push',
                                   ['workspace:self'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['resource_blocked'])
        self.assertEqual(decision['enforcement'], 'common')
        self.assertTrue(any('workspace:self' in r
                            for r in decision['reasons']))
        # 他資源・他操作は継続する。
        self.assertTrue(authorize_alias(
            config, 'git_push', ['workspace:project'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_status', ['workspace:self'])['allowed'])

    def test_true_grants_nothing(self):
        # trueは無操作。既存ゲートが無効なら従来どおり止まる。
        config = _config({'workspace:self': {'git.push': True}},
                         allow_git_push=False)
        self.assertFalse(authorize_alias(
            config, 'git_push', ['workspace:self'])['allowed'])

    def test_deny_blocks_conditional_entry(self):
        config = _config(
            {'workspace:self': {'candidate.create': False}})
        decision = authorize_alias(config, 'submit_development_job',
                                   ['workspace:self'])
        self.assertFalse(decision['allowed'])
        self.assertEqual(decision['gate_mode'], 'conditional')
        self.assertEqual(decision['enforcement'], 'common')

    def test_invalid_granularity(self):
        # 操作値不正は当該操作のみ、資源マップ不正は当該資源の全操作。
        config = _config({'workspace:self': {'git.push': 'off'}})
        self.assertFalse(authorize_alias(
            config, 'git_push', ['workspace:self'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_status', ['workspace:self'])['allowed'])
        config = _config({'workspace:self': 'git.push'})
        self.assertFalse(authorize_alias(
            config, 'git_status', ['workspace:self'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_status', ['workspace:project'])['allowed'])
        # マップ自体不正は資源指定判定だけを止める。
        config = _config('workspace:self')
        self.assertFalse(authorize_alias(
            config, 'git_push', ['workspace:self'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'delegate_review')['allowed'])

    def test_unknown_keys_listed_not_applied(self):
        config = _config({'workspace:nope': {'git.push': False},
                          'workspace:self': {'no.such': False}})
        self.assertTrue(authorize_alias(
            config, 'git_push', ['workspace:self'])['allowed'])
        resources = registry_summary(config)['resources']
        self.assertEqual(resources['unknown_resources'],
                         ['workspace:nope'])
        self.assertEqual(resources['unknown_operations'],
                         [{'resource_id': 'workspace:self',
                           'operation_id': 'no.such'}])
        self.assertIn('ssh:host-a', resources['known_resources'])
        self.assertIn('github:repo-a', resources['known_resources'])

    def test_status_read_exempt(self):
        config = _config({'workspace:self': {'service.status': False}})
        self.assertTrue(authorize_alias(
            config, 'get_development_health',
            ['workspace:self'])['allowed'])

    def test_operation_level_deny(self):
        config = _config({'ssh:host-a': {'exec.inspect': False}})
        decision = authorize_operation(config, 'exec.inspect',
                                       ['ssh:host-a'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['resource_blocked'])
        self.assertTrue(authorize_operation(
            config, 'exec.inspect')['allowed'])

    def test_resource_derivation(self):
        self.assertEqual(
            resource_ids_for_alias('list_workspace_files', {}),
            ['workspace:self'])
        # git操作の省略時は Studio のリポジトリ全体へ作用する（§71）。
        self.assertEqual(
            resource_ids_for_alias('git_push', {}),
            ['workspace:project'])
        self.assertEqual(
            resource_ids_for_alias('read_workspace_source',
                                   {'workspace': 'project'}),
            ['workspace:project'])
        self.assertEqual(
            resource_ids_for_alias('ssh_operation',
                                   {'target': 'host-a'}),
            ['ssh:host-a'])
        self.assertEqual(
            resource_ids_for_alias('github_create_pull_request',
                                   {'source': 'repo-a'}),
            ['github:repo-a'])
        self.assertEqual(
            resource_ids_for_alias(
                'submit_supervisor_patch',
                {'workspace': 'self',
                 'remote': {'method': 'ssh', 'target': 'host-a'}}),
            ['workspace:self', 'ssh:host-a'])
        # 委任はworkspace指定時のみ資源が定まる。agent入口は対象外。
        self.assertEqual(
            resource_ids_for_alias('delegate_review', {}), [])
        self.assertEqual(
            resource_ids_for_alias('agent_submit_operation',
                                   {'agent_id': 'x'}), [])


if __name__ == '__main__':
    unittest.main()
