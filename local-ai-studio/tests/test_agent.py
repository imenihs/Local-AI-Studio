"""C方式（クライアントエージェント）基盤のテスト。

サーバー側 studio07/agent_server.py と対象PC側 agent/client_agent.py を対象とし、
登録・認証・失効、lease二重実行防止、冪等性、キャンセル、再起動復旧、
クライアント側のパス脱出・秘密ファイル・任意操作拒否、self-testを検証する。
実サーバー・実ネットワークは使わない（transportは差し替え）。
"""
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from studio07.agent_server import AgentError, AgentServer
from agent.client_agent import (ClientAgent, FixedOperations, load_config,
                                self_test)


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args],
                          capture_output=True, text=True, check=True).stdout


class FakeClock:
    """lease期限切れを sleep なしで再現するための時計。"""

    def __init__(self):
        self.now = 1_700_000_000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class AgentServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / 'agents.sqlite3'
        self.clock = FakeClock()
        self.server = AgentServer(self.db_path, lease_seconds=60,
                                  now_fn=self.clock)
        self.addCleanup(self.server.close)
        self.registered = self.server.register_agent('test-pc')
        self.agent_id = self.registered['agent_id']
        self.token = self.registered['token']

    def test_register_authenticate_and_revoke(self):
        self.assertTrue(self.server.authenticate(self.agent_id, self.token))
        self.assertFalse(self.server.authenticate(self.agent_id, 'wrong'))
        self.assertFalse(self.server.authenticate('agent-unknown', self.token))
        # 平文トークンはDBファイルに残らない（ハッシュのみ保存）。
        self.assertNotIn(self.token.encode(), self.db_path.read_bytes())
        # 一覧にもトークン・ハッシュは出ない。
        listed = self.server.list_agents()
        self.assertEqual([a['agent_id'] for a in listed], [self.agent_id])
        self.assertNotIn('token_hash', listed[0])
        # 失効後は認証・投入・pollすべて拒否される。
        self.server.revoke_agent(self.agent_id)
        self.assertFalse(self.server.authenticate(self.agent_id, self.token))
        with self.assertRaises(AgentError):
            self.server.submit_job(self.agent_id, 'probe')
        with self.assertRaises(AgentError):
            self.server.next_job(self.agent_id)

    def test_unknown_operation_rejected(self):
        with self.assertRaises(AgentError):
            self.server.submit_job(self.agent_id, 'shell', {'command': 'ls'})

    def test_lease_prevents_double_delivery_and_expires(self):
        job = self.server.submit_job(self.agent_id, 'probe')
        leased = self.server.next_job(self.agent_id)
        self.assertEqual(leased['job_id'], job['job_id'])
        self.assertEqual(leased['status'], 'leased')
        # lease中は二重に貸し出さない。
        self.assertIsNone(self.server.next_job(self.agent_id))
        # heartbeatでleaseが延長される。
        self.clock.advance(50)
        beat = self.server.heartbeat(self.agent_id, job['job_id'],
                                     leased['lease_id'])
        self.assertFalse(beat['cancel_requested'])
        self.clock.advance(50)  # 当初期限は過ぎたが延長済み
        self.assertIsNone(self.server.next_job(self.agent_id))
        # 延長後期限も過ぎれば再貸出できる（attempts増加・lease更新）。
        self.clock.advance(11)
        again = self.server.next_job(self.agent_id)
        self.assertEqual(again['job_id'], job['job_id'])
        self.assertEqual(again['attempts'], 2)
        self.assertNotEqual(again['lease_id'], leased['lease_id'])

    def test_idempotent_submit_and_result(self):
        args = {'workspace': 'proj', 'files': ['a.py']}
        first = self.server.submit_job(self.agent_id, 'read_files', args,
                                       operation_id='op-1')
        # 同一操作ID・同一内容の再投入は既存ジョブを返す。
        second = self.server.submit_job(self.agent_id, 'read_files', args,
                                        operation_id='op-1')
        self.assertEqual(first['job_id'], second['job_id'])
        # 同一操作ID・異なる内容は conflict。
        with self.assertRaises(AgentError) as ctx:
            self.server.submit_job(self.agent_id, 'read_files',
                                   {'workspace': 'proj', 'files': ['b.py']},
                                   operation_id='op-1')
        self.assertEqual(ctx.exception.kind, 'conflict')
        leased = self.server.next_job(self.agent_id)
        result = {'operation': 'read_files', 'ok': True,
                  'data': {'files': []}, 'error': None}
        done = self.server.report_result(self.agent_id, first['job_id'],
                                         result, leased['lease_id'])
        self.assertEqual(done['status'], 'done')
        self.assertFalse(done['duplicate'])
        # 結果の再報告は既存結果を返し、上書きしない。
        other = {'operation': 'read_files', 'ok': False, 'data': {},
                 'error': {'kind': 'execution_failed', 'message': 'x'}}
        dup = self.server.report_result(self.agent_id, first['job_id'], other)
        self.assertTrue(dup['duplicate'])
        self.assertEqual(dup['status'], 'done')
        self.assertEqual(self.server.get_result('op-1')['ok'], True)
        # 結果記録済みの操作は再貸出されない（再実行防止）。
        self.clock.advance(3600)
        self.assertIsNone(self.server.next_job(self.agent_id))
        # 完了後も同一操作IDの再投入は done のまま返る。
        third = self.server.submit_job(self.agent_id, 'read_files', args,
                                       operation_id='op-1')
        self.assertEqual(third['status'], 'done')

    def test_cancel_pending_and_running(self):
        pending = self.server.submit_job(self.agent_id, 'probe')
        cancelled = self.server.request_cancel(pending['job_id'])
        self.assertEqual(cancelled['status'], 'cancelled')
        self.assertIsNone(self.server.next_job(self.agent_id))
        running = self.server.submit_job(self.agent_id, 'run_checks',
                                         {'profile': 'unit'})
        leased = self.server.next_job(self.agent_id)
        self.server.mark_running(self.agent_id, running['job_id'],
                                 leased['lease_id'])
        requested = self.server.request_cancel(running['job_id'])
        self.assertEqual(requested['status'], 'running')
        self.assertTrue(requested['cancel_requested'])
        # キャンセル要求はheartbeatでエージェントへ伝わる。
        beat = self.server.heartbeat(self.agent_id, running['job_id'],
                                     leased['lease_id'])
        self.assertTrue(beat['cancel_requested'])
        reported = self.server.report_result(
            self.agent_id, running['job_id'],
            {'operation': 'run_checks', 'ok': False, 'data': {},
             'error': {'kind': 'cancelled', 'message': 'cancelled'}},
            leased['lease_id'])
        self.assertEqual(reported['status'], 'cancelled')

    def test_restart_recovery(self):
        done_job = self.server.submit_job(self.agent_id, 'probe',
                                          operation_id='op-done')
        leased = self.server.next_job(self.agent_id)
        self.server.report_result(
            self.agent_id, done_job['job_id'],
            {'operation': 'probe', 'ok': True, 'data': {'os': 'Linux'},
             'error': None}, leased['lease_id'])
        stuck = self.server.submit_job(self.agent_id, 'repo_state',
                                       operation_id='op-stuck')
        self.server.next_job(self.agent_id)  # leaseしたまま「再起動」
        self.server.close()
        self.clock.advance(3600)  # lease期限切れ
        reopened = AgentServer(self.db_path, lease_seconds=60,
                               now_fn=self.clock)
        self.addCleanup(reopened.close)
        # 登録・認証・結果が復旧する。
        self.assertTrue(reopened.authenticate(self.agent_id, self.token))
        self.assertEqual(reopened.get_result('op-done')['data']['os'], 'Linux')
        # 期限切れleaseは再貸出可能。完了済みは貸し出されない。
        job = reopened.next_job(self.agent_id)
        self.assertEqual(job['job_id'], stuck['job_id'])
        self.assertIsNone(reopened.next_job(self.agent_id))

    def test_long_poll_wakes_on_submit(self):
        server = AgentServer(self.db_path.parent / 'poll.sqlite3',
                             lease_seconds=60)
        self.addCleanup(server.close)
        reg = server.register_agent('poll-pc')
        received = []
        thread = threading.Thread(
            target=lambda: received.append(
                server.next_job(reg['agent_id'], wait_seconds=5)))
        thread.start()
        time.sleep(0.1)
        server.submit_job(reg['agent_id'], 'probe')
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(received[0]['operation'], 'probe')

    def test_job_expiry(self):
        job = self.server.submit_job(self.agent_id, 'probe',
                                     expires_in_seconds=30)
        self.clock.advance(31)
        self.assertIsNone(self.server.next_job(self.agent_id))
        expired = self.server.get_job(job['job_id'])
        self.assertEqual(expired['status'], 'failed')
        self.assertEqual(expired['result']['error']['kind'], 'timeout')


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class ClientOperationsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'proj'
        self.root.mkdir()
        git(self.root, 'init', '-q')
        git(self.root, 'config', 'user.name', 'Tester')
        git(self.root, 'config', 'user.email', 'tester@example.invalid')
        git(self.root, 'config', 'commit.gpgsign', 'false')
        (self.root / 'CLAUDE.md').write_text('# rules\n', encoding='utf-8')
        (self.root / 'a.py').write_text('print(1)\n', encoding='utf-8')
        (self.root / '.env').write_text('SECRET=1\n', encoding='utf-8')
        git(self.root, 'add', 'CLAUDE.md', 'a.py')
        git(self.root, 'commit', '-qm', 'init')
        self.head = git(self.root, 'rev-parse', 'HEAD').strip()
        self.config = {
            'server_url': 'https://example.invalid',
            'agent_id': 'agent-test', 'token': 'token-test',
            'workspaces': {'proj': str(self.root)},
            'worktree_root': str(self.base / 'worktrees'),
            'state_dir': str(self.base / 'state'),
            'test_profiles': {
                'unit': {'argv': [sys.executable, '-c', 'print("ok")'],
                         'timeout_seconds': 30},
                'slow': {'argv': [sys.executable, '-c',
                                  'import time; time.sleep(30)'],
                         'timeout_seconds': 30},
            },
        }
        self.ops = FixedOperations(self.config)

    def test_probe_repo_state_instructions_and_list(self):
        probe = self.ops.execute('probe', {})
        self.assertTrue(probe['ok'], probe)
        self.assertTrue(probe['data']['workspaces']['proj']['is_git'])
        state = self.ops.execute('repo_state', {'workspace': 'proj'})
        self.assertTrue(state['ok'], state)
        self.assertEqual(state['data']['head'], self.head)
        instructions = self.ops.execute(
            'read_instructions', {'workspace': 'proj', 'files': ['a.py']})
        self.assertTrue(instructions['ok'], instructions)
        paths = [i['path'] for i in instructions['data']['instructions']]
        self.assertEqual(paths, ['CLAUDE.md'])
        listed = self.ops.execute('list_files', {'workspace': 'proj'})
        self.assertTrue(listed['ok'], listed)
        self.assertIn('a.py', listed['data']['files'])
        self.assertNotIn('.env', listed['data']['files'])

    def test_path_escape_and_secret_rejected(self):
        for files in (['../outside.py'], ['/etc/passwd.py'], ['.env'],
                      ['config.json'], ['id_rsa'], ['sub/../../x.py'],
                      ['a.py', '.env']):
            result = self.ops.execute(
                'read_files', {'workspace': 'proj', 'files': files})
            self.assertFalse(result['ok'], files)
            self.assertEqual(result['error']['kind'], 'rejected', files)
        # 許可リスト外のルート・ワークスペース名も拒否。
        result = self.ops.execute('read_files',
                                  {'root': str(self.base), 'files': ['a.py']})
        self.assertFalse(result['ok'])
        result = self.ops.execute('repo_state', {'workspace': 'other'})
        self.assertFalse(result['ok'])
        # シンボリックリンク経由も拒否。
        outside = self.base / 'outside.py'
        outside.write_text('x\n', encoding='utf-8')
        try:
            (self.root / 'link.py').symlink_to(outside)
        except OSError:
            self.skipTest('symlink not permitted')
        result = self.ops.execute('read_files',
                                  {'workspace': 'proj', 'files': ['link.py']})
        self.assertFalse(result['ok'])

    def test_unknown_operation_and_arbitrary_command_rejected(self):
        result = self.ops.execute('shell', {'command': 'ls'})
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['kind'], 'rejected')
        created = self.ops.execute(
            'create_worktree',
            {'workspace': 'proj', 'worktree_id': 'job1', 'base_sha': self.head})
        self.assertTrue(created['ok'], created)
        # run_checks にコマンド文字列を渡しても実行されない。
        result = self.ops.execute(
            'run_checks', {'worktree_id': 'job1', 'profile': 'unit',
                           'command': 'echo hacked'})
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['kind'], 'rejected')
        # 未定義プロファイルは合格扱いにならない。
        result = self.ops.execute('run_checks',
                                  {'worktree_id': 'job1', 'profile': 'nope'})
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['kind'], 'unavailable')
        self.ops.execute('remove_worktree',
                         {'worktree_id': 'job1', 'force': True})

    def test_worktree_isolation_apply_checks_diff_remove(self):
        created = self.ops.execute(
            'create_worktree',
            {'workspace': 'proj', 'worktree_id': 'job2', 'base_sha': self.head})
        self.assertTrue(created['ok'], created)
        read = self.ops.execute('read_files',
                                {'workspace': 'proj', 'files': ['a.py']})
        base_hash = read['data']['files'][0]['sha256']
        applied = self.ops.execute('apply_files', {
            'worktree_id': 'job2',
            'files': [{'path': 'a.py', 'content': 'print(2)\n',
                       'expected_sha256': base_hash},
                      {'path': 'b.py', 'content': 'print(3)\n',
                       'must_not_exist': True}]})
        self.assertTrue(applied['ok'], applied)
        # 既存作業ツリーは不変。
        self.assertEqual((self.root / 'a.py').read_text(encoding='utf-8'),
                         'print(1)\n')
        self.assertFalse((self.root / 'b.py').exists())
        # 基準ハッシュ不一致は全体中止（部分適用なし）。
        conflict = self.ops.execute('apply_files', {
            'worktree_id': 'job2',
            'files': [{'path': 'a.py', 'content': 'print(9)\n',
                       'expected_sha256': base_hash}]})
        self.assertFalse(conflict['ok'])
        self.assertEqual(conflict['error']['kind'], 'conflict')
        checks = self.ops.execute('run_checks',
                                  {'worktree_id': 'job2', 'profile': 'unit'})
        self.assertTrue(checks['ok'], checks)
        self.assertIn('ok', checks['data']['log_excerpt'])
        diff = self.ops.execute('collect_diff', {'worktree_id': 'job2'})
        self.assertTrue(diff['ok'], diff)
        self.assertIn('print(2)', diff['data']['diff'])
        changed = {c['path'] for c in diff['data']['changed']}
        self.assertEqual(changed, {'a.py', 'b.py'})
        removed = self.ops.execute('remove_worktree',
                                   {'worktree_id': 'job2', 'force': True})
        self.assertTrue(removed['ok'], removed)
        # 破棄後は未知worktreeとして拒否される。
        result = self.ops.execute('collect_diff', {'worktree_id': 'job2'})
        self.assertFalse(result['ok'])

    def test_run_checks_cancel(self):
        self.ops.execute('create_worktree',
                         {'workspace': 'proj', 'worktree_id': 'job3',
                          'base_sha': self.head})
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        started = time.monotonic()
        result = self.ops.execute('run_checks',
                                  {'worktree_id': 'job3', 'profile': 'slow'},
                                  cancel_event=cancel)
        self.assertLess(time.monotonic() - started, 10)
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['kind'], 'cancelled')
        self.ops.execute('remove_worktree',
                         {'worktree_id': 'job3', 'force': True})


