# -*- coding: utf-8 -*-
"""チャットエージェント段階3（docs/設計/確定設計/チャットエージェント設計.md）の回帰テスト。

SSH固定操作・git実行系の権限、承認フロー（承認ボタン）、
任意コマンド拒否、背景実行の結果・失敗理由、監査連携を固定する。
実SSH先・実リポジトリへは触れず、すべてモックで確認する。
"""
import threading
import time
import unittest

from tests.approval_helpers import attach, run_approved
from studio.chat_agent import ChatAgentTools, allowed_tool_names
from studio.ownership import Scope

CONFIG = {'development': {'enabled': True}}
ADMIN = Scope('user', owner_id='admin-id', username='owner', role='admin')
OPERATOR = Scope('user', owner_id='op-id', username='family',
                 role='operator')
CHAT = Scope('user', owner_id='chat-id', username='guest', role='chat')
SHARED = Scope('shared')

STAGE3_TOOLS = ('ssh_operation', 'ssh_plan', 'get_execution_result',
                'git_commit', 'git_fetch', 'git_pull', 'git_push')


class FakeJobs:
    events_store = None
    base = '/nonexistent'


class FakeGrants:
    def list_for(self, owner_id):
        return ['self']


class FakeGit:
    def __init__(self):
        self.calls = []
        self.fail = None
        self.block = None
        self.head = 'a' * 40
        self.disabled = set()

    def require(self, commit=False, pull=False, push=False):
        # 本物（git_tools.py）と同じ区分で、設定の許可を確かめる。
        for name, wanted in (('commit', commit), ('pull', pull),
                             ('push', push)):
            if wanted and name in self.disabled:
                raise ValueError('Git %s is disabled' % name)

    def approval_state(self, operation, paths=None):
        return {'head': self.head}, ''

    def _run(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        if self.block is not None:
            self.block.wait(5)
        if self.fail is not None:
            raise ValueError(self.fail)
        return {'workspace': 'self', name: 'ok'}

    def status(self):
        return {'status': '## main\n'}

    def commit(self, paths, message):
        return self._run('commit', paths, message)

    def fetch(self):
        return self._run('fetch')

    def pull(self):
        return self._run('pull')

    def push(self, confirm=False):
        return self._run('push', confirm=confirm)


class FakeRemote:
    def __init__(self):
        self.calls = []
        self.plans = []
        self.result_status = 'succeeded'

    def status(self):
        return {'ssh_enabled': True, 'ssh_targets': ['target']}

    def ssh_operation(self, target, operation, params=None, job_id=None,
                      base_sha=None, files=None):
        self.calls.append((target, operation, params, job_id, base_sha,
                           files))
        result = {'operation': operation, 'status': self.result_status,
                  'exit_code': 0, 'log': 'done', 'data': {}}
        if self.result_status != 'succeeded':
            result['error_kind'] = 'refused'
            result['error_message'] = '対象が拒否しました'
        return result

    def ssh_plan(self, target, job_id, files, profile=None, base_sha=None):
        self.plans.append((target, job_id, files, profile, base_sha))
        return {'dry_run': True, 'steps': []}


class FakeAudit:
    def __init__(self):
        self.entries = []
        self.fail_on = None

    def record(self, event, operation, job_id=None, status=None,
               duration_ms=None, target_sha=None, target=None,
               detail=None):
        if event == self.fail_on:
            raise OSError('audit disk full')
        entry = {'event': event, 'operation': operation,
                 'job_id': job_id, 'status': status, 'target': target,
                 'detail': detail}
        self.entries.append(entry)
        return entry


def make_tools():
    git = FakeGit()
    remote = FakeRemote()
    audit = FakeAudit()
    tools = ChatAgentTools(
        FakeJobs(), lambda workspace=None: git, FakeGrants(), remote,
        CONFIG, health=lambda: {'version': 'test'}, audit=audit)
    attach(tools)
    return tools, git, remote, audit


def turn(turn_id, text='実行して', chat_id='chat-1'):
    return {'chat_id': chat_id, 'user_text': text, 'turn_id': turn_id}


def wait_execution(tools, execution_id):
    for _ in range(250):
        result = tools.execute(
            ADMIN, 'get_execution_result',
            {'execution_id': execution_id}, turn=turn('poll'))
        if result.get('status') != 'running':
            return result
        time.sleep(0.02)
    raise AssertionError('execution did not finish: %s' % execution_id)


class Stage3PermissionTest(unittest.TestCase):
    def test_stage3_tools_admin_only(self):
        admin_names = allowed_tool_names(ADMIN, CONFIG)
        shared_names = allowed_tool_names(SHARED, CONFIG)
        operator_names = allowed_tool_names(OPERATOR, CONFIG)
        for name in STAGE3_TOOLS:
            self.assertIn(name, admin_names)
            self.assertIn(name, shared_names)
            self.assertNotIn(name, operator_names)
        self.assertEqual(allowed_tool_names(CHAT, CONFIG), [])
        tools, git, remote, _ = make_tools()
        for scope in (OPERATOR, CHAT):
            result = tools.execute(
                scope, 'ssh_operation',
                {'target': 'target', 'operation': 'probe'},
                turn=turn('t1'))
            self.assertIn('error', result)
            result = tools.execute(
                scope, 'git_push', {'confirm': True}, turn=turn('t1'))
            self.assertIn('error', result)
        self.assertEqual(remote.calls, [])
        self.assertEqual(git.calls, [])


class Stage3SshTest(unittest.TestCase):
    def test_read_operation_runs_immediately(self):
        tools, _, remote, _ = make_tools()
        result = tools.execute(
            ADMIN, 'ssh_operation',
            {'target': 'target', 'operation': 'read_files',
             'params': {'paths': ['a.py']}}, turn=turn('t1'))
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['impact'], 'read')
        self.assertEqual(remote.calls[0][1], 'read_files')

    def test_write_operation_requires_approval_button(self):
        tools, _, remote, audit = make_tools()
        args = {'target': 'target', 'operation': 'run_checks',
                'job_id': 'job-1', 'params': {'profile': 'default'}}
        first = tools.execute(ADMIN, 'ssh_operation', args, turn=turn('t1'))
        self.assertEqual(first['status'], 'confirmation_required')
        self.assertEqual(first['summary']['operation'], 'run_checks')
        # 同一ターンの自己確認も、次ターンの同意の言葉も実行にならない。
        for turn_id, text in (('t1', '実行して'), ('t2', 'どうなった？'),
                              ('t3', '実行して')):
            result = tools.execute(ADMIN, 'ssh_operation',
                                   {**args, 'confirm': True},
                                   turn=turn(turn_id, text=text))
            self.assertEqual(result['status'], 'confirmation_required')
        self.assertEqual(remote.calls, [])
        # 承認ボタンで背景実行が始まり、結果が引ける。
        started = run_approved(tools, ADMIN, 'ssh_operation', args,
                               turn('t4'))
        self.assertEqual(started['status'], 'running')
        finished = wait_execution(tools, started['execution_id'])
        self.assertEqual(finished['status'], 'succeeded')
        self.assertEqual(finished['result']['operation'], 'run_checks')
        self.assertEqual(len(remote.calls), 1)
        events = [e['event'] for e in audit.entries]
        self.assertIn('approval_requested', events)
        self.assertIn('approval_decided', events)
        self.assertIn('chat_execution_started', events)
        self.assertIn('chat_execution_finished', events)

    def test_confirm_without_turn_does_not_run(self):
        tools, _, remote, _ = make_tools()
        result = tools.execute(
            ADMIN, 'ssh_operation',
            {'target': 'target', 'operation': 'create_worktree',
             'job_id': 'job-1', 'base_sha': 'a' * 40, 'confirm': True})
        self.assertEqual(result['status'], 'confirmation_required')
        self.assertEqual(remote.calls, [])

    def test_arbitrary_command_is_rejected(self):
        tools, _, remote, _ = make_tools()
        for args in (
                {'target': 'target', 'operation': 'shell'},
                {'target': 'target', 'operation': 'rm -rf /'},
                {'target': 'target', 'operation': 'probe',
                 'command': 'id'},
                {'target': 'target', 'operation': 'probe',
                 'params': {'command': 'id'}},
                {'target': 'target', 'operation': 'probe',
                 'params': {'retention_days': 0}},
                {'target': 'target', 'operation': 'read_files',
                 'files': [{'path': 'a.py', 'content': 'x'}]}):
            result = tools.execute(ADMIN, 'ssh_operation', args,
                                   turn=turn('t1'))
            self.assertIn('error', result, args)
        self.assertEqual(remote.calls, [])

    def test_apply_files_summary_hides_content(self):
        tools, _, remote, _ = make_tools()
        args = {'target': 'target', 'operation': 'apply_files',
                'job_id': 'job-1', 'base_sha': 'b' * 40,
                'files': [{'path': 'a.py', 'content': 'secret-body',
                           'expected_sha256': 'c' * 64}]}
        first = tools.execute(ADMIN, 'ssh_operation', args, turn=turn('t1'))
        self.assertEqual(first['status'], 'confirmation_required')
        self.assertEqual(first['summary']['file_paths'], ['a.py'])
        self.assertNotIn('secret-body', str(first))
        # 承認者には、書き込む中身も見せる（DBへは残さない）。
        rid = first['approval_request_id']
        self.assertIn('secret-body', tools.approvals.get(
            rid, ADMIN, content=True)['content'])
        self.assertNotIn('secret-body', str(tools.approvals._row(rid)))
        started = run_approved(tools, ADMIN, 'ssh_operation', args,
                               turn('t2'))
        finished = wait_execution(tools, started['execution_id'])
        self.assertEqual(finished['status'], 'succeeded')
        self.assertEqual(remote.calls[0][5][0]['path'], 'a.py')

    def test_refused_result_is_not_success(self):
        tools, _, remote, _ = make_tools()
        remote.result_status = 'refused'
        args = {'target': 'target', 'operation': 'cleanup_expired_worktrees'}
        started = run_approved(tools, ADMIN, 'ssh_operation', args,
                               turn('t1'))
        finished = wait_execution(tools, started['execution_id'])
        self.assertEqual(finished['status'], 'refused')
        self.assertEqual(finished['error'], '対象が拒否しました')

    def test_ssh_plan_is_dry_run(self):
        tools, _, remote, _ = make_tools()
        result = tools.execute(
            ADMIN, 'ssh_plan',
            {'target': 'target', 'job_id': 'job-1', 'files': ['a.py']},
            turn=turn('t1'))
        self.assertTrue(result['dry_run'])
        self.assertEqual(remote.calls, [])
        self.assertEqual(len(remote.plans), 1)


