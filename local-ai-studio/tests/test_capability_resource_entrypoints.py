# 他入口への資源判定配線（機能別認可設計 §62、設計ID D-01）の回帰テスト。
import unittest
from pathlib import Path
from unittest.mock import Mock

from fastapi import HTTPException

from studio.capability_registry import require_operation_switch
from studio.chat_agent import ChatAgentTools
from studio.ownership import Scope

ADMIN = Scope('user', owner_id='admin-id', username='owner', role='admin')


def _config():
    return {'development': {
        'enabled': True, 'allow_source_read': True,
        'workspaces': {'self': '', 'project': ''},
        'capability_resource_operations': {
            'workspace:self': {'source.list': False}}}}


class CapabilityResourceEntrypointTest(unittest.TestCase):
    def _chat_tools(self, config):
        jobs = Mock()
        jobs.workspace_files.return_value = {'files': []}
        grants = Mock()
        grants.list_for.return_value = ['self', 'project']
        return ChatAgentTools(jobs, Mock(), grants, Mock(), config,
                              health=lambda: {'version': 'x'})

    def test_chat_entry_blocked_by_resource_deny(self):
        # チャット入口でも資源×操作の明示拒否で止まる（§62）。
        result = self._chat_tools(_config()).execute(
            ADMIN, 'list_workspace_files', {'workspace': 'self'})
        self.assertIn('共通判定で停止', result.get('error', ''))
        self.assertIn('workspace:self', result.get('error', ''))
        self.assertIn('source.list', result.get('error', ''))

    def test_chat_other_resource_and_unset_unchanged(self):
        # 他資源は継続し、未設定時は既存実効を変えない。
        tools = self._chat_tools(_config())
        self.assertEqual(
            tools.execute(ADMIN, 'list_workspace_files',
                          {'workspace': 'project'}),
            {'files': []})
        unset = {'development': {'enabled': True,
                                 'allow_source_read': True,
                                 'workspaces': {'self': ''}}}
        self.assertEqual(
            self._chat_tools(unset).execute(
                ADMIN, 'list_workspace_files', {'workspace': 'self'}),
            {'files': []})
        # 状態読取は診断入口として対象外（§57）。
        self.assertEqual(
            tools.execute(ADMIN, 'get_development_health', {}),
            {'version': 'x'})

    def test_operation_switch_resource_argument(self):
        # operation単位入口でも資源指定で同じ判定が使える。
        config = {'development': {
            'workspaces': {'self': '', 'project': ''},
            'capability_resource_operations': {
                'workspace:self': {'git.revert': False}}}}
        with self.assertRaises(HTTPException):
            require_operation_switch(config, 'git.revert',
                                     ['workspace:self'])
        # 他資源・資源なし・未設定は止めない。
        require_operation_switch(config, 'git.revert',
                                 ['workspace:project'])
        require_operation_switch(config, 'git.revert')
        require_operation_switch({}, 'git.revert', ['workspace:self'])

    def test_rest_entrypoints_wire_resource_decision(self):
        # REST同等入口が資源判定を通ることの棚卸し固定（§62）。
        # 配線を外す変更はここで検出される。
        # GitHub の入口は、別のファイルに分けてある。
        source = ''.join((Path(__file__).resolve().parents[1] / 'studio'
                          / name).read_text(encoding='utf-8') for name in (
                              'integration.py', 'remote_github_api.py'))
        for alias in ('list_workspace_files', 'read_workspace_source',
                      'submit_development_job', 'git_status', 'git_diff',
                      'git_commit', 'ssh_plan', 'ssh_operation',
                      'github_verify_sha', 'github_create_work_branch',
                      'github_create_pull_request',
                      'github_merge_pull_request',
                      'github_delete_work_branch'):
            self.assertIn("_require_resource('%s'" % alias, source)
        self.assertIn("_require_operation_resource('git.revert'", source)
        self.assertIn("_require_operation_resource('model.delegate'",
                      source)
        self.assertGreaterEqual(source.count('_require_resource('), 14)


if __name__ == '__main__':
    unittest.main()
