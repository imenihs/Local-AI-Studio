"""チャット開発対象のサーバ側制約。"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from tests.approval_helpers import attach
from studio.chat_agent import ChatAgentTools
from studio.ownership import Scope
from studio.schemas import Chat


class ChatConnectionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        jobs = Mock()
        jobs.workspace_root.return_value = root
        jobs.raw_request.return_value = {'workspace': 'alpha', 'owner_id': 'u'}
        grants = Mock()
        grants.list_for.return_value = ['alpha']
        remote = SimpleNamespace(remote={'allow_ssh': True,
            'ssh_targets': {'host-a': {'allowed': True}, 'host-b': {'allowed': False},
                            'host-c': {'allowed': True}}})
        self.agent = ChatAgentTools(jobs, Mock(), grants, remote,
            {'development': {'enabled': True, 'workspaces': {'alpha': str(root), 'beta': str(root)}}})
        self.operator = Scope('user', 'u', 'user', 'operator')
        self.admin = Scope('user', 'a', 'admin', 'admin')
        self.reader = Scope('user', 'r', 'reader', 'chat')
        self.local = {'method': 'local', 'target': 'alpha'}

    def test_options(self):
        self.assertFalse(self.agent.connection_options(self.reader)['can_develop'])
        self.assertEqual(self.agent.connection_options(self.operator)['local'], ['alpha'])
        self.assertEqual(self.agent.connection_options(self.operator)['ssh'], [])
        self.assertEqual(self.agent.connection_options(self.admin)['ssh'], ['host-a', 'host-c'])
        selected = {'method': 'ssh', 'target': 'host-c'}
        self.agent.validate_connection(self.admin, selected)
        args = self.agent._connection_args(self.admin, 'admin', 'ssh_operation',
                                           {'operation': 'repo_state'}, selected)
        self.assertEqual(args['target'], 'host-c')
        with self.assertRaises(ValueError):
            self.agent._connection_args(self.admin, 'admin', 'ssh_operation',
                                        {'operation': 'repo_state', 'target': 'host-a'}, selected)
        for scope, conn in ((self.reader, self.local),
                            (self.operator, {'method': 'local', 'target': 'beta'}),
                            (self.operator, {'method': 'ssh', 'target': 'host-a'}),
                            (self.admin, {'method': 'ssh', 'target': 'host-b'})):
            with self.assertRaises(ValueError):
                self.agent.validate_connection(scope, conn)

    def test_none_and_target(self):
        none = {'method': 'none', 'target': None}
        self.assertEqual(self.agent.connection_definitions(self.admin, none), [])
        self.assertIn('error', self.agent.execute(self.admin, 'list_workspace_files', {},
                                    {'development_connection': none}))
        turn = {'development_connection': self.local}
        self.assertIn('error', self.agent.execute(self.operator, 'list_workspace_files',
                                    {'workspace': 'beta'}, turn))
        self.agent.jobs.workspace_files.assert_not_called()
        self.agent.execute(self.operator, 'list_workspace_files', {}, turn)
        self.agent.jobs.workspace_files.assert_called_once_with('alpha', None, 500)
        self.agent.jobs.raw_request.return_value = {'workspace': 'beta', 'owner_id': 'u'}
        self.assertIn('error', self.agent.execute(self.operator, 'get_development_job', {'id': 'job'}, turn))
        self.agent.jobs.get.assert_not_called()
        self.assertIn('error', self.agent.execute(self.admin, 'ssh_plan', {}, turn))

    def test_revocation_and_schema(self):
        self.agent.grants.list_for.return_value = []
        self.assertIn('error', self.agent.execute(self.operator, 'list_workspace_files', {},
                                    {'development_connection': self.local}))
        self.agent.jobs.workspace_files.assert_not_called()
        p = Chat(chat_id='c', text='hello', development_connection={'method':'none'})
        self.assertEqual(p.development_connection.model_dump(), {'method':'none','target':None})
        self.assertIsNone(Chat(chat_id='c', text='hello').development_connection)

    def test_web_ui_update_path_is_wired(self):
        root = Path(__file__).resolve().parents[1] / 'static'
        ui = (root / 'index-ui.js').read_text(encoding='utf-8')
        history = (root / 'index-history.js').read_text(encoding='utf-8')
        run = (root / 'index-run.js').read_text(encoding='utf-8')
        self.assertIn('refreshDevelopmentConnections(me);', ui)
        self.assertIn('syncDevelopmentConnection(blockedReason);', history)
        self.assertIn('development_connection:developmentConnection', run)

    def test_confirmation_target(self):
        a = {'chat_id':'c','development_connection':self.local}
        b = {'chat_id':'c','development_connection':{'method':'local','target':'beta'}}
        attach(self.agent)
        # 接続先が違えば別の承認要求になり、片方の承認で他方は動かない。
        ids = [self.agent._approval(self.admin, turn, 'git_status', {}, {})['approval_request_id']
               for turn in (a, b, a)]
        self.assertEqual(ids[0], ids[2])
        self.assertNotEqual(ids[0], ids[1])