class Stage3GitTest(unittest.TestCase):
    def test_git_commit_requires_approval_then_runs(self):
        tools, git, _, audit = make_tools()
        args = {'workspace': 'self', 'paths': ['a.py'],
                'message': 'fix: x'}
        first = tools.execute(ADMIN, 'git_commit', args, turn=turn('t1'))
        self.assertEqual(first['status'], 'confirmation_required')
        self.assertEqual(first['summary']['paths'], ['a.py'])
        self.assertEqual(git.calls, [])
        started = run_approved(tools, ADMIN, 'git_commit', args,
                               turn('t2'))
        finished = wait_execution(tools, started['execution_id'])
        self.assertEqual(finished['status'], 'succeeded')
        self.assertEqual(git.calls[0][0], 'commit')
        self.assertEqual(git.calls[0][1], (['a.py'], 'fix: x'))
        # コミットメッセージ本文は監査へ残さない。
        self.assertNotIn('fix: x', str(audit.entries))

    def test_disabled_git_operations_do_not_ask_for_approval(self):
        tools, git, _, _ = make_tools()
        git.disabled = {'commit', 'pull', 'push'}
        for name, args in (('git_commit', {'paths': ['a.py'],
                                           'message': 'x'}),
                           ('git_push', {}), ('git_pull', {}),
                           ('git_fetch', {})):
            result = tools.execute(ADMIN, name, args, turn=turn('t1'))
            self.assertIn('disabled', result.get('error', ''), name)
        self.assertEqual(git.calls, [])

    def test_git_push_has_no_force_path(self):
        tools, git, _, _ = make_tools()
        for extra in ({'force': True}, {'remote': 'evil'},
                      {'ref': 'refs/heads/main'}):
            result = tools.execute(ADMIN, 'git_push', extra,
                                   turn=turn('t1'))
            self.assertIn('error', result, extra)
        first = tools.execute(ADMIN, 'git_push', {}, turn=turn('t1'))
        self.assertEqual(first['status'], 'confirmation_required')
        started = run_approved(tools, ADMIN, 'git_push', {}, turn('t2'))
        finished = wait_execution(tools, started['execution_id'])
        self.assertEqual(finished['status'], 'succeeded')
        self.assertEqual(git.calls, [('push', (), {'confirm': True})])

    def test_git_fetch_and_pull_require_approval(self):
        tools, git, _, _ = make_tools()
        for name in ('git_fetch', 'git_pull'):
            first = tools.execute(ADMIN, name, {}, turn=turn(name + '1'))
            self.assertEqual(first['status'], 'confirmation_required')
            started = run_approved(tools, ADMIN, name, {},
                                   turn(name + '2'))
            finished = wait_execution(tools, started['execution_id'])
            self.assertEqual(finished['status'], 'succeeded')
        self.assertEqual([c[0] for c in git.calls], ['fetch', 'pull'])

    def test_git_failure_is_reported_as_error(self):
        tools, git, _, _ = make_tools()
        git.fail = 'Working tree is not clean; refusing to pull'
        started = run_approved(tools, ADMIN, 'git_pull', {}, turn('t1'))
        finished = wait_execution(tools, started['execution_id'])
        self.assertEqual(finished['status'], 'error')
        self.assertIn('not clean', finished['error'])


