# ジョブ経由の資源解決（機能別認可設計 §63、設計ID D-01）の回帰テスト。
import unittest
from pathlib import Path
from unittest.mock import Mock

from studio.capability_registry import (JOB_ID_ALIASES, authorize_alias,
                                        resource_ids_for_job_request)
from studio.chat_agent import ChatAgentTools
from studio.ownership import Scope

ADMIN = Scope('user', owner_id='admin-id', username='owner', role='admin')


def _config(resource_operations=None):
    development = {'enabled': True,
                   'workspaces': {'self': 'app', 'project': '.'},
                   'remote': {'ssh_targets': {'host-a': {}}}}
    if resource_operations is not None:
        development['capability_resource_operations'] = \
            resource_operations
    return {'development': development}


class CapabilityJobResourceTest(unittest.TestCase):
    def test_derivation_from_job_request(self):
        # workspace未指定は投入時の既定self、remote SSH対象も含める。
        self.assertEqual(resource_ids_for_job_request({}),
                         ['workspace:self'])
        self.assertEqual(
            resource_ids_for_job_request(
                {'workspace': 'project',
                 'remote': {'method': 'ssh', 'target': 'host-a'}}),
            ['workspace:project', 'ssh:host-a'])
        # 再試行の上書き先資源も判定対象にする。
        self.assertEqual(
            resource_ids_for_job_request(
                {'workspace': 'self'}, {'workspace': 'project'}),
            ['workspace:self', 'workspace:project'])
        # 読めない記録では導出せず従来エラー経路を変えない。
        self.assertEqual(resource_ids_for_job_request(None), [])
        self.assertEqual(resource_ids_for_job_request('x'), [])

    def test_deny_blocks_job_operation_only_for_that_resource(self):
        config = _config({'workspace:self': {'task.retry': False}})
        ids = resource_ids_for_job_request({'workspace': 'self'})
        decision = authorize_alias(config, 'retry_development_job', ids)
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['resource_blocked'])
        other = resource_ids_for_job_request({'workspace': 'project'})
        self.assertTrue(authorize_alias(
            config, 'retry_development_job', other)['allowed'])
        # 未設定は既存実効不変。
        self.assertTrue(authorize_alias(
            _config(), 'retry_development_job', ids)['allowed'])

    def _chat_tools(self, config, request):
        jobs = Mock()
        jobs.raw_request.return_value = request
        jobs.get.return_value = {'id': 'job-1', 'status': 'needs_review',
                                 'request': request, 'result': {}}
        # 契約（§95）の組み立ては別に試す。ここでは元の記録をそのまま返す。
        jobs.describe.side_effect = lambda id, entry: jobs.get(id)
        grants = Mock()
        grants.list_for.return_value = ['self', 'project']
        return ChatAgentTools(jobs, Mock(), grants, Mock(), config,
                              health=lambda: {'version': 'x'})

    def test_chat_job_entry_blocked_by_resource_deny(self):
        # チャットのジョブID入口も所有者判定後に資源拒否で止まる。
        config = _config({'workspace:self': {'task.read': False}})
        tools = self._chat_tools(config, {'workspace': 'self'})
        result = tools.execute(ADMIN, 'get_development_job',
                               {'id': 'job-1'})
        self.assertIn('共通判定で停止', result.get('error', ''))
        self.assertIn('workspace:self', result.get('error', ''))
        # 他資源のジョブは継続する。
        tools = self._chat_tools(config, {'workspace': 'project'})
        result = tools.execute(ADMIN, 'get_development_job',
                               {'id': 'job-1'})
        self.assertIsNone(result.get('error'))
        self.assertEqual(result.get('status'), 'needs_review')

    def test_chat_unknown_job_keeps_legacy_error(self):
        # 未知ジョブでは資源を導出せず従来エラー経路のまま。
        config = _config({'workspace:self': {'task.read': False}})
        tools = self._chat_tools(config, {'workspace': 'self'})
        tools.jobs.raw_request.side_effect = KeyError('Unknown job')
        tools.jobs.get.side_effect = KeyError('Unknown job')
        result = tools.execute(ADMIN, 'get_development_job',
                               {'id': 'nope'})
        self.assertIn('Unknown job', result.get('error', ''))
        self.assertNotIn('workspace:self', result.get('error', ''))

    def test_job_id_entrypoints_wired(self):
        # MCP・REST・チャットのジョブID入口配線の棚卸し固定（§63）。
        root = Path(__file__).resolve().parents[1] / 'studio'
        integration = (root / 'integration.py').read_text(
            encoding='utf-8')
        self.assertIn('name in JOB_ID_ALIASES', integration)
        for alias in JOB_ID_ALIASES:
            self.assertIn("'%s'" % alias, integration)
        self.assertGreaterEqual(
            integration.count('_require_job_resource('), 7)
        self.assertIn("_require_operation_resource('release.apply'",
                      integration)
        chat = (root / 'chat_agent.py').read_text(encoding='utf-8')
        self.assertIn('def _require_job_resource', chat)
        for name in ('chat_agent_jobs.py', 'chat_agent_tests.py',
                     'chat_agent_decision.py'):
            source = (root / name).read_text(encoding='utf-8')
            self.assertIn('_require_job_resource(', source, name)


if __name__ == '__main__':
    unittest.main()
