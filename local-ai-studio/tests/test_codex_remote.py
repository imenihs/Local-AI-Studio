"""PR #2 Codex指摘（remote系）の回帰テスト。

対象: agent/client_agent.py、studio/remote_agent/fragments/、
studio/ssh_executor/。実SSHは使わず、エージェントスクリプトは
同一プロセスで読み込んで実走行させる。
"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent import client_agent, fixed_operations
from agent.client_agent import FixedOperations, OpError
from studio.remote_agent import REMOTE_AGENT_SCRIPT
from studio.remote_ops import AuditLog
from studio.ssh_executor import SshExecutor, SshTargetConfig, TransportResult

PYTHON_EXE = Path(sys.executable).name


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args],
                          capture_output=True, text=True, check=True).stdout


def make_repo(base):
    root = base / 'proj'
    root.mkdir(parents=True)
    git(root, 'init', '-q')
    git(root, 'config', 'user.name', 'Tester')
    git(root, 'config', 'user.email', 'tester@example.invalid')
    git(root, 'config', 'commit.gpgsign', 'false')
    (root / 'AGENTS.md').write_text('# legit rules\n', encoding='utf-8')
    (root / 'a.py').write_text('print(1)\n', encoding='utf-8')
    (root / 'sub').write_text('not a directory\n', encoding='utf-8')
    git(root, 'add', 'AGENTS.md', 'a.py', 'sub')
    git(root, 'commit', '-qm', 'init')
    return root, git(root, 'rev-parse', 'HEAD').strip()


def load_remote_agent(config):
    namespace = {'__name__': 'remote_agent_codex_test'}
    exec(compile(REMOTE_AGENT_SCRIPT, 'remote_agent', 'exec'), namespace)
    return namespace, namespace['Agent'](config)


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def pid_dead(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    stat_path = Path('/proc/%d/stat' % pid)
    if stat_path.is_file():
        try:
            raw = stat_path.read_bytes()
            return raw[raw.rindex(b')') + 2:].split()[0] == b'Z'
        except (OSError, ValueError, IndexError):
            pass
    return False


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class ClientAgentCodexTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root, self.head = make_repo(self.base)
        self.config = {
            'server_url': 'https://example.invalid',
            'agent_id': 'agent-test', 'token': 'token-test',
            'workspaces': {'proj': str(self.root)},
            'worktree_root': str(self.base / 'worktrees'),
            'state_dir': str(self.base / 'state'),
            'test_profiles': {},
        }
        self.ops = FixedOperations(self.config)

    def test_09_allowed_roots_worktree_stays_in_isolation(self):
        # allowed_roots の絶対パスが名前になっても、worktree は隔離
        # ディレクトリ内に作られ、実プロジェクト内には作られない。
        config = dict(self.config)
        config.pop('workspaces')
        config['allowed_roots'] = [str(self.root)]
        ops = FixedOperations(config)
        created = ops.execute('create_worktree', {
            'root': str(self.root), 'worktree_id': 'job-abs',
            'base_sha': self.head})
        self.assertTrue(created['ok'], created)
        self.assertFalse((self.root / 'job-abs').exists())
        registry = ops._load_registry()
        dest = Path(registry['job-abs']['path'])
        self.assertIn((self.base / 'worktrees').resolve(),
                      dest.resolve().parents)
        self.assertTrue((dest / 'a.py').is_file())
        removed = ops.execute('remove_worktree',
                              {'worktree_id': 'job-abs', 'force': True})
        self.assertTrue(removed['ok'], removed)

    def test_09_workspace_name_with_dotdot_stays_in_isolation(self):
        config = dict(self.config)
        config['workspaces'] = {'../evil': str(self.root)}
        ops = FixedOperations(config)
        created = ops.execute('create_worktree', {
            'workspace': '../evil', 'worktree_id': 'job-dotdot',
            'base_sha': self.head})
        self.assertTrue(created['ok'], created)
        self.assertFalse((self.base / 'evil').exists())
        dest = Path(ops._load_registry()['job-dotdot']['path'])
        self.assertIn((self.base / 'worktrees').resolve(),
                      dest.resolve().parents)
        ops.execute('remove_worktree',
                    {'worktree_id': 'job-dotdot', 'force': True})

    @unittest.skipUnless(os.name == 'posix', 'symlink test is POSIX only')
    def test_10_read_instructions_does_not_follow_ancestor_symlink(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'AGENTS.md').write_text('# outside rules\n',
                                           encoding='utf-8')
        (self.root / 'linkdir').symlink_to(outside, target_is_directory=True)
        result = self.ops.execute('read_instructions', {
            'workspace': 'proj', 'files': ['linkdir/a.py']})
        self.assertTrue(result['ok'], result)
        contents = [i['content'] for i in result['data']['instructions']]
        self.assertIn('# legit rules\n', contents)
        self.assertNotIn('# outside rules\n', contents)

    @unittest.skipUnless(os.name == 'posix', 'mode test is POSIX only')
    def test_12_apply_and_rollback_preserve_exec_mode(self):
        created = self.ops.execute('create_worktree', {
            'workspace': 'proj', 'worktree_id': 'job-mode',
            'base_sha': self.head})
        self.assertTrue(created['ok'], created)
        worktree = self.base / 'worktrees' / 'proj' / 'job-mode'
        target = worktree / 'a.py'
        os.chmod(target, 0o755)
        base_hash = hashlib.sha256(b'print(1)\n').hexdigest()
        applied = self.ops.execute('apply_files', {
            'worktree_id': 'job-mode',
            'files': [{'path': 'a.py', 'content': 'print(2)\n',
                       'expected_sha256': base_hash}]})
        self.assertTrue(applied['ok'], applied)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
        # ロールバックでも mode と内容が戻る。
        hash2 = hashlib.sha256(b'print(2)\n').hexdigest()
        # 機能分割後は fixed_operations 側の参照を差し替える。
        original_write = fixed_operations._atomic_write

        def failing_write(path, data, mode=None):
            if Path(path).name == 'd.py':
                raise OSError('simulated write failure')
            return original_write(path, data, mode=mode)

        fixed_operations._atomic_write = failing_write
        try:
            result = self.ops.execute('apply_files', {
                'worktree_id': 'job-mode',
                'files': [{'path': 'a.py', 'content': 'print(3)\n',
                           'expected_sha256': hash2},
                          {'path': 'd.py', 'content': 'print(4)\n',
                           'must_not_exist': True}]})
        finally:
            fixed_operations._atomic_write = original_write
        self.assertFalse(result['ok'], result)
        self.assertEqual(target.read_text(encoding='utf-8'), 'print(2)\n')
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
        self.ops.execute('remove_worktree',
                         {'worktree_id': 'job-mode', 'force': True})

    @unittest.skipUnless(os.name == 'posix', 'process group is POSIX only')
    def test_13_run_fixed_timeout_does_not_block_on_pipe(self):
        # 別セッションの孫が stdout パイプを握ったままでも、タイム
        # アウト後に communicate 待ちで無期限ブロックしない。
        grandchild = 'import time; time.sleep(30)'
        parent = ('import pathlib, subprocess, sys, time;'
                  ' p = subprocess.Popen([sys.executable, "-c", %r],'
                  ' start_new_session=True);'
                  ' pathlib.Path("gc.pid").write_text(str(p.pid));'
                  ' time.sleep(30)' % grandchild)
        began = time.monotonic()
        with self.assertRaises(OpError) as ctx:
            self.ops._run_fixed([sys.executable, '-c', parent],
                                cwd=self.root, timeout=0.5)
        self.assertEqual(ctx.exception.kind, 'timeout')
        self.assertLess(time.monotonic() - began, 8)
        gc_pid_file = self.root / 'gc.pid'
        if gc_pid_file.is_file():
            gc_pid = int(gc_pid_file.read_text(encoding='utf-8'))
            self.addCleanup(lambda: not pid_dead(gc_pid)
                            and os.kill(gc_pid, 9))


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class RemoteAgentCodexTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root, self.head = make_repo(self.base)
        self.worktree_root = self.base / 'worktrees'
        self.config = {
            'remote_root': str(self.root),
            'worktree_root': str(self.worktree_root),
            'test_profiles': {},
        }
        self.namespace, self.agent = load_remote_agent(self.config)
        created = self.agent.op_create_worktree(
            {'job_id': 'job1', 'base_sha': self.head})
        self.assertEqual(created['status'], 'succeeded', created)
        self.worktree = self.worktree_root / 'job1'

    def apply_req(self, files):
        return {'job_id': 'job1', 'base_sha': self.head, 'files': files}

    @staticmethod
    def payload(path, content, **extra):
        item = {'path': path, 'content': content,
                'sha256': hashlib.sha256(content.encode()).hexdigest()}
        item.update(extra)
        return item

    @unittest.skipUnless(os.name == 'posix', 'symlink/mode test is POSIX')
    def test_15_17_apply_ignores_planted_tmp_symlink_and_keeps_mode(self):
        victim = self.base / 'victim.txt'
        victim.write_text('victim\n', encoding='utf-8')
        # 予測可能な旧一時名に外部ファイルへの symlink を置く。
        (self.worktree / 'a.py.las-tmp').symlink_to(victim)
        os.chmod(self.worktree / 'a.py', 0o755)
        result = self.agent.op_apply_files(self.apply_req([
            self.payload('a.py', 'print(2)\n',
                         expected_sha256=hashlib.sha256(
                             b'print(1)\n').hexdigest())]))
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(victim.read_text(encoding='utf-8'), 'victim\n')
        self.assertEqual((self.worktree / 'a.py').read_text(
            encoding='utf-8'), 'print(2)\n')
        self.assertEqual(
            stat.S_IMODE((self.worktree / 'a.py').stat().st_mode), 0o755)

    @unittest.skipUnless(os.name == 'posix', 'symlink/mode test is POSIX')
    def test_15_17_rollback_ignores_tmp_symlink_and_keeps_mode(self):
        victim = self.base / 'victim.txt'
        victim.write_text('victim\n', encoding='utf-8')
        (self.worktree / 'a.py.las-tmp').symlink_to(victim)
        os.chmod(self.worktree / 'a.py', 0o755)
        # 2件目は 'sub' がファイルのため親作成で失敗し、1件目が戻る。
        with self.assertRaises(self.namespace['Refused']):
            self.agent.op_apply_files(self.apply_req([
                self.payload('a.py', 'print(2)\n',
                             expected_sha256=hashlib.sha256(
                                 b'print(1)\n').hexdigest()),
                self.payload('sub/b.py', 'print(3)\n', expect_absent=True),
            ]))
        self.assertEqual(victim.read_text(encoding='utf-8'), 'victim\n')
        self.assertEqual((self.worktree / 'a.py').read_text(
            encoding='utf-8'), 'print(1)\n')
        self.assertEqual(
            stat.S_IMODE((self.worktree / 'a.py').stat().st_mode), 0o755)

    @unittest.skipUnless(os.name == 'posix', 'signal test is POSIX only')
    def test_20_cancel_persists_across_profile_commands(self):
        # 1つ目が SIGTERM を捕まえて正常終了しても、2つ目は実行されず
        # run_checks 全体が cancelled になる（成功扱いしない）。
        trap = ('import pathlib, signal, sys, time;'
                ' signal.signal(signal.SIGTERM,'
                ' lambda *a: sys.exit(0));'
                ' pathlib.Path("ready.txt").write_text("x");'
                ' time.sleep(30)')
        marker = ('import pathlib;'
                  ' pathlib.Path("second-ran.txt").write_text("x")')
        self.config['test_profiles'] = {'trap': {
            'commands': [[PYTHON_EXE, '-c', trap],
                         [PYTHON_EXE, '-c', marker]],
            'timeout_seconds': 60}}
        _, agent = load_remote_agent(self.config)
        _, canceller = load_remote_agent(self.config)
        results = {}
        thread = threading.Thread(target=lambda: results.__setitem__(
            'run', agent.op_run_checks(
                {'job_id': 'job1', 'params': {'profile': 'trap'}})))
        thread.start()
        self.assertTrue(wait_for(lambda: (self.worktree / 'ready.txt')
                                 .is_file()))
        cancelled = canceller.op_cancel_checks({'job_id': 'job1'})
        self.assertEqual(cancelled['status'], 'succeeded', cancelled)
        thread.join(15)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results['run']['status'], 'cancelled',
                         results['run'])
        self.assertFalse((self.worktree / 'second-ran.txt').exists())

    @unittest.skipUnless(os.name == 'posix', 'process group is POSIX only')
    def test_21_cancel_stops_children_after_leader_exit(self):
        # リーダー終了後も、記録した pgid で残った子を止められる。
        child = 'import time; time.sleep(30)'
        leader_code = ('import os, pathlib, subprocess, sys;'
                       ' p = subprocess.Popen([sys.executable, "-c", %r]);'
                       ' pathlib.Path(%r).write_text(str(p.pid))'
                       % (child, str(self.base / 'child.pid')))
        leader = subprocess.Popen([sys.executable, '-c', leader_code],
                                  start_new_session=True)
        leader.wait(timeout=10)
        self.assertTrue(wait_for(lambda: (self.base / 'child.pid').is_file()))
        child_pid = int((self.base / 'child.pid').read_text(
            encoding='utf-8'))
        self.addCleanup(lambda: not pid_dead(child_pid)
                        and os.kill(child_pid, 9))
        self.assertFalse(pid_dead(child_pid))
        pid_file = self.worktree_root / '.las-check-job1.json'
        pid_file.write_text(json.dumps(
            {'pid': leader.pid, 'pgid': leader.pid}), encoding='utf-8')
        cancelled = self.agent.op_cancel_checks({'job_id': 'job1'})
        self.assertEqual(cancelled['status'], 'succeeded', cancelled)
        self.assertTrue(wait_for(lambda: pid_dead(child_pid)))

    def test_22_check_output_is_bounded(self):
        loud = ('import sys; sys.stdout.write("x" * 500000 + "TAIL");'
                ' sys.stdout.flush()')
        self.config['test_profiles'] = {'loud': {
            'commands': [[PYTHON_EXE, '-c', loud]],
            'timeout_seconds': 60}}
        _, agent = load_remote_agent(self.config)
        result = agent.op_run_checks(
            {'job_id': 'job1', 'params': {'profile': 'loud'}})
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertLessEqual(len(result['log']),
                             self.namespace['MAX_LOG_CHARS'])
        self.assertTrue(result['log'].endswith('TAIL'))
        self.assertTrue(result['log_truncated'])
        # 保持量自体も上限付き（全量をメモリに蓄積しない）。
        sink = {'tail': bytearray(), 'total': 0}
        self.namespace['Agent']._drain_check_output(
            io.BytesIO(b'x' * 500000), sink)
        self.assertEqual(sink['total'], 500000)
        self.assertLessEqual(len(sink['tail']),
                             self.namespace['MAX_LOG_BYTES'])


class SshExecutorCodexTest(unittest.TestCase):
    def test_11_cancel_checks_bypasses_running_lock(self):
        # run_checks 実行中（ロック保持中）でも cancel_checks は待たされず
        # 送信される。既存実装の回帰確認。
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        key = Path(tmp.name) / 'id_ed25519'
        key.write_text('dummy\n', encoding='utf-8')
        os.chmod(key, 0o600)
        started, release = threading.Event(), threading.Event()

        def reply(operation, status='succeeded'):
            body = {'operation': operation, 'status': status,
                    'exit_code': 0, 'duration_ms': 1, 'target_sha': None,
                    'file_hashes': {}, 'log': '', 'log_truncated': False,
                    'error_kind': None, 'error_message': None, 'data': {}}
            return TransportResult(0, (json.dumps(body) + '\n').encode(), b'')

        def transport(argv, stdin, timeout):
            if b'"operation": "cancel_checks"' in stdin:
                release.set()
                return reply('cancel_checks')
            started.set()
            release.wait(10)
            return reply('run_checks', status='failed')

        config = SshTargetConfig(
            name='local-test', host='127.0.0.1', user='tester',
            key_path=str(key), remote_root='/srv/proj', allowed=True,
            test_profiles={'sleep': {
                'commands': [[PYTHON_EXE, '-c', 'pass']],
                'timeout_seconds': 60}})
        executor = SshExecutor(config, transport=transport,
                               audit=AuditLog())
        results = {}
        thread = threading.Thread(target=lambda: results.__setitem__(
            'run', executor.run_checks('job1', 'sleep')))
        thread.start()
        self.assertTrue(started.wait(5))
        began = time.monotonic()
        cancelled = executor.cancel_checks('job1')
        self.assertLess(time.monotonic() - began, 5)
        thread.join(10)
        self.assertTrue(cancelled.succeeded, cancelled.error_message)
        self.assertFalse(results['run'].succeeded)


if __name__ == '__main__':
    unittest.main()
