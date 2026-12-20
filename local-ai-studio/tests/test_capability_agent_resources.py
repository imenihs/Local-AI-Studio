# agent資源（DESIGN_RECORD §65、設計ID D-01）の回帰テスト。
import unittest
from pathlib import Path

from studio.capability_registry import (authorize_alias,
                                        authorize_operation,
                                        registry_summary,
                                        resource_ids_for_alias,
                                        resource_ids_for_job_request)

ROOT = Path(__file__).resolve().parents[1]
KNOWN = ['agent:agent-a', 'agent:agent-b', 'agent:agent-old']


def _config(resource_operations=None, **dev):
    development = {'git_tools': True, 'allow_git_push': True,
                   'workspaces': {'self': 'app', 'project': '.'},
                   'remote': {'agent': {'enabled': True}}}
    development.update(dev)
    if resource_operations is not None:
        development['capability_resource_operations'] = resource_operations
    return {'development': development}


class CapabilityAgentResourceTest(unittest.TestCase):
    def test_unset_keeps_existing_effective(self):
        decision = authorize_alias(_config(), 'agent_submit_operation',
                                   ['agent:agent-a'],
                                   extra_known_resources=KNOWN)
        self.assertTrue(decision['allowed'])
        self.assertFalse(decision['resource_blocked'])

    def test_deny_only_that_agent_operation(self):
        config = _config({'agent:agent-a': {'exec.test': False}})
        decision = authorize_alias(config, 'agent_submit_operation',
                                   ['agent:agent-a'],
                                   extra_known_resources=KNOWN)
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['resource_blocked'])
        self.assertTrue(authorize_alias(
            config, 'agent_submit_operation', ['agent:agent-b'],
            extra_known_resources=KNOWN)['allowed'])
        self.assertTrue(authorize_alias(
            config, 'agent_list_jobs', ['agent:agent-a'],
            extra_known_resources=KNOWN)['allowed'])

    def test_revoked_known_and_unknown_distinguished(self):
        # 失効済みも既知として渡されれば拒否が効き、未知誤記は
        # healthのunknown_resourcesへ出て無効化に使われない。
        config = _config({'agent:agent-old': {'task.read': False},
                          'agent:nope': {'task.read': False}})
        self.assertFalse(authorize_alias(
            config, 'agent_list_jobs', ['agent:agent-old'],
            extra_known_resources=KNOWN)['allowed'])
        resources = registry_summary(
            config, extra_known_resources=KNOWN)['resources']
        self.assertIn('agent:agent-old', resources['known_resources'])
        self.assertEqual(resources['unknown_resources'], ['agent:nope'])
        self.assertIn({'resource_id': 'agent:agent-old',
                       'operation_id': 'task.read', 'until': None},
                      resources['denied'])

    def test_unscoped_list_all_agents(self):
        # agent_id未指定一覧は全登録agentを判定対象にする配線。
        config = _config({'agent:agent-b': {'task.read': False}})
        decision = authorize_alias(config, 'agent_list_jobs', KNOWN,
                                   extra_known_resources=KNOWN)
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['resource_blocked'])

    def test_derivation(self):
        # agent入口の資源導出はintegration側で補う（既存導出は不変）。
        self.assertEqual(resource_ids_for_alias(
            'agent_submit_operation', {'agent_id': 'agent-a'}), [])
        self.assertEqual(resource_ids_for_alias(
            'submit_development_job',
            {'workspace': 'self',
             'remote': {'method': 'agent', 'target': 'agent-a'}}),
            ['workspace:self', 'agent:agent-a'])
        self.assertEqual(resource_ids_for_job_request(
            {'workspace': 'self',
             'remote': {'method': 'agent', 'target': 'agent-a'}}),
            ['workspace:self', 'agent:agent-a'])

    def test_operation_level_and_true_grants_nothing(self):
        config = _config({'agent:agent-a': {'task.cancel': False}})
        self.assertFalse(authorize_operation(
            config, 'task.cancel', ['agent:agent-a'],
            extra_known_resources=KNOWN)['allowed'])
        # trueは無操作。方式ゲート無効なら従来どおり止まる。
        config = _config({'agent:agent-a': {'exec.test': True}},
                         remote={'agent': {'enabled': False}})
        self.assertFalse(authorize_alias(
            config, 'agent_submit_operation', ['agent:agent-a'],
            extra_known_resources=KNOWN)['allowed'])

    def test_known_error_blocks_only_with_agent_deny_config(self):
        config = _config({'agent:agent-a': {'exec.test': False}})
        decision = authorize_alias(
            config, 'agent_submit_operation', ['agent:agent-a'],
            extra_known_resources=[], known_error='db error')
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['resource_blocked'])
        # 拒否設定が無ければDB失敗で全面拒否しない。
        decision = authorize_alias(
            _config(), 'agent_submit_operation', ['agent:agent-a'],
            extra_known_resources=[], known_error='db error')
        self.assertFalse(decision['resource_blocked'])

    def test_wiring_inventory(self):
        integration = (ROOT / 'studio/integration.py').read_text(
            encoding='utf-8')
        for needle in ("_require_resource('agent_list_jobs'",
                       "_require_resource('agent_submit_operation'",
                       "_require_resource('agent_cancel_job'",
                       'agent_resource_ids', 'agent_job_agent_id'):
            self.assertIn(needle, integration)
        remote = (ROOT / 'studio/remote_service.py').read_text(
            encoding='utf-8')
        self.assertIn('def agent_resource_ids', remote)
        self.assertIn('def agent_job_agent_id', remote)


if __name__ == '__main__':
    unittest.main()
