# -*- coding: utf-8 -*-
"""裏で動く調査コマンド（実行能力設計 §3.7、設計ID AK-01）のテスト。

番号・取消・持ち主・再起動は偽の実行役で、途中の出力と後始末は本物の WSL で
確かめる。
"""
import sqlite3
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from studio import isolated_runs
from studio.chat_agent import ChatAgentTools
from studio.chat_tool_loop import ReadLog, read_signature, should_wait
from studio.isolated_exec import WslRunner
from studio.isolated_runs import IsolatedRuns
from studio.ownership import SHARED, Scope
from tests import test_isolated_exec as iso

ADMIN, OPERATOR = iso.ADMIN, iso.OPERATOR
OTHER = Scope('user', owner_id='other-id', username='x', role='operator')


class LiveRunner(iso.FakeRunner):
    """合図があるまで動き続け、途中の出力を送る実行役。"""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.started = threading.Event()
        self.sent = [('stdout', b'one\ntwo\npart')]

    def launch(self, payload, seconds, on_output=None, cancel=None):
        value = super().launch(payload, seconds)
        if on_output is None or 'refused' in value:
            return value
        for name, data in self.sent:
            on_output(name, data)
        self.started.set()
        while not self.release.wait(0.01):
            if cancel.is_set():
                return {'termination': 'cancelled', 'exit_code': None}
        return {key: item for key, item in value.items()
                if key not in ('stdout', 'stderr')}


class RunsBase(iso.Base):
    def setUp(self):
        super().setUp()
        self.runner = LiveRunner()
        self.exec = self.build(self.runner)
        self.path = self.root / 'runs.sqlite3'
        self.now = 1000.0
        self.runs = self.make()
        self.addCleanup(self.settle)

    def make(self, days=None):
        return IsolatedRuns(self.exec, lambda: sqlite3.connect(self.path),
                            days, clock=lambda: self.now)

    def settle(self):
        self.runner.release.set()
        self.wait(self.runs)

    def wait(self, runs):
        until = time.monotonic() + 20
        while runs.running():
            self.assertLess(time.monotonic(), until, '終わらない')
            time.sleep(0.01)

    def start(self, scope=ADMIN, **extra):
        found = self.runs.start(scope, 'self', 'ls -R', **extra)
        self.assertTrue(self.runner.started.wait(20))
        return found['execution_id']


