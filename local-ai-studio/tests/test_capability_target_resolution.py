# 操作対象確定後の共通認可（機能別認可設計 §11・§71、設計ID D-01）の回帰テスト。
# 判定した対象と実際に作用する対象が一致することを、入口の実行で確かめる。
# 文字列の配線検査ではなく、dispatch 到達の有無と渡った対象を見る。
import importlib.util
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from tests.approval_helpers import attach, run_approved
from studio.chat_agent import ChatAgentTools
from studio.git_tools import GitTools
from studio.ownership import Scope

ADMIN = Scope('user', owner_id='admin-id', username='owner', role='admin')
OPERATOR = Scope('user', owner_id='op-id', username='member', role='operator')
LOCAL_PROJECT = {'method': 'local', 'target': 'project'}
LOCAL_SELF = {'method': 'local', 'target': 'self'}


class ChatTargetResolutionTest(unittest.TestCase):
    """チャット: UI選択・省略・明示指定が同じ対象として判定される。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def tools(self, denies, granted=('self', 'project')):
        config = {'development': {
            'enabled': True, 'allow_source_read': True,
            'workspaces': {'self': str(self.root),
                           'project': str(self.root)},
            'remote': {'allow_ssh': True, 'ssh_targets': {
                'host-a': {'allowed': True}, 'host-b': {'allowed': True}}},
            'capability_resource_operations': denies}}
        jobs = Mock()
        jobs.workspace_root.return_value = self.root
        jobs.workspace_files.return_value = {'files': []}
        jobs.submit.return_value = {'id': 'new', 'status': 'queued'}
        grants = Mock()
        grants.list_for.return_value = list(granted)
        remote = SimpleNamespace(
            remote=config['development']['remote'],
            ssh_operation=Mock(return_value={'status': 'ok'}))
        self.git = Mock()
        self.git.status.return_value = {'status': ''}
        return ChatAgentTools(jobs, Mock(return_value=self.git), grants,
                              remote, config)

    @staticmethod
    def turn(connection=None, turn_id='t1', text='見て'):
        turn = {'chat_id': 'c1', 'user_text': text, 'turn_id': turn_id}
        if connection is not None:
            turn['development_connection'] = connection
        return turn

    def test_selected_project_deny_blocks_with_and_without_argument(self):
        # 受入(1): 明示指定でもUI選択＋省略でも同じく拒否し、到達しない。
        for args in ({}, {'workspace': 'project'}):
            tools = self.tools({'workspace:project': {'source.list': False}})
            result = tools.execute(ADMIN, 'list_workspace_files', dict(args),
                                   self.turn(LOCAL_PROJECT))
            self.assertIn('workspace:project', result.get('error', ''), args)
            tools.jobs.workspace_files.assert_not_called()

    def test_deny_of_other_resource_does_not_block_selected_one(self):
        # 受入(2): self の拒否が、選択した project の操作を止めない。逆も同じ。
        tools = self.tools({'workspace:self': {'source.list': False}})
        self.assertEqual(
            tools.execute(ADMIN, 'list_workspace_files', {},
                          self.turn(LOCAL_PROJECT)), {'files': []})
        tools.jobs.workspace_files.assert_called_once_with(
            'project', None, 500)
        result = tools.execute(ADMIN, 'list_workspace_files', {},
                               self.turn(LOCAL_SELF))
        self.assertIn('workspace:self', result.get('error', ''))
        self.assertEqual(tools.jobs.workspace_files.call_count, 1)

    def test_selected_ssh_target_deny_blocks_when_target_omitted(self):
        denies = {'ssh:host-a': {'exec.inspect': False}}
        for args in ({'operation': 'repo_state'},
                     {'operation': 'repo_state', 'target': 'host-a'}):
            tools = self.tools(denies)
            result = tools.execute(
                ADMIN, 'ssh_operation', dict(args),
                self.turn({'method': 'ssh', 'target': 'host-a'}))
            self.assertIn('ssh:host-a', result.get('error', ''), args)
            tools.remote.ssh_operation.assert_not_called()
        tools = self.tools(denies)
        result = tools.execute(ADMIN, 'ssh_operation',
                               {'operation': 'repo_state'},
                               self.turn({'method': 'ssh',
                                          'target': 'host-b'}))
        self.assertEqual(result.get('status'), 'ok')
        self.assertEqual(tools.remote.ssh_operation.call_args[0][0], 'host-b')

    def test_conflicting_target_is_explained_and_not_dispatched(self):
        # 受入(3): 引数と選択先の矛盾は、対象を差し替えず理由付きで止める。
        tools = self.tools(None)
        result = tools.execute(ADMIN, 'list_workspace_files',
                               {'workspace': 'self'},
                               self.turn(LOCAL_PROJECT))
        self.assertIn('一致しません', result.get('error', ''))
        tools.jobs.workspace_files.assert_not_called()

    def test_default_workspace_without_connection_is_judged_and_used(self):
        # 接続未選択のチャット既定は self。判定も実行も self で一致する。
        tools = self.tools({'workspace:self': {'git.status': False}})
        result = tools.execute(ADMIN, 'git_status', {}, self.turn())
        self.assertIn('workspace:self', result.get('error', ''))
        tools.git_for.assert_not_called()
        # project の拒否は、同じリポジトリの self にも効く（§80）。その検査は
        # test_git_targets.py。ここでは、既定の対象が self であることを見る。
        tools = self.tools(None)
        self.assertEqual(tools.execute(ADMIN, 'git_status', {}, self.turn()),
                         {'status': ''})
        tools.git_for.assert_called_once_with('self')

    def test_execution_result_uses_recorded_resource(self):
        # 実行IDの照会は、記録にある対象で判定する。
        tools = self.tools({'ssh:host-a': {'task.read': False}})
        for key, target in (('e1', 'host-a'), ('e2', 'host-b')):
            tools._executions[key] = {
                'execution_id': key, 'status': 'succeeded',
                'summary': {'target': target}}
        denied = tools.execute(ADMIN, 'get_execution_result',
                               {'execution_id': 'e1'}, self.turn())
        self.assertIn('ssh:host-a', denied.get('error', ''))
        self.assertEqual(tools.execute(
            ADMIN, 'get_execution_result', {'execution_id': 'e2'},
            self.turn()).get('status'), 'succeeded')

    def test_unassigned_operator_learns_nothing_from_deny_reason(self):
        # 割当の無い資源は、拒否設定の有無や内容を理由に出さない。
        tools = self.tools({'workspace:project': {'source.list': False}},
                           granted=('self',))
        result = tools.execute(OPERATOR, 'list_workspace_files',
                               {'workspace': 'project'}, self.turn())
        self.assertEqual(result, {'error': 'RESOURCE_NOT_AVAILABLE'})

    def test_other_owner_job_keeps_nonexistent_answer(self):
        tools = self.tools({'workspace:project': {'task.read': False}})
        tools.jobs.raw_request.return_value = {'workspace': 'project',
                                               'owner_id': 'someone'}
        result = tools.execute(OPERATOR, 'get_development_job',
                               {'id': 'j1'}, self.turn())
        self.assertEqual(result, {'error': 'Unknown job'})

    def test_denied_job_resource_is_not_offered_for_confirmation(self):
        # 拒否される操作の確認を先に求めない（ジョブIDの対象も先に解決）。
        tools = self.tools({'workspace:project': {'task.retry': False}})
        tools.config['development']['capability_principal_operations'] = {
            'user:admin-id': {'task.retry': 'confirm'}}
        tools.jobs.raw_request.return_value = {'workspace': 'project'}
        result = tools.execute(ADMIN, 'retry_development_job', {'id': 'j1'},
                               self.turn())
        self.assertIn('workspace:project', result.get('error', ''))
        tools.jobs.retry.assert_not_called()

    def test_confirmation_is_bound_to_resolved_target(self):
        # 省略で出した承認要求は、同じ対象の明示指定と同じ要求になる。
        tools = attach(self.tools(None))
        tools.config['development']['capability_principal_operations'] = {
            'user:admin-id': {'git.status': 'confirm'}}
        shown = tools.execute(ADMIN, 'git_status', {},
                              self.turn(LOCAL_PROJECT))
        self.assertEqual(shown['status'], 'confirmation_required')
        self.assertEqual(shown['summary']['args']['workspace'], 'project')
        again = tools.execute(
            ADMIN, 'git_status', {'workspace': 'project'},
            self.turn(LOCAL_PROJECT, 't2', 'はい、実行して'))
        self.assertEqual(again['approval_request_id'],
                         shown['approval_request_id'])
        tools.git_for.assert_not_called()
        result = run_approved(tools, ADMIN, 'git_status', {},
                              self.turn(LOCAL_PROJECT, 't3'))
        self.assertEqual(result, {'status': ''})
        tools.git_for.assert_called_once_with('project')


class EntryTargetResolutionTest(unittest.TestCase):
    """MCP・REST: 省略時の既定と記録側の対象を、実行と同じ対象で判定する。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.base = self.top / 'local-ai-studio'
        self.base.mkdir()
        src = Path(__file__).parents[1]
        for name in ('app.py', 'config.json'):
            shutil.copy2(src / name, self.base / name)
        spec = importlib.util.spec_from_file_location(
            'target_resolution_' + str(time.time_ns()), self.base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(self.m)
        self.dev = self.m.CONFIG['development']
        self.dev.update(enabled=True, git_tools=True, allow_source_read=True,
                        workspaces={'self': str(self.base),
                                    'project': str(self.top)})
        self.c = TestClient(self.m.app, client=('127.0.0.1', 50000))
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        self.c.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})

    def deny(self, resource, operation):
        self.dev['capability_resource_operations'] = {
            resource: {operation: False}}

    def call(self, name, args):
        r = self.c.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': name, 'arguments': args}}).json()['result']
        return r['isError'], json.loads(r['content'][0]['text'])

    def test_mcp_git_default_is_judged_as_the_repository_it_uses(self):
        with patch.object(GitTools, 'status', autospec=True,
                          side_effect=lambda g: {
                              'root': str(g.workspace_root)}) as status:
            # 省略時に作用するのは Studio のリポジトリ（project）。
            self.deny('workspace:project', 'git.status')
            for args in ({}, {'workspace': 'project'}):
                error, body = self.call('git_status', args)
                self.assertTrue(error, args)
                self.assertIn('workspace:project', body['error'])
            status.assert_not_called()
            # 作用しない self の拒否で、省略時の操作を止めない。
            self.deny('workspace:self', 'git.status')
            error, body = self.call('git_status', {})
            self.assertFalse(error, body)
            self.assertEqual(body['root'], str(self.top))
            self.assertTrue(self.call('git_status',
                                      {'workspace': 'self'})[0])

    def test_git_default_follows_the_registered_name_of_that_root(self):
        # 名前ではなく実体で決める。別名で登録しても同じ対象になる。
        self.dev['workspaces'] = {'self': str(self.base),
                                  'studio-root': str(self.top)}
        self.deny('workspace:studio-root', 'git.status')
        with patch.object(GitTools, 'status', autospec=True,
                          return_value={}) as status, \
                patch.object(GitTools, 'ui_status', autospec=True,
                             return_value={}) as ui:
            error, body = self.call('git_status', {})
            self.assertTrue(error)
            self.assertIn('workspace:studio-root', body['error'])
            r = self.c.get('/api/v1/dev/git/status')
            self.assertEqual(r.status_code, 403, r.text)
            status.assert_not_called()
            ui.assert_not_called()

    def workflow(self, workspace=None):
        step = {'goal': 'x', 'files': ['sample.py']}
        if workspace:
            step['workspace'] = workspace
        return {'title': 't', 'steps': [step]}

    def test_workflow_submit_is_judged_by_step_resources(self):
        from studio.workflows import Workflows
        with patch.object(Workflows, 'submit', autospec=True,
                          return_value={'id': 'w1'}) as submit:
            self.deny('workspace:project', 'task.workflow')
            error, body = self.call('submit_development_workflow',
                                    self.workflow('project'))
            self.assertTrue(error)
            self.assertIn('workspace:project', body['error'])
            r = self.c.post('/api/v1/dev/workflows',
                            json=self.workflow('project'))
            self.assertEqual(r.status_code, 403)
            submit.assert_not_called()
            # 既定（省略）は self。project の拒否では止まらない。
            self.assertFalse(self.call('submit_development_workflow',
                                       self.workflow())[0])
            self.assertEqual(submit.call_count, 1)

    def test_workflow_id_entries_use_recorded_resources(self):
        from studio.workflows import Workflows
        record = {'request': self.workflow('project'), 'state': {},
                  'status': 'blocked'}
        with patch.object(Workflows, '_raw', autospec=True,
                          return_value=record), \
                patch.object(Workflows, 'resume', autospec=True,
                             return_value={'id': 'w1'}) as resume:
            self.deny('workspace:project', 'task.workflow')
            error, body = self.call('resume_development_workflow',
                                    {'id': 'w1'})
            self.assertTrue(error)
            self.assertIn('workspace:project', body['error'])
            self.assertEqual(self.c.post(
                '/api/v1/dev/workflows/w1/resume').status_code, 403)
            resume.assert_not_called()
            self.deny('workspace:self', 'task.workflow')
            self.assertFalse(self.call('resume_development_workflow',
                                       {'id': 'w1'})[0])
        # 未知IDは対象を導出せず、従来のエラーのまま。
        self.deny('workspace:project', 'task.workflow')
        error, body = self.call('resume_development_workflow', {'id': 'none'})
        self.assertTrue(error)
        self.assertIn('Unknown workflow', body['error'])

    def test_continue_work_session_uses_recorded_workspace(self):
        from studio.delegate_service import DelegateService
        from studio.work_session import WorkSessionStore
        work = {'work_session_id': 'ws1', 'workspace': 'project',
                'role': 'review', 'status': 'partial'}
        with patch.object(WorkSessionStore, 'get_aggregated', autospec=True,
                          return_value=work), \
                patch.object(WorkSessionStore, 'get', autospec=True,
                             return_value=work), \
                patch.object(WorkSessionStore, 'claim_continuation',
                             autospec=True, return_value='not_applicable'), \
                patch.object(DelegateService, 'specialist',
                             new=AsyncMock(return_value={'ok': True})) as run:
            self.deny('workspace:project', 'task.continue')
            args = {'work_session_id': 'ws1', 'prompt': '続けて'}
            error, body = self.call('continue_work_session', args)
            self.assertTrue(error)
            self.assertIn('workspace:project', body['error'])
            run.assert_not_called()
            # 判定した対象をそのまま実行へ渡す。
            self.deny('workspace:self', 'task.continue')
            self.assertFalse(self.call('continue_work_session', args)[0])
            self.assertEqual(run.call_args.kwargs['workspace'], 'project')


if __name__ == '__main__':
    unittest.main()
