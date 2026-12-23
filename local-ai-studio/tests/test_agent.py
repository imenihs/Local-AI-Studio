"""C方式（クライアントエージェント）基盤のテスト。

サーバー側 studio/agent_server.py と対象PC側 agent/client_agent.py を対象とし、
登録・認証・失効、lease二重実行防止、冪等性、キャンセル、再起動復旧、
クライアント側のパス脱出・秘密ファイル・任意操作拒否を検証する。
クライアントの受付から結果送信まで（self-testを含む）は test_agent_client.py。
実サーバー・実ネットワークは使わない（transportは差し替え）。
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from studio.agent_server import AgentError, AgentServer
from agent import fixed_operations
from agent.client_agent import FixedOperations, MAX_LOG_BYTES, OpError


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

    def test_rename_agent_keeps_token_and_state(self):
        # 名前変更は表示名だけ。トークン認証・失効状態には影響しない。
        renamed = self.server.rename_agent(self.agent_id, 'my-pc')
        self.assertEqual(renamed['name'], 'my-pc')
        self.assertEqual(self.server.list_agents()[0]['name'], 'my-pc')
        self.assertTrue(self.server.authenticate(self.agent_id, self.token))
        with self.assertRaises(AgentError):
            self.server.rename_agent(self.agent_id, '  ')
        with self.assertRaises(AgentError):
            self.server.rename_agent('agent-unknown', 'x')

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


    def test_max_attempts_exhausted_failed_unknown_not_released(self):
        # 既定上限3回: lease期限切れを繰り返しても4回目は貸し出さない。
        job = self.server.submit_job(self.agent_id, 'probe')
        for attempt in (1, 2, 3):
            leased = self.server.next_job(self.agent_id)
            self.assertEqual(leased['job_id'], job['job_id'])
            self.assertEqual(leased['attempts'], attempt)
            self.clock.advance(61)  # lease期限切れ
        following = self.server.submit_job(self.agent_id, 'repo_state')
        # 上限到達ジョブは確定され、後続ジョブの貸出は妨げられない。
        leased = self.server.next_job(self.agent_id)
        self.assertEqual(leased['job_id'], following['job_id'])
        exhausted = self.server.get_job(job['job_id'])
        self.assertEqual(exhausted['status'], 'failed')
        self.assertEqual(exhausted['attempts'], 3)
        self.assertEqual(exhausted['result']['error']['kind'], 'unknown')
        self.assertIn('unknown', exhausted['result']['error']['message'])
        self.assertIsNone(exhausted['lease_id'])
        # 結果記録済みとして再貸出も再実行もされない。
        self.server.report_result(
            self.agent_id, following['job_id'],
            {'operation': 'repo_state', 'ok': True, 'data': {}, 'error': None},
            leased['lease_id'])
        self.clock.advance(3600)
        self.assertIsNone(self.server.next_job(self.agent_id))

    def test_max_attempts_custom_and_restart_recovery(self):
        with self.assertRaises(AgentError):
            AgentServer(self.db_path.parent / 'bad.sqlite3', max_attempts=0)
        db_path = self.db_path.parent / 'custom.sqlite3'
        server = AgentServer(db_path, lease_seconds=60, now_fn=self.clock,
                             max_attempts=1)
        reg = server.register_agent('custom-pc')
        job = server.submit_job(reg['agent_id'], 'probe')
        self.assertEqual(server.next_job(reg['agent_id'])['attempts'], 1)
        server.close()
        self.clock.advance(61)
        # 再起動復旧でも上限到達ジョブは pending に戻さず確定する。
        reopened = AgentServer(db_path, lease_seconds=60, now_fn=self.clock,
                               max_attempts=1)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.next_job(reg['agent_id']))
        exhausted = reopened.get_job(job['job_id'])
        self.assertEqual(exhausted['status'], 'failed')
        self.assertEqual(exhausted['result']['error']['kind'], 'unknown')

    def test_list_agents_online_and_stale_seconds(self):
        # 未接続エージェントは online=False、stale_seconds=None。
        listed = self.server.list_agents()[0]
        self.assertFalse(listed['online'])
        self.assertIsNone(listed['stale_seconds'])
        self.server.heartbeat(self.agent_id)
        listed = self.server.list_agents()[0]
        self.assertTrue(listed['online'])
        self.assertEqual(listed['stale_seconds'], 0)
        # 閾値は lease_seconds(60) の2倍=120秒。境界までは online。
        self.clock.advance(120)
        listed = self.server.list_agents()[0]
        self.assertTrue(listed['online'])
        self.assertEqual(listed['stale_seconds'], 120)
        self.clock.advance(1)  # heartbeat途絶
        listed = self.server.list_agents()[0]
        self.assertFalse(listed['online'])
        self.assertEqual(listed['stale_seconds'], 121)
        # 失効済みは直近にheartbeatしていても online にはしない。
        other = self.server.register_agent('revoked-pc')
        self.server.heartbeat(other['agent_id'])
        self.server.revoke_agent(other['agent_id'])
        listed = {a['agent_id']: a for a in self.server.list_agents()}
        self.assertFalse(listed[other['agent_id']]['online'])
        self.assertEqual(listed[other['agent_id']]['stale_seconds'], 0)

    def test_revoked_agent_can_only_report_leased_result(self):
        leased_job = self.server.submit_job(self.agent_id, 'probe')
        leased = self.server.next_job(self.agent_id)
        pending_job = self.server.submit_job(self.agent_id, 'repo_state')
        self.server.heartbeat(self.agent_id, leased_job['job_id'],
                              leased['lease_id'])
        self.clock.advance(10)
        self.server.revoke_agent(self.agent_id)
        # 新規貸出・投入・heartbeat・running報告は従来どおり拒否。
        with self.assertRaises(AgentError):
            self.server.next_job(self.agent_id)
        with self.assertRaises(AgentError):
            self.server.submit_job(self.agent_id, 'probe')
        with self.assertRaises(AgentError):
            self.server.heartbeat(self.agent_id)
        with self.assertRaises(AgentError):
            self.server.mark_running(self.agent_id, leased_job['job_id'],
                                     leased['lease_id'])
        # 未lease（失効でcancelled）ジョブへの結果報告も拒否。
        with self.assertRaises(AgentError):
            self.server.report_result(
                self.agent_id, pending_job['job_id'],
                {'operation': 'repo_state', 'ok': True, 'data': {},
                 'error': None})
        self.assertEqual(self.server.get_job(pending_job['job_id'])['status'],
                         'cancelled')
        # 既にlease済みジョブの結果だけは記録でき、終端化する。
        reported = self.server.report_result(
            self.agent_id, leased_job['job_id'],
            {'operation': 'probe', 'ok': True, 'data': {'os': 'Linux'},
             'error': None}, leased['lease_id'])
        self.assertEqual(reported['status'], 'done')
        self.assertFalse(reported['duplicate'])
        self.assertEqual(self.server.get_result(
            leased_job['operation_id'])['data']['os'], 'Linux')
        # 再報告は冪等に既存結果を返す。
        dup = self.server.report_result(
            self.agent_id, leased_job['job_id'],
            {'operation': 'probe', 'ok': False, 'data': {},
             'error': {'kind': 'execution_failed', 'message': 'x'}})
        self.assertTrue(dup['duplicate'])
        self.assertEqual(dup['status'], 'done')
        # 失効後の結果記録は生存確認として扱わない（staleは進んだまま）。
        listed = self.server.list_agents()[0]
        self.assertFalse(listed['online'])
        self.assertEqual(listed['stale_seconds'], 10)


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

    def test_list_cursor_page_search_and_diff_offset(self):
        # 一覧カーソル・ページ読み・全文検索・差分offsetが
        # SSH側と同等に続きを取得できることを確認する。
        for i in range(5):
            (self.root / ('f%d.py' % i)).write_text(
                'needle %d\n' % i, encoding='utf-8')
        page1 = self.ops.execute(
            'list_files', {'workspace': 'proj', 'limit': 3})
        self.assertTrue(page1['ok'], page1)
        self.assertEqual(len(page1['data']['files']), 3)
        self.assertIsNotNone(page1['data']['next_cursor'])
        page2 = self.ops.execute(
            'list_files', {'workspace': 'proj', 'limit': 3,
                           'cursor': page1['data']['next_cursor']})
        self.assertTrue(page2['ok'], page2)
        all_files = page1['data']['files'] + page2['data']['files']
        self.assertEqual(len(all_files), len(set(all_files)))
        self.assertEqual(page1['data']['total'], 7)
        page3 = self.ops.execute(
            'list_files', {'workspace': 'proj', 'limit': 3,
                           'cursor': page2['data']['next_cursor']})
        self.assertEqual(len(page3['data']['files']), 1)
        self.assertIsNone(page3['data']['next_cursor'])
        chunk = self.ops.execute(
            'read_file_page', {'workspace': 'proj', 'path': 'f0.py',
                               'offset_bytes': 0, 'limit_bytes': 4})
        self.assertTrue(chunk['ok'], chunk)
        self.assertEqual(chunk['data']['next_offset'], 4)
        rest = self.ops.execute(
            'read_file_page', {'workspace': 'proj', 'path': 'f0.py',
                               'offset_bytes': chunk['data']['next_offset']})
        self.assertIn('le 0', rest['data']['text'])
        self.assertEqual(chunk['data']['sha256'], rest['data']['sha256'])
        found = self.ops.execute(
            'search_text', {'workspace': 'proj', 'terms': ['needle'],
                            'max_hits': 2})
        self.assertTrue(found['ok'], found)
        self.assertEqual(len(found['data']['hits']), 2)
        self.assertEqual(found['data']['total_hits'], 5)
        more = self.ops.execute(
            'search_text', {'workspace': 'proj', 'terms': ['needle'],
                            'max_hits': 2,
                            'cursor': found['data']['next_cursor']})
        self.assertEqual(len(more['data']['hits']), 2)
        secret = self.ops.execute(
            'read_file_page', {'workspace': 'proj', 'path': '.env'})
        self.assertFalse(secret['ok'])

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

    def test_collect_diff_japanese_filenames(self):
        # 日本語ファイル名は非-z形式だと8進エスケープされ実パスと
        # 一致しなかった。-z 解析でそのまま返ることを確認する。
        (self.root / '日本語.py').write_text('print(1)\n', encoding='utf-8')
        git(self.root, 'add', '日本語.py')
        git(self.root, 'commit', '-qm', 'add japanese file')
        head = git(self.root, 'rev-parse', 'HEAD').strip()
        created = self.ops.execute(
            'create_worktree',
            {'workspace': 'proj', 'worktree_id': 'job-ja', 'base_sha': head})
        self.assertTrue(created['ok'], created)
        worktree = next(Path(self.config['worktree_root']).glob('*/job-ja'))
        (worktree / '日本語.py').write_text('print(2)\n', encoding='utf-8')
        (worktree / '新規ファイル.py').write_text('print(3)\n',
                                                   encoding='utf-8')
        git(worktree, 'mv', 'a.py', '改名.py')
        diff = self.ops.execute('collect_diff', {'worktree_id': 'job-ja'})
        self.assertTrue(diff['ok'], diff)
        changed = {c['path']: c for c in diff['data']['changed']}
        self.assertIn('日本語.py', changed)
        self.assertIn('新規ファイル.py', changed)
        self.assertIn('改名.py', changed)
        self.assertEqual(changed['改名.py'].get('orig_path'), 'a.py')
        for path in changed:
            self.assertNotIn('\\3', path)  # 8進エスケープが残っていない
        self.assertIn('print(2)', diff['data']['diff'])
        self.ops.execute('remove_worktree',
                         {'worktree_id': 'job-ja', 'force': True})

    def test_read_files_total_budget(self):
        # 200KB×11件は個別上限内でも結果上限2MiBを超える。
        # 合計予算で有界なエラーとして拒否されることを確認する。
        names = []
        for i in range(11):
            name = f'big{i}.py'
            (self.root / name).write_text('x' * (200 * 1024),
                                          encoding='utf-8')
            names.append(name)
        result = self.ops.execute(
            'read_files', {'workspace': 'proj', 'files': names})
        self.assertFalse(result['ok'], result.get('error'))
        self.assertEqual(result['error']['kind'], 'rejected')
        self.assertIn('total size exceeds budget',
                      result['error']['message'])
        self.assertLess(len(result['error']['message']), 500)
        # 予算内なら通り、結果JSONは上限2MiB未満に収まる。
        result = self.ops.execute(
            'read_files', {'workspace': 'proj', 'files': names[:8]})
        self.assertTrue(result['ok'], result.get('error'))
        encoded = json.dumps(result, ensure_ascii=False).encode('utf-8')
        self.assertLess(len(encoded), 2 * 1024 * 1024)
        self.assertLessEqual(result['data']['total_bytes'],
                             result['data']['total_budget_bytes'])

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


    def test_apply_files_blind_overwrite_rejected(self):
        created = self.ops.execute(
            'create_worktree',
            {'workspace': 'proj', 'worktree_id': 'job-blind',
             'base_sha': self.head})
        self.assertTrue(created['ok'], created)
        worktree = self.base / 'worktrees' / 'proj' / 'job-blind'
        # expected_sha256 / must_not_exist のどちらも無い盲目上書きは拒否。
        for files in ([{'path': 'a.py', 'content': 'print(9)\n'}],
                      [{'path': 'b.py', 'content': 'print(9)\n'}],
                      [{'path': 'a.py', 'content': 'print(9)\n',
                        'expected_sha256': 'not-a-hash'}],
                      [{'path': 'a.py', 'content': 'print(9)\n',
                        'expected_sha256': '0' * 64, 'must_not_exist': True}]):
            result = self.ops.execute(
                'apply_files', {'worktree_id': 'job-blind', 'files': files})
            self.assertFalse(result['ok'], files)
            self.assertEqual(result['error']['kind'], 'rejected', files)
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(1)\n')
        self.assertFalse((worktree / 'b.py').exists())
        self.ops.execute('remove_worktree',
                         {'worktree_id': 'job-blind', 'force': True})

    def test_apply_files_partial_failure_rolls_back(self):
        created = self.ops.execute(
            'create_worktree',
            {'workspace': 'proj', 'worktree_id': 'job-rollback',
             'base_sha': self.head})
        self.assertTrue(created['ok'], created)
        worktree = self.base / 'worktrees' / 'proj' / 'job-rollback'
        base_hash = hashlib.sha256(b'print(1)\n').hexdigest()
        # 機能分割後は fixed_operations 側の参照を差し替える。
        original_write = fixed_operations._atomic_write

        def failing_write(path, data, mode=None):
            # 3件目で失敗させ、1・2件目の部分適用が残らないことを見る。
            if Path(path).name == 'd.py':
                raise OSError('simulated write failure')
            return original_write(path, data, mode=mode)

        fixed_operations._atomic_write = failing_write
        try:
            result = self.ops.execute('apply_files', {
                'worktree_id': 'job-rollback',
                'files': [
                    {'path': 'a.py', 'content': 'print(2)\n',
                     'expected_sha256': base_hash},
                    {'path': 'newdir/b.py', 'content': 'print(3)\n',
                     'must_not_exist': True},
                    {'path': 'd.py', 'content': 'print(4)\n',
                     'must_not_exist': True}]})
        finally:
            fixed_operations._atomic_write = original_write
        self.assertFalse(result['ok'], result)
        # 既存ファイルは適用前内容へ復元、新規ファイル/フォルダは削除。
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(1)\n')
        self.assertFalse((worktree / 'newdir' / 'b.py').exists())
        self.assertFalse((worktree / 'newdir').exists())
        self.assertFalse((worktree / 'd.py').exists())
        self.ops.execute('remove_worktree',
                         {'worktree_id': 'job-rollback', 'force': True})

    def test_create_worktree_requires_full_base_sha(self):
        # 省略時のHEAD暗黙採用と短縮SHAはどちらも拒否する。
        for args in ({'workspace': 'proj', 'worktree_id': 'job-nobase'},
                     {'workspace': 'proj', 'worktree_id': 'job-short',
                      'base_sha': self.head[:7]},
                     {'workspace': 'proj', 'worktree_id': 'job-empty',
                      'base_sha': ''},
                     {'workspace': 'proj', 'worktree_id': 'job-type',
                      'base_sha': 12345}):
            result = self.ops.execute('create_worktree', args)
            self.assertFalse(result['ok'], args)
            self.assertEqual(result['error']['kind'], 'rejected', args)
            dest = (self.base / 'worktrees' / 'proj' / args['worktree_id'])
            self.assertFalse(dest.exists(), args)
        self.assertEqual(self.ops._load_registry(), {})

    def test_create_worktree_partial_dest_cleaned_on_failure(self):
        original_git = self.ops._git

        def failing_git(root, *git_args, **kwargs):
            if git_args[:2] == ('worktree', 'add'):
                # git worktree add が途中で落ち、部分destが残った状態を再現。
                dest = Path(git_args[3])
                dest.mkdir(parents=True)
                (dest / 'partial.txt').write_text('partial\n',
                                                  encoding='utf-8')
                raise OpError('execution_failed', 'simulated git failure')
            return original_git(root, *git_args, **kwargs)

        self.ops._git = failing_git
        try:
            result = self.ops.execute(
                'create_worktree',
                {'workspace': 'proj', 'worktree_id': 'job-partial',
                 'base_sha': self.head})
        finally:
            del self.ops.__dict__['_git']
        self.assertFalse(result['ok'], result)
        dest = self.base / 'worktrees' / 'proj' / 'job-partial'
        self.assertFalse(dest.exists())  # 部分destが掃除されている
        self.assertEqual(self.ops._load_registry(), {})

    def test_run_checks_output_is_bounded(self):
        self.config['test_profiles']['loud'] = {
            'argv': [sys.executable, '-c',
                     "import sys; sys.stdout.write('x' * 200000 + 'TAIL');"
                     ' sys.stdout.flush()'],
            'timeout_seconds': 30}
        self.ops.execute('create_worktree',
                         {'workspace': 'proj', 'worktree_id': 'job-loud',
                          'base_sha': self.head})
        result = self.ops.execute('run_checks',
                                  {'worktree_id': 'job-loud',
                                   'profile': 'loud'})
        self.assertTrue(result['ok'], result)
        self.assertLessEqual(len(result['data']['log_excerpt']), 32 * 1024)
        self.assertTrue(result['data']['log_excerpt'].endswith('TAIL'))
        self.assertTrue(result['data']['log_truncated'])
        # 保持量自体も上限付き（全量保持しない）。
        sink = {'tail': bytearray(), 'total': 0}
        FixedOperations._drain_output(io.BytesIO(b'x' * 200000), sink)
        self.assertEqual(sink['total'], 200000)
        self.assertLessEqual(len(sink['tail']), MAX_LOG_BYTES)
        self.ops.execute('remove_worktree',
                         {'worktree_id': 'job-loud', 'force': True})

    @unittest.skipUnless(os.name == 'posix', 'process group is POSIX only')
    def test_run_checks_stop_kills_process_group(self):
        # 子プロセスがSIGTERMを無視しても、猶予後にSIGKILLで残らない。
        child_code = ('import os, pathlib, signal, time;'
                      ' signal.signal(signal.SIGTERM, signal.SIG_IGN);'
                      " pathlib.Path('child.pid').write_text(str(os.getpid()));"
                      ' time.sleep(30)')
        parent_code = ('import subprocess, sys, time;'
                       ' subprocess.Popen([sys.executable, "-c", %r]);'
                       ' time.sleep(30)' % child_code)
        self.config['test_profiles']['spawn'] = {
            'argv': [sys.executable, '-c', parent_code],
            'timeout_seconds': 30}
        self.ops.execute('create_worktree',
                         {'workspace': 'proj', 'worktree_id': 'job-spawn',
                          'base_sha': self.head})
        cancel = threading.Event()
        results = []
        thread = threading.Thread(target=lambda: results.append(
            self.ops.execute('run_checks',
                             {'worktree_id': 'job-spawn', 'profile': 'spawn'},
                             cancel_event=cancel)))
        started = time.monotonic()
        thread.start()
        pid_file = (self.base / 'worktrees' / 'proj' / 'job-spawn'
                    / 'child.pid')
        child_pid = None
        for _ in range(100):
            if pid_file.is_file():
                child_pid = int(pid_file.read_text(encoding='utf-8'))
                break
            time.sleep(0.05)
        self.assertIsNotNone(child_pid)
        cancel.set()
        thread.join(timeout=15)
        self.assertFalse(thread.is_alive())
        # SIGTERM無視のため猶予（3秒）経過後にSIGKILLされている。
        self.assertGreaterEqual(time.monotonic() - started, 2.5)
        self.assertFalse(results[0]['ok'])
        self.assertEqual(results[0]['error']['kind'], 'cancelled')
        alive = True
        for _ in range(100):
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            stat = Path('/proc/%d/stat' % child_pid)
            try:
                state = stat.read_text().split()[2]
            except (OSError, IndexError):
                alive = False  # /proc が消えた＝終了済み
                break
            if state == 'Z':
                alive = False  # ゾンビは実行中ではない
                break
            time.sleep(0.05)
        self.assertFalse(alive, 'child process survived group stop')
        self.ops.execute('remove_worktree',
                         {'worktree_id': 'job-spawn', 'force': True})

    def test_corrupt_registry_quarantined_and_explicit(self):
        state_dir = self.base / 'state'
        state_dir.mkdir(parents=True, exist_ok=True)
        registry_path = state_dir / 'worktrees.json'
        registry_path.write_text('{broken', encoding='utf-8')
        result = self.ops.execute(
            'create_worktree',
            {'workspace': 'proj', 'worktree_id': 'job-corrupt',
             'base_sha': self.head})
        # 空として黙って進まず、明示エラーになる。
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['error']['kind'], 'unknown')
        self.assertFalse(registry_path.exists())
        markers = list(state_dir.glob('worktrees.json.corrupt-*'))
        self.assertEqual(len(markers), 1)
        self.assertFalse(
            (self.base / 'worktrees' / 'proj' / 'job-corrupt').exists())
        # 退避ファイルが残る間は起動（構築）も止まる。
        with self.assertRaises(OpError):
            FixedOperations(self.config)
        # 運用者が確認して退避ファイルを片付ければ再開できる。
        markers[0].unlink()
        FixedOperations(self.config)


if __name__ == '__main__':
    unittest.main()