class RunsTest(RunsBase):
    def test_returns_at_once_and_shows_the_output_so_far(self):
        run = self.start()
        self.now += 90
        found = self.runs.get(ADMIN, run)
        self.assertEqual(
            (found['status'], found['stdout_tail'], found['elapsed_seconds'],
             found['limit_seconds']),
            # 書きかけの行は、秘密の値が途中で切れて伏せられないので出さない。
            ('running', 'one\ntwo\n', 90.0, 1800))
        self.runner.release.set()
        self.wait(self.runs)
        found = self.runs.get(ADMIN, run)
        self.assertEqual(
            (found['status'], found['exit_code'], found['stdout'],
             found['next_offset'], found['source']['files']),
            ('completed', 0, 'one\ntwo\npart', None, 3))
        # 途中の出力を受け取る形で、上限いっぱいの時間を渡している。
        config = self.runner.runs[0][0]
        self.assertEqual((config['stream'], config['seconds']), (True, 1800))

    def test_cancel_waits_for_the_end_and_keeps_the_partial_output(self):
        run = self.start()
        found = self.runs.cancel(ADMIN, run)
        self.assertEqual((found['status'], found['cancelled']),
                         ('cancelled', True))
        found = self.runs.get(ADMIN, run)
        self.assertEqual(found['stdout'], 'one\ntwo\npart')
        self.assertIn('途中まで', found['note'])
        again = self.runs.cancel(ADMIN, run)
        self.assertEqual((again['status'], again['cancelled']),
                         ('cancelled', False))

    def test_only_the_owner_and_the_shared_key_see_it(self):
        run = self.start(OPERATOR)
        for scope in (OTHER, ADMIN):
            for call in (self.runs.get, self.runs.cancel, self.runs.brief):
                with self.assertRaisesRegex(ValueError, 'Unknown'):
                    call(scope, run)
            self.assertEqual(self.runs.list(scope)['total'], 0)
            self.assertIsNone(self.runs.workspace_of(run, scope))
            # 混んでいる理由にも、他人の番号を出さない。
            with self.assertRaises(ValueError) as caught:
                self.runs.start(scope, 'self', 'ls')
            self.assertNotIn(run, str(caught.exception))
        with self.assertRaisesRegex(ValueError, run):
            self.runs.start(OPERATOR, 'self', 'ls')
        for scope in (OPERATOR, SHARED):
            self.assertEqual(self.runs.get(scope, run)['status'], 'running')
        self.assertEqual((self.runs.running(OTHER), self.runs.running(OPERATOR)),
                         (0, 1))

    def test_short_commands_still_run_beside_it(self):
        self.start()
        self.assertEqual(self.exec.run('self', 'ls')['status'], 'completed')

    def test_restart_marks_it_interrupted_not_finished(self):
        run = self.start()
        again = self.make()     # 前の本体が消えて、記録だけが残った状態
        found = again.get(ADMIN, run)
        self.assertEqual((found['status'], found['output_available']),
                         ('interrupted', False))
        self.assertIn('分からない', found['note'])

    def test_bad_requests_start_nothing(self):
        self.config['development']['job_timeout_seconds'] = 600
        for extra in ({'timeout_seconds': 601}, {'timeout_seconds': 0},
                      {'timeout_seconds': True}, {'paths': ['missing']}):
            with self.assertRaises(ValueError):
                self.runs.start(ADMIN, 'self', 'ls', **extra)
        self.remote['allow_isolated_exec'] = False
        with self.assertRaisesRegex(ValueError, '許可されていません'):
            self.runs.start(ADMIN, 'self', 'ls')
        self.assertEqual((self.runs.running(), self.runs.list(ADMIN)['total'],
                          self.runner.runs), (0, 0, []))

    def test_failed_isolation_is_not_reported_as_a_run(self):
        self.runner.probe['network'] = 'pass'
        run = self.runs.start(ADMIN, 'self', 'ls')['execution_id']
        self.wait(self.runs)
        found = self.runs.get(ADMIN, run)
        self.assertEqual((found['status'], found['exit_code']),
                         ('refused', None))
        self.assertIn('実行していません', found['error'])
        self.assertEqual(self.runner.runs, [])

    def test_long_output_is_paged_and_secrets_stay_hidden(self):
        secret = 'ghp_' + 'abcd' * 9
        text = 'token ' + secret + '\n' + 'x' * 30000 + '\n'
        self.runner.sent = [('stdout', text.encode())]
        run = self.start()
        self.assertNotIn('abcd' * 4, str(self.runs.get(ADMIN, run)))
        self.runner.release.set()
        self.wait(self.runs)
        whole, offset = '', 0
        while offset is not None:
            page = self.runs.get(ADMIN, run, offset)
            self.assertLessEqual(len(page['stdout']), 24000)
            whole, offset = whole + page['stdout'], page['next_offset']
        self.assertEqual(len(whole), page['total_chars'])
        self.assertTrue(whole.endswith('x\n'))
        self.assertNotIn('abcd' * 4, whole)
        self.assertLessEqual(
            len(self.runs.get(ADMIN, run, chat=True)['stdout']), 5000)

    def test_unfinished_key_block_is_not_shown_while_running(self):
        self.runner.sent = [('stdout', b'before\n-----BEGIN RSA PRIVATE KEY'
                                       b'-----\nMIIE-first-lines\n')]
        found = self.runs.get(ADMIN, self.start())
        self.assertEqual(found['stdout_tail'], 'before\n')

    def test_output_is_kept_for_the_last_ten_and_old_records_go(self):
        self.runner.release.set()
        ids = []
        for _ in range(isolated_runs.KEEP_OUTPUTS + 1):
            ids.append(self.runs.start(ADMIN, 'self', 'ls')['execution_id'])
            self.wait(self.runs)
            self.now += 1
        self.assertIs(self.runs.get(ADMIN, ids[0])['output_available'], False)
        self.assertIs(self.runs.get(ADMIN, ids[-1])['output_available'], True)
        self.runs.retention_days = lambda: 1
        self.now += 86400 - 1
        self.runs.start(ADMIN, 'self', 'ls')
        self.wait(self.runs)
        # 期限を過ぎた記録だけが消える。
        self.assertEqual(self.runs.list(ADMIN, 100)['total'], 2)

    def test_stopped_targets_are_left_out_of_the_list(self):
        self.start()
        self.assertEqual(self.runs.list(
            ADMIN, hidden=lambda ids: ids == ['workspace:self']),
            {'total': 0, 'runs': []})


