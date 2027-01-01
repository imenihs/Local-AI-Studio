"""C方式（クライアントエージェント）のテスト: 受付・実行・結果送信と、失効後の結果記録。"""
import contextlib
import io
import json
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path

from studio.agent_server import AgentServer
from agent import client_agent
from agent.client_agent import (
    AgentState, AuthError, ClientAgent, StateCorruptError, load_config,
    self_test)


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

        def counting(operation, args, cancel_event=None):
            calls.append(operation)
            return {'operation': operation, 'ok': True, 'error': None,
                    'data': {'run': len(calls)}}

        agent.operations.execute = counting
        job = {**self.job(), 'operation': 'apply_files'}
        agent.handle_job(job)
        # 同じ操作が再配送されても再実行せず記録済み結果を返す。
        agent.handle_job(job)
        self.assertEqual(calls, ['apply_files'])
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
        # Windowsの8.3短縮パスと通常パスの表記ゆれを吸収して比較する。
        self.assertEqual(Path(config['state_dir']).parent.resolve(),
                         self.base.resolve())
        self.assertEqual(Path(config['worktree_root']).parent.resolve(),
                         self.base.resolve())
        result = self_test(config)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['operation'], 'probe')
        # http（非loopback）の接続先は拒否される。
        config['server_url'] = 'http://example.invalid'
        with self.assertRaises(ValueError):
            ClientAgent(config, transport=self.transport)


    def test_corrupt_state_quarantined_and_startup_stops(self):
        state_dir = self.base / 'state'
        state_dir.mkdir(parents=True, exist_ok=True)
        state_path = state_dir / 'agent_state.json'
        state_path.write_text('{broken', encoding='utf-8')
        # 空として再実行せず、退避＋明示エラーで起動を止める。
        with self.assertRaises(StateCorruptError):
            AgentState(state_dir)
        self.assertFalse(state_path.exists())
        markers = list(state_dir.glob('agent_state.json.corrupt-*'))
        self.assertEqual(len(markers), 1)
        # 退避ファイルが残る間は再起動しても止まり続ける。
        with self.assertRaises(StateCorruptError):
            self.make_agent()
        # 運用者が確認して片付ければ再開できる。
        markers[0].unlink()
        self.make_agent()
        # 形が不正なJSON（operationsがdictでない）も破損として扱う。
        state_path.write_text('{"operations": []}', encoding='utf-8')
        with self.assertRaises(StateCorruptError):
            AgentState(state_dir)
        self.assertEqual(
            len(list(state_dir.glob('agent_state.json.corrupt-*'))), 1)

    def test_auth_failure_stops_polling_loop(self):
        calls = []

        def transport(method, path, payload):
            calls.append(path)
            raise urllib.error.HTTPError(
                'https://example.invalid' + path, 403, 'Forbidden',
                hdrs=None, fp=None)

        config = dict(self.config, poll_interval_seconds=0.01)
        agent = ClientAgent(config, transport=transport)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            agent.run_forever()  # 無限リトライせず終了する
        self.assertEqual(len(calls), 1)
        self.assertIn('認証失敗', stderr.getvalue())
        self.assertIn('pollingを停止', stderr.getvalue())

    def test_auth_failure_on_flush_unacked_stops_loop(self):
        calls = []

        def transport(method, path, payload):
            calls.append(path)
            raise AuthError('HTTP 403: agent authentication failed')

        config = dict(self.config, poll_interval_seconds=0.01)
        agent = ClientAgent(config, transport=transport)
        agent.state.record_started('op-1', 'job-1', 'read_files')
        agent.state.record_result(
            'op-1', {'operation': 'read_files', 'ok': True, 'data': {},
                     'error': None})
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            agent.run_forever()
        # 未確認結果の再送で認証失敗したらpollへ進まず停止する。
        self.assertEqual(calls, ['/api/v1/agent/jobs/job-1/result'])
        self.assertIn('認証失敗', stderr.getvalue())
        # 結果は未確認のまま残り、再実行はされない。
        self.assertEqual(len(agent.state.unacked_results()), 1)

    def test_transient_failure_keeps_backoff_and_recovers(self):
        calls = []
        holder = {}

        def transport(method, path, payload):
            calls.append(path)
            if len(calls) == 1:
                raise urllib.error.URLError('connection refused')
            holder['agent'].stop()
            return {'job': None}

        config = dict(self.config, poll_interval_seconds=0.01)
        agent = ClientAgent(config, transport=transport)
        holder['agent'] = agent
        agent.run_forever()  # 通信断では止まらず再試行して回復する
        self.assertEqual(len(calls), 2)

    def test_https_transport_maps_403_to_auth_error(self):
        agent = self.make_agent()
        original = client_agent.urllib.request.urlopen

        def failing_urlopen(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, 403, 'Forbidden', hdrs=None, fp=None)

        client_agent.urllib.request.urlopen = failing_urlopen
        try:
            with self.assertRaises(AuthError):
                agent._https_transport('POST', '/api/v1/agent/poll', {})
        finally:
            client_agent.urllib.request.urlopen = original

    def test_heartbeat_auth_failure_stops_agent(self):
        def transport(method, path, payload):
            raise urllib.error.HTTPError(
                'https://example.invalid' + path, 403, 'Forbidden',
                hdrs=None, fp=None)

        config = dict(self.config, heartbeat_interval_seconds=0.01)
        agent = ClientAgent(config, transport=transport)
        cancel = threading.Event()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            agent._heartbeat_loop(self.job(), cancel)
        self.assertTrue(agent._stop.is_set())
        self.assertTrue(cancel.is_set())
        self.assertIn('認証失敗', stderr.getvalue())


class RevokedResultAuthTest(unittest.TestCase):
    def test_token_only_auth_allows_revoked_result_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = AgentServer(Path(tmp) / 'agents.sqlite3')
            reg = server.register_agent('pc')
            job = server.submit_job(reg['agent_id'], 'probe', {})
            leased = server.next_job(reg['agent_id'])
            server.revoke_agent(reg['agent_id'])
            # 通常認証は失効で失敗、結果記録専用認証はトークン一致で通る。
            self.assertFalse(server.authenticate(reg['agent_id'], reg['token']))
            self.assertTrue(server.authenticate_token_only(
                reg['agent_id'], reg['token']))
            self.assertFalse(server.authenticate_token_only(
                reg['agent_id'], 'wrong-token'))
            done = server.report_result(
                reg['agent_id'], job['job_id'],
                {'operation': 'probe', 'ok': True, 'data': {}, 'error': None},
                lease_id=leased['lease_id'])
            self.assertEqual(done['status'], 'done')
            server.close()

    def test_list_jobs_sweeps_exhausted_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [1000.0]
            server = AgentServer(Path(tmp) / 'agents.sqlite3',
                                 lease_seconds=10, max_attempts=1,
                                 now_fn=lambda: now[0])
            reg = server.register_agent('pc')
            job = server.submit_job(reg['agent_id'], 'probe', {})
            server.next_job(reg['agent_id'])
            now[0] += 100  # lease期限切れ＋上限到達。pollなしでも参照で確定。
            listed = server.list_jobs(agent_id=reg['agent_id'])
            self.assertEqual(listed[0]['status'], 'failed')
            self.assertEqual(listed[0]['result']['error']['kind'], 'unknown')
            server.close()


if __name__ == '__main__':
    unittest.main()