class Stage3ExecutionRecordTest(unittest.TestCase):
    def test_unknown_execution_id_is_explicit_error(self):
        tools, _, _, _ = make_tools()
        result = tools.execute(
            ADMIN, 'get_execution_result',
            {'execution_id': 'f' * 32}, turn=turn('t1'))
        self.assertIn('error', result)
        self.assertIn('Unknown execution_id', result['error'])

    def test_audit_failure_blocks_execution(self):
        tools, git, _, audit = make_tools()
        audit.fail_on = 'chat_execution_started'
        result = run_approved(tools, ADMIN, 'git_fetch', {}, turn('t1'))
        self.assertIn('error', result)
        self.assertIn('監査ログ', result['error'])
        self.assertEqual(git.calls, [])

    def test_concurrency_limit(self):
        tools, git, _, _ = make_tools()
        git.block = threading.Event()
        started = []
        for index in range(2):
            result = run_approved(tools, ADMIN, 'git_fetch', {},
                                  turn('a%d' % index))
            self.assertEqual(result['status'], 'running')
            started.append(result['execution_id'])
        third = run_approved(tools, ADMIN, 'git_pull', {}, turn('a9'))
        self.assertIn('error', third)
        git.block.set()
        for execution_id in started:
            self.assertEqual(
                wait_execution(tools, execution_id)['status'],
                'succeeded')

    def test_job_statuses_executions_admin_only(self):
        tools, _, _, _ = make_tools()
        started = run_approved(tools, ADMIN, 'git_fetch', {}, turn('t1'))
        wait_execution(tools, started['execution_id'])
        admin = tools.job_statuses(
            ADMIN, [], execution_ids=[started['execution_id']])
        self.assertEqual(len(admin['executions']), 1)
        operator = tools.job_statuses(
            OPERATOR, [], execution_ids=[started['execution_id']])
        self.assertEqual(operator['executions'], [])


if __name__ == '__main__':
    unittest.main()