class ChatRunsTest(RunsBase):
    """チャットの道具から始めて、待って、止める。"""

    def setUp(self):
        super().setUp()
        self.config['development']['workspaces']['project'] = str(self.root)
        jobs = iso.Jobs(self.root, self.config)
        jobs.isolated, jobs.isolated_runs = self.exec, self.runs
        self.grants = Mock()
        self.grants.list_for.return_value = ['self']
        self.tools = ChatAgentTools(jobs, Mock(), self.grants, SimpleNamespace(
            remote=self.remote), self.config)
        self.turn = {'chat_id': 'c', 'user_text': '調べて', 'turn_id': 't'}

    def call(self, name, args, scope=OPERATOR, **turn):
        return self.tools.execute(scope, name, args, {**self.turn, **turn})

    def names(self, scope=OPERATOR):
        return {d['function']['name'] for d in self.tools.definitions(scope)}

    def begin(self, **turn):
        found = self.call('run_isolated_command',
                          {'command': 'ls', 'background': True}, **turn)
        self.assertEqual(found.get('status'), 'running', found)
        self.assertTrue(self.runner.started.wait(20))
        return found['execution_id']

    def test_start_read_and_stop(self):
        self.assertNotIn('cancel_isolated_command', self.names())
        run = self.begin()
        # 止めるものがある間だけ、取消の道具を渡す。他人には渡さない。
        self.assertIn('cancel_isolated_command', self.names())
        self.assertNotIn('cancel_isolated_command', self.names(ADMIN))
        read = {'execution_id': run}
        self.assertEqual(self.call('get_execution_result', read)['status'],
                         'running')
        for scope in (OTHER, ADMIN):
            for name in ('get_execution_result', 'cancel_isolated_command'):
                self.assertIn('error', self.call(name, read, scope))
        self.assertIs(self.call('cancel_isolated_command', read)['cancelled'],
                      True)
        self.assertEqual(self.call('get_execution_result', read)['stdout'],
                         'one\ntwo\npart')

    def test_waits_for_the_end_not_for_every_line(self):
        read = {'execution_id': self.begin()}
        log = ReadLog()
        sign = read_signature('get_execution_result', read)
        first = self.call('get_execution_result', read)
        self.assertFalse(should_wait(log, sign, 'get_execution_result', first))
        log.text(sign, first, 'x')
        self.now += 5
        self.assertTrue(should_wait(
            log, sign, 'get_execution_result',
            self.call('get_execution_result', read)))
        self.runner.release.set()
        self.wait(self.runs)
        self.assertFalse(should_wait(
            log, sign, 'get_execution_result',
            self.call('get_execution_result', read)))

    def test_notice_has_no_output_and_only_own_runs(self):
        run = self.begin()
        self.runner.release.set()
        self.wait(self.runs)
        found = self.tools.job_statuses(OPERATOR, [], (), [run])['executions']
        self.assertEqual(found, [{
            'execution_id': run, 'status': 'completed',
            'label': '調査コマンド（self）: ls'}])
        self.assertEqual(self.tools.job_statuses(
            OTHER, [], (), [run])['executions'], [])

    def test_chosen_project_and_lost_grant_are_respected(self):
        run = self.begin()
        for connection in ({'method': 'local', 'target': 'project'},
                           {'method': 'ssh', 'target': 'pc'}):
            self.remote.update(allow_ssh=True, ssh_targets={
                'pc': {'allowed': True}})
            found = self.tools._connection_args
            with self.assertRaises(ValueError):
                found(Scope('user', owner_id='op-id', role='admin'), 'admin',
                      'get_execution_result', {'execution_id': run},
                      connection)
        self.grants.list_for.return_value = []
        self.assertIn('error', self.call('get_execution_result',
                                         {'execution_id': run}))

    def test_time_limit_of_a_short_run_tells_how_to_go_on(self):
        self.runner.reply = {**self.runner.reply, 'termination': 'time_limit'}
        found = self.call('run_isolated_command', {'command': 'ls'})
        self.assertIn('background', found['note'])
        self.assertIn('error', self.call('run_isolated_command', {
            'command': 'ls', 'background': 'yes'}))


