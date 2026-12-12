"""A方式（SSH）基盤: 固定操作・パス/秘密拒否・LAN限定・基準SHA固定の検証。

実SSHは使わない。transportフェイクでクライアント側を、エージェント
スクリプトをローカルで実走行させて対象PC側をそれぞれ検証する。
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from studio07.remote_ops import (AuditLog, ErrorKind, FilePayload, OpRequest,
                                 OpResult, OpStatus, Operation, RemoteOpError,
                                 is_secret_path, mask_secrets,
                                 resolve_within_root, validate_relative_path)
from studio07.ssh_executor import (SshExecutor, SshTargetConfig,
                                   TransportError, TransportResult,
                                   TransportTimeout, is_lan_host)

SHA = 'a' * 40
OTHER_SHA = 'b' * 40
SECRET = 'sk-' + 'x' * 32


def make_config(**overrides):
    values = dict(name='officekeep-lan', host='192.168.1.50',
                  user='localai-dev', key_path='/home/test/.ssh/id_ed25519',
                  remote_root='/srv/officekeep', allowed=True)
    values.update(overrides)
    return SshTargetConfig(**values)


def agent_reply(operation, status='succeeded', **extra):
    body = {'operation': operation, 'status': status, 'exit_code': 0,
            'duration_ms': 3, 'target_sha': None, 'file_hashes': {},
            'log': '', 'log_truncated': False, 'error_kind': None,
            'error_message': None, 'data': {}}
    body.update(extra)
    return TransportResult(0, (json.dumps(body) + '\n').encode(), b'')


class FakeTransport:
    """記録付きフェイク。応答・例外を差し替えられる。"""

    def __init__(self, reply=None, error=None):
        self.calls = []
        self.reply = reply
        self.error = error

    def __call__(self, argv, stdin_bytes, timeout):
        self.calls.append({'argv': argv, 'stdin': stdin_bytes,
                           'timeout': timeout})
        if self.error is not None:
            raise self.error
        if callable(self.reply):
            return self.reply(argv, stdin_bytes, timeout)
        return self.reply


def repo_state_reply(argv, stdin, timeout):
    return agent_reply('repo_state', target_sha=SHA,
                       data={'head_sha': SHA, 'branch': 'main', 'dirty': False})


class RemoteOpsTest(unittest.TestCase):
    def test_fixed_operations_only(self):
        self.assertEqual({op.value for op in Operation}, {
            'probe', 'repo_state', 'read_instructions', 'list_files',
            'read_files', 'create_worktree', 'apply_files', 'run_checks',
            'collect_diff', 'remove_worktree', 'cancel_checks'})
        with self.assertRaises(RemoteOpError):
            OpRequest('rm_rf')
        with self.assertRaises(RemoteOpError):
            OpRequest(Operation.RUN_CHECKS, job_id='job1',
                      params={'profile': 'x', 'command': 'rm -rf /'}).validate()

    def test_path_escape_refused(self):
        for bad in ('../etc/passwd', 'a/../../b', '/etc/passwd', 'a//b',
                    './a.py', 'a/./b.py', '-rf', 'C:/windows/win.ini',
                    'a\\b.py', ''):
            with self.assertRaises(RemoteOpError, msg=bad):
                validate_relative_path(bad)
        self.assertEqual(validate_relative_path('src/Foo.php'), 'src/Foo.php')

    def test_secret_files_refused(self):
        for bad in ('.env', '.env.local', 'api-key.txt', 'certs/server.pem',
                    'id_rsa', 'id_ed25519.pub', '.ssh/config',
                    'secrets/db.txt', 'app.key', 'data.sqlite3',
                    'my_secret_notes.txt', 'config.json'):
            self.assertTrue(is_secret_path(bad), bad)
            with self.assertRaises(RemoteOpError, msg=bad):
                validate_relative_path(bad)
        self.assertFalse(is_secret_path('src/token_utils.py'))

    def test_symlink_escape_refused_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'root'
            outside = Path(tmp) / 'outside'
            root.mkdir()
            outside.mkdir()
            (outside / 'x.py').write_text('x')
            try:
                (root / 'link').symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest('symlinks unavailable')
            with self.assertRaises(RemoteOpError):
                resolve_within_root(root, 'link/x.py')

    def test_result_not_executed_is_not_success(self):
        result = OpResult.not_executed(Operation.RUN_CHECKS, 'no profile')
        self.assertFalse(result.succeeded)
        self.assertFalse(result.executed)
        self.assertEqual(result.status, OpStatus.NOT_EXECUTED)
        roundtrip = OpResult.from_dict(json.loads(json.dumps(result.to_dict())))
        self.assertEqual(roundtrip.status, OpStatus.NOT_EXECUTED)
        self.assertFalse(roundtrip.succeeded)

    def test_masking_and_log_cap(self):
        masked = mask_secrets('api_key=' + SECRET + ' Bearer abcdefgh12345678 '
                              'password: hunter2 sha=' + SHA)
        self.assertNotIn(SECRET, masked)
        self.assertNotIn('hunter2', masked)
        self.assertIn(SHA, masked)  # 束縛用SHAは残す
        result = OpResult(operation=Operation.RUN_CHECKS,
                          status=OpStatus.FAILED, log='x' * 50000)
        self.assertTrue(result.log_truncated)
        self.assertLessEqual(len(result.log), 12000)

    def test_audit_log_never_records_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'audit.jsonl'
            audit = AuditLog(path)
            request = OpRequest(Operation.APPLY_FILES, job_id='job1',
                                base_sha=SHA,
                                files=[FilePayload(
                                    path='a.py', content=SECRET,
                                    expected_sha256='0' * 64)])
            audit.started(request, target='officekeep-lan')
            audit.refused(request, 'token=' + SECRET, target='officekeep-lan')
            text = path.read_text(encoding='utf-8')
            self.assertNotIn(SECRET, text)
            entries = [json.loads(line) for line in text.splitlines()]
            self.assertEqual([e['event'] for e in entries],
                             ['started', 'refused'])


class SshConfigTest(unittest.TestCase):
    def test_lan_only_by_default(self):
        for host in ('192.168.1.50', '10.0.0.5', '172.16.0.9', '127.0.0.1',
                     'localhost', 'officekeep-pc', 'nas.local', 'pc.lan'):
            self.assertTrue(is_lan_host(host), host)
            make_config(host=host)
        for host in ('8.8.8.8', '203.0.113.10', 'example.com',
                     'server.example.co.jp'):
            self.assertFalse(is_lan_host(host), host)
            with self.assertRaises(ValueError, msg=host):
                make_config(host=host)
        # 公開ホストは明示設定でのみ許可される。
        make_config(host='203.0.113.10', allow_public_host=True)

    def test_config_validation(self):
        with self.assertRaises(ValueError):
            make_config(host='-oProxyCommand=evil')
        with self.assertRaises(ValueError):
            make_config(user='root;rm')
        with self.assertRaises(ValueError):
            make_config(remote_root='relative/path')
        with self.assertRaises(ValueError):
            make_config(worktree_root='/srv/officekeep/worktrees')
        with self.assertRaises(ValueError):
            make_config(test_profiles={'x': {'commands': [['bash', '-c', 'ls']]}})
        config = SshTargetConfig.from_dict('t', {
            'host': '192.168.1.50', 'user': 'dev', 'key_file': '/k/id',
            'project_root': '/srv/app'})
        self.assertFalse(config.allowed)  # 初期値は未許可
        self.assertEqual(config.worktree_root, '/srv/app-worktrees')


class SshExecutorTest(unittest.TestCase):
    def executor(self, transport, **overrides):
        return SshExecutor(make_config(**overrides), transport=transport,
                           audit=AuditLog())

    def test_not_allowed_refuses_without_connecting(self):
        transport = FakeTransport(reply=agent_reply('probe'))
        result = self.executor(transport, allowed=False).probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertFalse(result.succeeded)
        self.assertEqual(transport.calls, [])

    def test_unknown_operation_refused_without_connecting(self):
        transport = FakeTransport(reply=agent_reply('probe'))
        executor = self.executor(transport)
        with self.assertRaises(RemoteOpError):
            OpRequest('shell')
        # エージェントが固定操作以外を返しても成功にしない。
        transport.reply = agent_reply('shell')
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertEqual(result.error_kind, ErrorKind.PROTOCOL)

    def test_secret_and_escape_paths_refused_before_send(self):
        transport = FakeTransport(reply=agent_reply('read_files'))
        executor = self.executor(transport)
        for path in ('.env', '../secret.txt', '/etc/passwd', 'id_rsa'):
            result = executor.read_files([path])
            self.assertEqual(result.status, OpStatus.REFUSED, path)
        self.assertEqual(transport.calls, [])

    def test_ssh_argv_has_no_user_input_or_shell(self):
        transport = FakeTransport(reply=repo_state_reply)
        executor = self.executor(transport)
        result = executor.repo_state(job_id='job1')
        self.assertTrue(result.succeeded)
        argv = transport.calls[0]['argv']
        self.assertEqual(argv[0], 'ssh')
        self.assertEqual(argv[-3:], ['localai-dev@192.168.1.50',
                                     'python3', '-'])
        self.assertIn('BatchMode=yes', argv)
        self.assertIn('StrictHostKeyChecking=yes', argv)
        self.assertIn('ClearAllForwardings=yes', argv)
        # 鍵はパスのみ。中身らしきものはargvにもstdinにも無い。
        self.assertIn('/home/test/.ssh/id_ed25519', argv)
        self.assertNotIn(b'id_ed25519', transport.calls[0]['stdin'])

    def test_base_sha_pinning_blocks_apply(self):
        transport = FakeTransport(reply=repo_state_reply)
        executor = self.executor(transport)
        payload = FilePayload(path='a.py', content='print(2)\n',
                              expected_sha256='0' * 64)
        # repo_state前（未固定）はapply拒否。
        result = executor.apply_files('job1', [payload], base_sha=SHA)
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertEqual(result.error_kind, ErrorKind.BASE_MISMATCH)
        executor.repo_state()
        self.assertEqual(executor.pinned_base_sha, SHA)
        calls_before = len(transport.calls)
        # 固定SHAと違う基準へのapply/createは送信前に拒否。
        result = executor.apply_files('job1', [payload], base_sha=OTHER_SHA)
        self.assertEqual(result.status, OpStatus.REFUSED)
        result = executor.create_worktree('job1', base_sha=OTHER_SHA)
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertEqual(len(transport.calls), calls_before)

    def test_timeout_and_disconnect_are_explicit(self):
        executor = self.executor(FakeTransport(
            error=TransportTimeout('ssh timed out after 600s')))
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.TIMEOUT)
        self.assertEqual(result.error_kind, ErrorKind.TIMEOUT)
        self.assertFalse(result.succeeded)

        executor = self.executor(FakeTransport(
            error=TransportError('connection reset')))
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.FAILED)
        self.assertEqual(result.error_kind, ErrorKind.UNREACHABLE)

        # ssh認証失敗（exit 255・応答なし）はauthとして区別する。
        executor = self.executor(FakeTransport(reply=TransportResult(
            255, b'', b'Permission denied (publickey).')))
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.FAILED)
        self.assertEqual(result.error_kind, ErrorKind.AUTH)
        self.assertFalse(result.succeeded)

    def test_audit_trail_without_secrets(self):
        audit = AuditLog()
        transport = FakeTransport(reply=repo_state_reply)
        executor = SshExecutor(make_config(), transport=transport, audit=audit)
        executor.repo_state(job_id='job1')
        executor.read_files(['.env'], job_id='job1')
        events = [(e['event'], e['operation']) for e in audit.entries]
        self.assertEqual(events, [('started', 'repo_state'),
                                  ('finished', 'repo_state'),
                                  ('refused', 'read_files')])
        self.assertNotIn(SECRET, json.dumps(audit.entries))

    def test_dry_run_sends_nothing(self):
        transport = FakeTransport(reply=agent_reply('probe'))
        executor = self.executor(transport, allowed=False)
        plan = executor.standard_plan('job1', ['src/Foo.php'],
                                      profile='php-syntax', base_sha=SHA)
        self.assertEqual(transport.calls, [])
        ops = [s.operation.value for s in plan.steps]
        self.assertEqual(ops, ['probe', 'repo_state', 'read_instructions',
                               'read_files', 'create_worktree', 'apply_files',
                               'run_checks', 'collect_diff'])
        self.assertTrue(all(not s.mutates_existing_tree for s in plan.steps))
        self.assertIn('dry-run', plan.render())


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
        self.git('add', 'AGENTS.md', 'a.py')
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
            key_path='/nonexistent/id_ed25519', remote_root=str(self.root),
            worktree_root=str(self.base / 'worktrees'), allowed=True,
            test_profiles={'py-compile': {
                'commands': [['python3', '-m', 'py_compile', 'a.py']],
                'timeout_seconds': 60}})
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


if __name__ == '__main__':
    unittest.main()
