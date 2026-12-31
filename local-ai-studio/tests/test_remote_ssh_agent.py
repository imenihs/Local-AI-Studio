"""A方式（SSH）: 対象PC側スクリプトをローカルで実際に走らせる検証。"""
import hashlib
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

# 関連テストの選択は import を見る。実際に走らせるのは load_agent 経由の
# studio.remote_agent なので、そちらの変更でもこのテストが選ばれるようにする。
import studio.remote_agent  # noqa: F401
from studio.remote_ops import (
    AuditLog, ErrorKind, FilePayload, OpRequest, OpStatus, Operation)
from studio.ssh_executor import SshExecutor, SshTargetConfig, TransportResult
from tests.test_remote_ssh import (
    KEY_PATH, OTHER_SHA, PYTHON_EXE, SECRET, load_agent)


@unittest.skipUnless(os.name == 'posix', 'POSIX SSH target integration: must run separately on Linux; not verified on Windows')
@unittest.skipUnless(shutil.which('git'), 'git not installed')
class RemoteAgentEndToEndTest(unittest.TestCase):
    """エージェントスクリプトをローカル実走行させる統合テスト。

    transportがsshの代わりに `python3 -` へstdinを渡すことで、
    対象PC側の固定操作・worktree隔離・既存ツリー不変を実際に検証する。
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'project'
        self.root.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Tester')
        self.git('config', 'user.email', 'tester@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        (self.root / 'AGENTS.md').write_text('規約: テストを書くこと\n',
                                             encoding='utf-8')
        (self.root / 'a.py').write_text('print(1)\n', encoding='utf-8')
        (self.root / '.env').write_text('TOKEN=' + SECRET + '\n',
                                        encoding='utf-8')
        # apply途中失敗の再現用: 'sub' はディレクトリではなくファイル。
        (self.root / 'sub').write_text('not a directory\n', encoding='utf-8')
        self.git('add', 'AGENTS.md', 'a.py', 'sub')
        self.git('commit', '-qm', 'init')
        # 既存作業ツリーに未コミット変更を置き、不変であることを見る。
        (self.root / 'a.py').write_text('print("dirty")\n', encoding='utf-8')
        self.head = self.git('rev-parse', 'HEAD').strip()

        def local_transport(argv, stdin_bytes, timeout):
            proc = subprocess.run([sys.executable, '-'], input=stdin_bytes,
                                  capture_output=True, timeout=timeout)
            return TransportResult(proc.returncode, proc.stdout, proc.stderr)

        config = SshTargetConfig(
            name='local-test', host='127.0.0.1', user='tester',
            key_path=KEY_PATH, remote_root=str(self.root),
            worktree_root=str(self.base / 'worktrees'), allowed=True,
            test_profiles={
                'py-compile': {
                    'commands': [[PYTHON_EXE, '-m', 'py_compile', 'a.py']],
                    'timeout_seconds': 60},
                'sleep': {
                    'commands': [[PYTHON_EXE, '-c',
                                  'import time; time.sleep(30)']],
                    'timeout_seconds': 60},
                'term-ignore': {
                    'commands': [[PYTHON_EXE, '-c',
                                  'import pathlib, signal, time; '
                                  'signal.signal(signal.SIGTERM, '
                                  'signal.SIG_IGN); '
                                  "pathlib.Path('ready.txt')"
                                  ".write_text('x'); time.sleep(30)"]],
                    'timeout_seconds': 60}})
        self.config = config
        self.local_transport = local_transport
        self.executor = SshExecutor(config, transport=local_transport,
                                    audit=AuditLog())

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), *args],
                              capture_output=True, text=True,
                              check=True).stdout

    def test_full_flow_keeps_existing_tree_untouched(self):
        ex = self.executor
        self.assertTrue(ex.probe().succeeded)
        state = ex.repo_state(job_id='job1')
        self.assertTrue(state.succeeded)
        self.assertEqual(state.target_sha, self.head)
        self.assertTrue(state.data['dirty'])

        instructions = ex.read_instructions(['a.py'], job_id='job1')
        self.assertTrue(instructions.succeeded)
        self.assertEqual([f['path'] for f in instructions.data['files']],
                         ['AGENTS.md'])

        read = ex.read_files(['a.py', 'new.py'], job_id='job1')
        self.assertTrue(read.succeeded)
        by_path = {f['path']: f for f in read.data['files']}
        self.assertEqual(by_path['a.py']['content'], 'print("dirty")\n')
        self.assertFalse(by_path['new.py']['exists'])

        created = ex.create_worktree('job1')
        self.assertTrue(created.succeeded, created.error_message)
        worktree = self.base / 'worktrees' / 'job1'
        # worktreeは基準SHAの内容（未コミット変更を含まない）。
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(1)\n')

        before = hashlib.sha256(b'print(1)\n').hexdigest()
        applied = ex.apply_files('job1', [FilePayload(
            path='a.py', content='print(2)\n', expected_sha256=before)])
        self.assertTrue(applied.succeeded, applied.error_message)
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(2)\n')
        # 既存作業ツリーは一切変わっていない。
        self.assertEqual((self.root / 'a.py').read_text(encoding='utf-8'),
                         'print("dirty")\n')
        self.assertEqual(self.git('rev-parse', 'HEAD').strip(), self.head)

        checks = ex.run_checks('job1', 'py-compile')
        self.assertTrue(checks.succeeded, checks.log)

        diff = ex.collect_diff('job1')
        self.assertTrue(diff.succeeded)
        self.assertIn('a.py', diff.data['changed_files'])
        self.assertIn('print(2)', diff.data['diff'])
        self.assertNotIn(SECRET, json.dumps(diff.to_dict()))

        removed = ex.remove_worktree('job1')
        self.assertTrue(removed.succeeded)
        self.assertFalse(worktree.exists())
        # 二度目の破棄は未実施であり、成功とは言わない。
        again = ex.remove_worktree('job1')
        self.assertEqual(again.status, OpStatus.NOT_EXECUTED)
        self.assertFalse(again.succeeded)

    def test_read_file_page_and_search_text(self):
        # T-14: ページ取得は続き位置と全文SHA互換、検索は一致位置と
        # カーソル継続で全件回収できること。
        ex = self.executor
        (self.root / 'big.py').write_text(
            ''.join('line%d target_word' % i + chr(10) for i in range(200)),
            encoding='utf-8')
        page1 = ex.read_file_page('big.py', offset_bytes=0, limit_bytes=500)
        self.assertTrue(page1.succeeded, page1.error_message)
        self.assertFalse(page1.data['eof'])
        self.assertIsNotNone(page1.data['next_offset'])
        full_sha = hashlib.sha256(
            (self.root / 'big.py').read_bytes()).hexdigest()
        self.assertEqual(page1.data['sha256'], full_sha)
        page2 = ex.read_file_page(
            'big.py', offset_bytes=page1.data['next_offset'],
            limit_bytes=100000 if False else 65536)
        # 途中から読んでも、実際の行番号が分かる（§115）。
        self.assertEqual(page1.data['start_line'], 1)
        self.assertEqual(page2.data['start_line'],
                         1 + page1.data['content'].count(chr(10)))
        self.assertTrue(page2.data['eof'])
        self.assertIsNone(page2.data['next_offset'])
        found = ex.search_text(['target_word'], max_hits=10)
        self.assertTrue(found.succeeded, found.error_message)
        self.assertEqual(len(found.data['matches']), 10)
        self.assertTrue(found.data['truncated'])
        self.assertIsNotNone(found.data['next_cursor'])
        self.assertEqual(found.data['matches'][0]['line'], 1)
        rest = ex.search_text(['target_word'], max_hits=50,
                              cursor=found.data['next_cursor'])
        self.assertEqual(rest.data['matches'][0]['line'], 11)
        self.assertEqual(rest.data['total_matches'], 200)
        # 見つけた行の頭から、ページ読みを始められる。
        hit = rest.data['matches'][0]
        page = ex.read_file_page('big.py', offset_bytes=hit['byte_offset'],
                                 limit_bytes=100)
        self.assertEqual(page.data['start_line'], hit['line'])
        self.assertTrue(page.data['content'].startswith('line10 '))
        # 型拒否: bool を int として渡さない。
        with self.assertRaises(Exception):
            OpRequest(Operation.READ_FILE_PAGE,
                      params={'path': 'big.py', 'offset_bytes': True}).validate()

    def test_search_pages_cover_every_file_once(self):
        # 下のフォルダーと、同じ階層のファイルの順が違っても、続きで飛ばさない。
        for rel in ('zz.py', 'src/z.py', 'src/deep/a.py', 'src/deep/b.py'):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('second first\nfirst\nsecond\n')
        want = {(rel, line) for line in (1, 2, 3) for rel in (
            'zz.py', 'src/z.py', 'src/deep/a.py', 'src/deep/b.py')}
        seen, cursor = [], None
        for _ in range(20):
            page = self.executor.search_text(
                ['first', 'second'], max_hits=3, cursor=cursor)
            self.assertTrue(page.succeeded, page.error_message)
            seen += [(m['path'], m['line']) for m in page.data['matches']]
            cursor = page.data['next_cursor']
            if cursor is None:
                break
        self.assertEqual(set(seen), want)
        self.assertEqual(len(seen), len(want))

    def test_agent_refuses_secrets_escape_and_unknown_ops(self):
        ex = self.executor
        ex.repo_state(job_id='job1')
        # クライアント側で既に拒否される。
        self.assertEqual(ex.read_files(['.env']).status, OpStatus.REFUSED)
        # クライアントを迂回して直接エージェントへ送っても拒否される。
        for request in (
                OpRequest(Operation.READ_FILES, params={'paths': ['a.py']}),
                ):
            lines = ex.build_stdin(request).decode('utf-8').splitlines(True)
            # REQUEST_JSON行だけを改変する（設定内のa.pyと取り違えない）。
            lines[1] = lines[1].replace('"a.py"', '".env"', 1)
            tampered = ''.join(lines)
            proc = subprocess.run([sys.executable, '-'],
                                  input=tampered.encode(),
                                  capture_output=True, timeout=30)
            body = json.loads(proc.stdout.decode().strip().splitlines()[-1])
            self.assertEqual(body['status'], 'refused')
            self.assertNotIn(SECRET, proc.stdout.decode())

    def test_apply_hash_mismatch_and_cancel_not_executed(self):
        ex = self.executor
        ex.repo_state(job_id='job1')
        self.assertTrue(ex.create_worktree('job1').succeeded)
        applied = ex.apply_files('job1', [FilePayload(
            path='a.py', content='print(9)\n',
            expected_sha256='0' * 64)])
        self.assertEqual(applied.status, OpStatus.REFUSED)
        self.assertEqual(applied.error_kind, ErrorKind.BASE_MISMATCH)
        worktree = self.base / 'worktrees' / 'job1'
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(1)\n')
        cancelled = ex.cancel_checks('job1')
        self.assertEqual(cancelled.status, OpStatus.NOT_EXECUTED)
        self.assertFalse(cancelled.succeeded)
        # 未定義プロファイルは成功扱いにしない。
        checks = ex.run_checks('job1', 'no-such-profile')
        self.assertFalse(checks.succeeded)


    # --- 異常系（監査指摘） ---------------------------------------------
    def wait_for(self, predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return predicate()

    def start_checks(self, profile, job_id='job1'):
        results = {}
        thread = threading.Thread(
            target=lambda: results.__setitem__(
                'result', self.executor.run_checks(job_id, profile)))
        thread.start()
        pid_file = self.base / 'worktrees' / ('.las-check-%s.json' % job_id)
        self.assertTrue(self.wait_for(pid_file.is_file),
                        'check pid file did not appear')
        pid = json.loads(pid_file.read_text(encoding='utf-8'))['pid']
        return thread, results, pid

    def assert_pid_dead(self, pid):
        def dead():
            if os.name == 'nt':  # Windowsにはシグナル0の生存確認が無い
                import ctypes
                kernel32 = ctypes.windll.kernel32
                handle = kernel32.OpenProcess(0x1000, False, pid)
                if not handle:
                    return True
                try:
                    code = ctypes.c_ulong(0)
                    kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                    return code.value != 259  # STILL_ACTIVE
                finally:
                    kernel32.CloseHandle(handle)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
            try:  # ゾンビは死亡扱い
                raw = Path('/proc/%d/stat' % pid).read_bytes()
                return raw[raw.rindex(b')') + 2:].split()[0] == b'Z'
            except (OSError, ValueError, IndexError):
                return False
        self.assertTrue(self.wait_for(dead, timeout=5),
                        'pid %d still alive' % pid)

    def second_executor(self):
        return SshExecutor(self.config, transport=self.local_transport,
                           audit=AuditLog())

    def test_apply_mid_write_failure_rolls_back(self):
        ex = self.executor
        ex.repo_state(job_id='job1')
        self.assertTrue(ex.create_worktree('job1').succeeded)
        worktree = self.base / 'worktrees' / 'job1'
        before = hashlib.sha256(b'print(1)\n').hexdigest()
        # 1件目適用後に2件目（親がファイル）で失敗 → 1件目も戻る。
        applied = ex.apply_files('job1', [
            FilePayload(path='a.py', content='print(2)\n',
                        expected_sha256=before),
            FilePayload(path='sub/b.py', content='x\n', expect_absent=True)])
        self.assertFalse(applied.succeeded)
        self.assertEqual(applied.error_kind, ErrorKind.REMOTE_ERROR)
        self.assertIn('rolled back', applied.error_message)
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(1)\n')
        # 新規作成分も失敗時に削除される。
        applied = ex.apply_files('job1', [
            FilePayload(path='new.py', content='x\n', expect_absent=True),
            FilePayload(path='sub/b.py', content='x\n', expect_absent=True)])
        self.assertFalse(applied.succeeded)
        self.assertFalse((worktree / 'new.py').exists())

    def test_create_worktree_failure_cleans_partial_and_retries(self):
        namespace, agent = load_agent({
            'remote_root': str(self.root),
            'worktree_root': str(self.base / 'worktrees'),
            'test_profiles': {}})
        # 存在しないSHAでは失敗し、部分的なdestを残さない。
        with self.assertRaises(namespace['Refused']):
            agent.op_create_worktree({'job_id': 'job2',
                                      'base_sha': OTHER_SHA})
        self.assertFalse((self.base / 'worktrees' / 'job2').exists())
        # destを作ってから失敗するケースも掃除され、再試行できる。
        real_git = agent.git

        def fake_git(root, *args, **kwargs):
            if args[:2] == ('worktree', 'add'):
                dest = Path(args[3])
                dest.mkdir(parents=True)
                (dest / 'partial.txt').write_text('x', encoding='utf-8')
                return 1, '', 'boom'
            return 0, '', ''

        agent.git = fake_git
        with self.assertRaises(namespace['Refused']):
            agent.op_create_worktree({'job_id': 'job3',
                                      'base_sha': self.head})
        self.assertFalse((self.base / 'worktrees' / 'job3').exists())
        agent.git = real_git
        created = agent.op_create_worktree({'job_id': 'job3',
                                            'base_sha': self.head})
        self.assertEqual(created['status'], 'succeeded')

    def test_run_checks_double_execution_refused_and_cancel_stops(self):
        ex = self.executor
        ex.repo_state(job_id='job1')
        self.assertTrue(ex.create_worktree('job1').succeeded)
        thread, results, pid = self.start_checks('sleep')
        # 同一jobの二重実行はロックファイルで即拒否される。
        second = self.second_executor().run_checks('job1', 'py-compile')
        self.assertEqual(second.status, OpStatus.REFUSED)
        self.assertIn('already running', second.error_message)
        # 実行中でも cancel_checks は送れて、消滅確認後に成功する。
        cancelled = ex.cancel_checks('job1')
        self.assertTrue(cancelled.succeeded, cancelled.error_message)
        self.assert_pid_dead(pid)
        thread.join(10)
        self.assertFalse(results['result'].succeeded)
        lock = self.base / 'worktrees' / '.las-check-job1.lock'
        self.assertTrue(self.wait_for(lambda: not lock.exists()))

    def test_cancel_term_ignoring_checks_escalates_to_kill(self):
        ex = self.executor
        ex.repo_state(job_id='job1')
        self.assertTrue(ex.create_worktree('job1').succeeded)
        thread, results, pid = self.start_checks('term-ignore')
        ready = self.base / 'worktrees' / 'job1' / 'ready.txt'
        self.assertTrue(self.wait_for(ready.is_file))
        began = time.monotonic()
        cancelled = ex.cancel_checks('job1')
        elapsed = time.monotonic() - began
        # TERM無視でも猶予後にKILLされ、無限には待たない。
        self.assertTrue(cancelled.succeeded, cancelled.error_message)
        self.assertGreaterEqual(elapsed, 1.5)
        self.assertLess(elapsed, 10)
        self.assert_pid_dead(pid)
        thread.join(10)
        self.assertFalse(results['result'].succeeded)

    def test_stale_lock_cleaned_and_live_lock_refused(self):
        ex = self.executor
        ex.repo_state(job_id='job1')
        self.assertTrue(ex.create_worktree('job1').succeeded)
        lock = self.base / 'worktrees' / '.las-check-job1.lock'
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        lock.write_text(json.dumps({'pid': dead.pid}), encoding='utf-8')
        # 所有者が消えた stale ロックは掃除されて実行できる。
        self.assertTrue(ex.run_checks('job1', 'py-compile').succeeded)
        self.assertFalse(lock.exists())
        # 生きている所有者のロックは拒否する。
        lock.write_text(json.dumps({'pid': os.getpid()}), encoding='utf-8')
        refused = ex.run_checks('job1', 'py-compile')
        self.assertEqual(refused.status, OpStatus.REFUSED)
        lock.unlink()
        self.assertTrue(ex.run_checks('job1', 'py-compile').succeeded)

    def test_cancel_stale_pid_file_is_not_executed(self):
        ex = self.executor
        ex.repo_state(job_id='job1')
        self.assertTrue(ex.create_worktree('job1').succeeded)
        pid_file = self.base / 'worktrees' / '.las-check-job1.json'
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        pid_file.write_text(json.dumps({'pid': dead.pid}), encoding='utf-8')
        cancelled = ex.cancel_checks('job1')
        self.assertEqual(cancelled.status, OpStatus.NOT_EXECUTED)
        self.assertFalse(cancelled.succeeded)
        self.assertFalse(pid_file.exists())

    def test_remove_worktree_stops_running_checks(self):
        ex = self.executor
        ex.repo_state(job_id='job1')
        self.assertTrue(ex.create_worktree('job1').succeeded)
        thread, results, pid = self.start_checks('sleep')
        removed = self.second_executor().remove_worktree('job1')
        self.assertTrue(removed.succeeded, removed.error_message)
        self.assert_pid_dead(pid)
        self.assertFalse((self.base / 'worktrees' / 'job1').exists())
        thread.join(10)
        self.assertFalse(results['result'].succeeded)

    def test_unconfirmed_stop_is_failed_and_keeps_worktree(self):
        namespace, agent = load_agent({
            'remote_root': str(self.root),
            'worktree_root': str(self.base / 'worktrees'),
            'test_profiles': {}})
        (self.base / 'worktrees' / 'job1').mkdir(parents=True)
        proc = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(30)'],
            start_new_session=True)
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        pid_file = self.base / 'worktrees' / '.las-check-job1.json'
        pid_file.write_text(json.dumps({'pid': proc.pid}), encoding='utf-8')
        agent._kill_group = lambda pid: False  # 止まらない状況を再現
        cancelled = agent.op_cancel_checks({'job_id': 'job1'})
        self.assertEqual(cancelled['status'], 'failed')
        self.assertTrue(pid_file.exists())  # 再試行できるよう残す
        with self.assertRaises(namespace['Refused']):
            agent.op_remove_worktree({'job_id': 'job1'})
        self.assertTrue((self.base / 'worktrees' / 'job1').exists())

    def test_terminate_proc_escalates_past_term_ignore(self):
        namespace, agent = load_agent({
            'remote_root': str(self.root),
            'worktree_root': str(self.base / 'worktrees'),
            'test_profiles': {}})
        namespace['TERM_GRACE_SECONDS'] = 0.5
        namespace['KILL_GRACE_SECONDS'] = 0.5
        ready = self.base / 'ready.txt'
        proc = subprocess.Popen(
            [sys.executable, '-c',
             'import pathlib, signal, time; '
             'signal.signal(signal.SIGTERM, signal.SIG_IGN); '
             'pathlib.Path(%r).write_text("x"); time.sleep(30)'
             % str(ready)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertTrue(self.wait_for(ready.is_file))
        began = time.monotonic()
        agent._terminate_proc(proc)
        self.assertLess(time.monotonic() - began, 5)
        self.assertIsNotNone(proc.poll())


    def test_cancel_waits_through_gap_between_commands(self):
        # pidファイルが無い一瞬でも、ロックが生きていれば取りこぼさない。
        namespace, agent = load_agent({
            'remote_root': str(self.root),
            'worktree_root': str(self.base / 'worktrees'),
            'test_profiles': {}})
        namespace['TERM_GRACE_SECONDS'] = 0.5
        namespace['KILL_GRACE_SECONDS'] = 0.5
        worktrees = self.base / 'worktrees'
        worktrees.mkdir(parents=True, exist_ok=True)
        (worktrees / '.las-check-job1.lock').write_text(
            json.dumps({'pid': os.getpid()}), encoding='utf-8')
        proc = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(30)'],
            start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())

        def publish_pid():
            time.sleep(0.2)
            (worktrees / '.las-check-job1.json').write_text(
                json.dumps({'pid': proc.pid}), encoding='utf-8')

        threading.Thread(target=publish_pid).start()
        cancelled = agent.op_cancel_checks({'job_id': 'job1'})
        self.assertEqual(cancelled['status'], 'succeeded')
        self.assert_pid_dead(proc.pid)


if __name__ == '__main__':
    unittest.main()
