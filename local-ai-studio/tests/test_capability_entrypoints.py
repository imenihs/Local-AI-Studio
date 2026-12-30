# 他入口の共通判定への寄せ（機能別認可設計 §58、設計ID D-01）の回帰テスト。
import unittest
from pathlib import Path
from unittest.mock import Mock

from studio.capability_registry import (authorize_alias, authorize_operation,
                                        registry_summary)
from studio.chat_agent import ChatAgentTools
from studio.ownership import Scope

ADMIN = Scope('user', owner_id='admin-id', username='owner', role='admin')


class CapabilityEntrypointTest(unittest.TestCase):
    def test_operation_switch_blocks_aliasless_operation(self):
        # MCP aliasを持たない正規操作もスイッチで止まる（§58）。
        config = {'development': {
            'capability_operations': {'release.apply': False}}}
        decision = authorize_operation(config, 'release.apply')
        self.assertTrue(decision['registered'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(any('release.apply' in r
                            for r in decision['reasons']))
        # 未知キー扱いで黙って効かない状態にしない。
        switches = registry_summary(config)['switches']
        self.assertEqual(switches['disabled_operations'], ['release.apply'])
        self.assertEqual(switches['unknown_operations'], [])

    def test_operation_unset_keeps_allowed_and_unknown_rejected(self):
        self.assertTrue(authorize_operation({}, 'git.revert')['allowed'])
        unknown = authorize_operation({}, 'no.such')
        self.assertFalse(unknown['registered'])
        self.assertFalse(unknown['allowed'])

    def test_feature_switch_blocks_operation(self):
        config = {'development': {'capability_features': {'git': False}}}
        self.assertFalse(authorize_operation(config, 'git.revert')['allowed'])
        self.assertTrue(
            authorize_operation(config, 'release.apply')['allowed'])

    def _chat_tools(self, config):
        jobs = Mock()
        jobs.workspace_files.return_value = {'files': []}
        grants = Mock()
        grants.list_for.return_value = ['self']
        return ChatAgentTools(jobs, Mock(), grants, Mock(), config,
                              health=lambda: {'version': 'x'})

    def test_chat_entry_blocked_by_switch(self):
        # チャット入口もMCP/RESTと同じスイッチで止まる。
        config = {'development': {'enabled': True, 'allow_source_read': True,
                                  'capability_operations':
                                  {'source.list': False}}}
        result = self._chat_tools(config).execute(
            ADMIN, 'list_workspace_files', {'workspace': 'self'})
        self.assertIn('共通判定で停止', result.get('error', ''))
        self.assertIn('source.list', result.get('error', ''))

    def test_chat_entry_unset_unchanged_and_status_exempt(self):
        config = {'development': {'enabled': True,
                                  'allow_source_read': True,
                                  'capability_features': {'service': False}}}
        tools = self._chat_tools(config)
        result = tools.execute(ADMIN, 'list_workspace_files',
                               {'workspace': 'self'})
        self.assertEqual(result, {'files': []})
        # 状態読取は診断入口としてスイッチ対象外（§57）。
        self.assertEqual(
            tools.execute(ADMIN, 'get_development_health', {}),
            {'version': 'x'})

    def test_chat_aliasless_tool_blocked_by_operation_switch(self):
        config = {'development': {'enabled': True,
                                  'capability_operations':
                                  {'release.apply': False}}}
        result = self._chat_tools(config).execute(
            ADMIN, 'approve_candidate_job', {'id': 'job-1'})
        self.assertIn('release.apply', result.get('error', ''))

    def test_rest_entrypoints_use_common_decision(self):
        # REST同等入口が共通判定を通ることの棚卸し固定（§58）。
        # 対応を外す変更はここで検出される。
        # GitHub の入口は、別のファイルに分けてある。
        source = ''.join((Path(__file__).resolve().parents[1] / 'studio'
                          / name).read_text(encoding='utf-8') for name in (
                              'integration.py', 'remote_github_api.py'))
        for alias in ('benchmark_vram', 'verify_code', 'read_workspace_source',
                      'submit_development_job', 'retry_development_job',
                      'submit_development_workflow', 'git_commit',
                      'ssh_operation', 'agent_submit_operation',
                      'github_merge_pull_request'):
            self.assertIn("_require_capability('%s')" % alias, source)
        self.assertIn("_require_operation('git.revert')", source)
        self.assertGreaterEqual(source.count('_require_capability('), 30)


if __name__ == '__main__':
    unittest.main()