class EntryRunsTest(iso.EntryTest):
    """MCPと画面のAPIから、同じ1件を見て止める。"""

    # 準備だけを使い、継承した検査は走らせない。
    test_refused_until_enabled_in_settings_then_runs = None
    test_operation_deny_stops_it_before_it_starts = None
    test_check_works_before_enabling_and_only_from_allowed_network = None
    URL = '/api/v1/dev/isolated-runs'

    def setUp(self):
        keep, iso.FakeRunner = iso.FakeRunner, LiveRunner
        self.addCleanup(setattr, iso, 'FakeRunner', keep)
        super().setUp()
        self.addCleanup(self.runner.release.set)

    def tool(self, name, **args):
        result = self.client.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': name, 'arguments': args}}).json()['result']
        import json
        return result['isError'], json.loads(result['content'][0]['text'])

    def begin(self):
        self.enable()
        error, found = self.tool('run_isolated_command', command='ls',
                                 background=True)
        self.assertFalse(error, found)
        self.assertTrue(self.runner.started.wait(20))
        return found['execution_id']

    def test_mcp_starts_and_the_screen_stops(self):
        self.assertEqual(self.client.get(self.URL).json(),
                         {'total': 0, 'runs': []})
        run = self.begin()
        self.assertEqual(self.tool('get_isolated_command',
                                   execution_id=run)[1]['status'], 'running')
        row = self.client.get(self.URL).json()['runs'][0]
        self.assertEqual((row['execution_id'], row['command']), (run, 'ls'))
        # 動いている間の再起動は断る。
        status = self.tool('studio_status')[1]
        self.assertEqual(status['active_isolated_commands'], 1)
        reply = self.client.post(f'{self.URL}/{run}/cancel')
        self.assertEqual((reply.status_code, reply.json()['cancelled']),
                         (200, True), reply.text)
        self.assertEqual(self.client.get(f'{self.URL}/{run}').json()['stdout'],
                         'one\ntwo\npart')
        self.assertEqual(self.tool('cancel_isolated_command',
                                   execution_id=run)[1]['cancelled'], False)
        for path in (f'{self.URL}/{run}?stream=x', f'{self.URL}/{run}?offset=-1',
                     self.URL + '?limit=0'):
            self.assertEqual(self.client.get(path).status_code, 400)
        self.assertEqual(self.client.get(self.URL + '/none').status_code, 404)
        self.assertTrue(self.tool('get_isolated_command',
                                  execution_id='none')[0])

    def test_target_settings_apply_to_the_number(self):
        run = self.begin()
        dev = self.m.CONFIG['development']
        dev['capability_resource_operations'] = {
            'workspace:self': {'task.cancel': False}}
        self.assertEqual(self.client.post(
            f'{self.URL}/{run}/cancel').status_code, 403)
        self.assertTrue(self.tool('cancel_isolated_command',
                                  execution_id=run)[0])
        dev['capability_resource_operations'] = {
            'workspace:self': {'task.cancel': 'confirm'}}
        held = self.client.post(f'{self.URL}/{run}/cancel')
        self.assertEqual(held.headers.get('X-Error-Code'), 'APPROVAL_REQUIRED',
                         held.text)
        self.assertEqual(self.client.get(f'{self.URL}/{run}').json()['status'],
                         'running')
        dev['capability_resource_operations'] = {
            'workspace:self': {'task.read': False}}
        self.assertEqual(self.client.get(self.URL).json()['total'], 0)
        self.assertEqual(self.client.get(f'{self.URL}/{run}').status_code, 403)
        # 設定を無効に戻した後でも、動いているものは止められる。
        dev['capability_resource_operations'] = {}
        dev['remote']['allow_isolated_exec'] = False
        self.assertTrue(self.client.post(
            f'{self.URL}/{run}/cancel').json()['cancelled'])


class RealRunsTest(iso.Base):
    """本物の WSL で、途中の出力・取消・後始末を確かめる。"""

    @classmethod
    def setUpClass(cls):
        reason = iso._isolation_missing()
        if reason:
            raise unittest.SkipTest(reason)

    def setUp(self):
        super().setUp()
        self.exec = self.build(WslRunner())
        self.runs = IsolatedRuns(
            self.exec, lambda: sqlite3.connect(self.root / 'runs.sqlite3'))

    def until(self, run, ready, seconds=60):
        limit = time.monotonic() + seconds
        while True:
            found = self.runs.get(ADMIN, run)
            if ready(found):
                return found
            self.assertLess(time.monotonic(), limit, found)
            time.sleep(0.1)

    def test_shows_output_while_running_and_cancel_leaves_no_process(self):
        mark = '7%09d' % (time.time_ns() % 1_000_000_000)
        run = self.runs.start(
            ADMIN, 'self', 'echo 始まり; ls; (setsid sleep %s &); sleep 600'
            % mark)['execution_id']
        found = self.until(run, lambda r: 'lib' in r.get('stdout_tail', ''))
        self.assertIn('始まり', found['stdout_tail'])
        self.assertTrue(self.exec.runner.leftover(mark))
        started = time.monotonic()
        self.assertIs(self.runs.cancel(ADMIN, run)['cancelled'], True)
        self.assertLess(time.monotonic() - started, 12)
        self.assertFalse(self.exec.runner.leftover(mark))
        self.assertIn('始まり', self.runs.get(ADMIN, run)['stdout'])

    def test_large_output_exit_code_and_time_limit(self):
        run = self.runs.start(
            ADMIN, 'self', 'seq 1 300000; echo err >&2; exit 3')[
                'execution_id']
        found = self.until(run, lambda r: r['status'] != 'running')
        self.assertEqual((found['status'], found['exit_code'],
                          found['stdout_truncated'], found['stderr']),
                         ('completed', 3, True, 'err\n'))
        self.assertEqual(found['total_chars'], isolated_runs.KEEP_BYTES)
        run = self.runs.start(ADMIN, 'self', 'echo a; sleep 60',
                              timeout_seconds=1)['execution_id']
        found = self.until(run, lambda r: r['status'] != 'running')
        self.assertEqual((found['status'], found['stdout']),
                         ('time_limit', 'a\n'))


if __name__ == '__main__':
    unittest.main()