class ClientAgentTest(unittest.TestCase):
    """transport差し替えでpolling・冪等性・再起動照合を検証する。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'proj'
        self.root.mkdir()
        (self.root / 'a.txt').write_text('hello\n', encoding='utf-8')
        self.config = {
            'server_url': 'https://example.invalid',
            'agent_id': 'agent-test', 'token': 'token-test',
            'workspaces': {'proj': str(self.root)},
            'worktree_root': str(self.base / 'worktrees'),
            'state_dir': str(self.base / 'state'),
            'heartbeat_interval_seconds': 0.05,
        }
        self.sent = []
        self.jobs = []

        def transport(method, path, payload):
            self.sent.append((path, payload))
            if path.endswith('/poll'):
                return {'job': self.jobs.pop(0) if self.jobs else None}
            if path.endswith('/heartbeat'):
                return {'cancel_requested': False}
            return {'ok': True}

        self.transport = transport

    def make_agent(self):
        return ClientAgent(self.config, transport=self.transport)

    def job(self, operation_id='op-1'):
        return {'job_id': 'job-1', 'operation_id': operation_id,
                'operation': 'read_files', 'lease_id': 'lease-1',
                'args': {'workspace': 'proj', 'files': ['a.txt']}}

    def test_poll_execute_and_report(self):
        agent = self.make_agent()
        self.jobs.append(self.job())
        self.assertTrue(agent.run_once())
        results = [p for path, p in self.sent if path.endswith('/result')]
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]['result']['ok'])
        self.assertFalse(agent.run_once())  # ジョブなし

    def test_completed_operation_not_reexecuted(self):
        agent = self.make_agent()
        calls = []
        original = agent.operations.execute

        def counting(operation, args, cancel_event=None):
            calls.append(operation)
            return original(operation, args, cancel_event=cancel_event)

        agent.operations.execute = counting
        agent.handle_job(self.job())
        # 同じ操作が再配送されても再実行せず記録済み結果を返す。
        agent.handle_job(self.job())
        self.assertEqual(calls, ['read_files'])
        results = [p for path, p in self.sent if path.endswith('/result')]
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]['result'], results[1]['result'])

    def test_restart_does_not_reexecute_started_operation(self):
        agent = self.make_agent()
        # 実行中に落ちた状態を再現する。
        agent.state.record_started('op-1', 'job-1', 'read_files')
        restarted = self.make_agent()
        self.assertEqual(restarted.state.reconcile(), ['op-1'])
        calls = []
        restarted.operations.execute = lambda *a, **k: calls.append(a)
        result = restarted.handle_job(self.job())
        self.assertEqual(calls, [])  # 勝手に再実行しない
        self.assertFalse(result['ok'])
        self.assertEqual(result['error']['kind'], 'unknown')

    def test_self_test_and_update_check(self):
        result = self_test()
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['operation'], 'read_files')
        agent = self.make_agent()
        # 更新は確認のみ。自動更新しないことが明示される。
        check = agent.check_update(
            fetcher=lambda url: {'latest_version': '99.0.0'})
        self.assertTrue(check['update_available'])
        self.assertFalse(check['auto_update'])
        check = agent.check_update()
        self.assertFalse(check['update_available'])
        self.assertFalse(check['auto_update'])

    def test_config_file_roundtrip(self):
        config_path = self.base / 'config.json'
        config_path.write_text(json.dumps({
            'server_url': 'https://example.invalid',
            'agent_id': 'agent-test', 'token': 'token-test',
            'workspaces': {'proj': str(self.root)}}), encoding='utf-8')
        config = load_config(config_path)
        # state/worktree の既定は設定ファイルの隣（専用フォルダ内）。
        self.assertEqual(Path(config['state_dir']).parent, self.base)
        self.assertEqual(Path(config['worktree_root']).parent, self.base)
        result = self_test(config)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['operation'], 'probe')
        # http（非loopback）の接続先は拒否される。
        config['server_url'] = 'http://example.invalid'
        with self.assertRaises(ValueError):
            ClientAgent(config, transport=self.transport)


if __name__ == '__main__':
    unittest.main()
