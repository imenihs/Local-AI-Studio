"""A方式（SSH）基盤: 固定操作・パス/秘密拒否・LAN限定・基準SHA固定の検証。

実SSHは使わない。transportフェイクでクライアント側を、エージェント
スクリプトをローカルで実走行させて対象PC側をそれぞれ検証する。
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from studio import ssh_executor
from studio.remote_agent import REMOTE_AGENT_SCRIPT
from studio.remote_ops import (AuditLog, ErrorKind, FilePayload, OpRequest,
                                 OpResult, OpStatus, Operation, RemoteOpError,
                                 is_secret_path, mask_secrets,
                                 resolve_within_root, validate_relative_path)
from studio.ssh_executor import (SshExecutor, SshTargetConfig,

                                   TransportError, TransportResult,
                                   TransportTimeout, is_lan_host)

# Windowsにはpython3コマンドが無い場合があるため、現在のインタプリタ名を使う。
PYTHON_EXE = Path(sys.executable).name

SHA = 'a' * 40
OTHER_SHA = 'b' * 40
SECRET = 'sk-' + 'x' * 32

# 実行直前の鍵ファイルチェックを通すための実ファイル（中身はダミー）。
_KEY_DIR = tempfile.mkdtemp(prefix='las-test-key-')
atexit.register(shutil.rmtree, _KEY_DIR, ignore_errors=True)
KEY_PATH = str(Path(_KEY_DIR) / 'id_ed25519')
Path(KEY_PATH).write_text('dummy-not-a-real-key\n', encoding='utf-8')
os.chmod(KEY_PATH, 0o600)


def make_config(**overrides):
    values = dict(name='my-project-lan', host='192.168.1.50',
                  user='localai-dev', key_path=KEY_PATH,
                  remote_root='/srv/my-project', allowed=True)
    values.update(overrides)
    return SshTargetConfig(**values)


def load_agent(config):
    """エージェントスクリプトを同一プロセスで読み込み Agent を返す。"""
    namespace = {'__name__': 'remote_agent_under_test'}
    exec(compile(REMOTE_AGENT_SCRIPT, 'remote_agent', 'exec'), namespace)
    return namespace, namespace['Agent'](config)


def agent_reply(operation, status='succeeded', ssh_exit=0, **extra):
    body = {'operation': operation, 'status': status, 'exit_code': 0,
            'duration_ms': 3, 'target_sha': None, 'file_hashes': {},
            'log': '', 'log_truncated': False, 'error_kind': None,
            'error_message': None, 'data': {}}
    body.update(extra)
    return TransportResult(ssh_exit, (json.dumps(body) + '\n').encode(), b'')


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
    def test_literal_source_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ns, agent = load_agent({'remote_root':tmp,'worktree_root':tmp})
            for name in ('view.php','secret.php','other.php'):
                (root/name).write_text('申請.*' if name!='other.php' else '申請のみ',encoding='utf-8')
            data = agent.op_list_files({'params':{'contains':['申請.*']}})['data']
            self.assertEqual(data['files'],['view.php'])
            self.assertTrue(data['literal_search'])
            for invalid in ({'paths':['docs']},{'contains':[]},{'contains':['x'*65]},
                            {'contains':['xx'],'directory':'../outside'}):
                with self.assertRaises(RemoteOpError):
                    OpRequest(Operation.LIST_FILES,params=invalid).validate()
                with self.assertRaises(ns['Refused']):
                    agent.op_list_files({'params':invalid})

    def test_fixed_operations_only(self):
        self.assertEqual({op.value for op in Operation}, {
            'probe', 'repo_state', 'read_instructions', 'list_files',
            'read_files', 'read_file_page', 'search_text', 'create_worktree',
        'apply_files', 'run_checks',
            'collect_diff', 'remove_worktree', 'cancel_checks',
            'cleanup_expired_worktrees'})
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
            audit.started(request, target='my-project-lan')
            audit.refused(request, 'token=' + SECRET, target='my-project-lan')
            # 日次分割: 実ファイルは audit-YYYY-MM-DD.jsonl。
            text = audit.current_path().read_text(encoding='utf-8')
            self.assertFalse(path.exists())
            self.assertNotIn(SECRET, text)
            entries = [json.loads(line) for line in text.splitlines()]
            self.assertEqual([e['event'] for e in entries],
                             ['started', 'refused'])


class SshConfigTest(unittest.TestCase):
    def test_lan_only_by_default(self):
        for host in ('192.168.1.50', '10.0.0.5', '172.16.0.9', '127.0.0.1',
                     'localhost', 'my-pc', 'nas.local', 'pc.lan'):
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
            make_config(worktree_root='/srv/my-project/worktrees')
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
                                     'python3', '-'])  # SSH先(Linux)側のコマンド
        self.assertIn('BatchMode=yes', argv)
        self.assertIn('StrictHostKeyChecking=yes', argv)
        self.assertIn('ClearAllForwardings=yes', argv)
        # 鍵はパスのみ。中身らしきものはargvにもstdinにも無い。
        self.assertIn(KEY_PATH, argv)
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


class KeyFileCheckTest(unittest.TestCase):
    """接続前の鍵・known_hosts チェック（statのみ、auth種別で拒否）。"""

    def executor(self, transport, **overrides):
        return SshExecutor(make_config(**overrides), transport=transport,
                           audit=AuditLog())

    def test_missing_key_refused_before_connect(self):
        transport = FakeTransport(reply=agent_reply('probe'))
        result = self.executor(
            transport, key_path='/nonexistent-dir/id_ed25519').probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertEqual(result.error_kind, ErrorKind.AUTH)
        self.assertIn('key file', result.error_message)
        self.assertEqual(transport.calls, [])

    def test_key_directory_refused(self):
        transport = FakeTransport(reply=agent_reply('probe'))
        with tempfile.TemporaryDirectory() as tmp:
            result = self.executor(transport, key_path=tmp).probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertEqual(result.error_kind, ErrorKind.AUTH)
        self.assertEqual(transport.calls, [])

    @unittest.skipIf(os.name == 'nt', 'POSIX permission check')
    def test_key_permissions_too_open_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / 'id_ed25519'
            key.write_text('dummy\n', encoding='utf-8')
            for mode in (0o644, 0o640, 0o602, 0o666):
                os.chmod(key, mode)
                transport = FakeTransport(reply=agent_reply('probe'))
                result = self.executor(transport, key_path=str(key)).probe()
                self.assertEqual(result.status, OpStatus.REFUSED, oct(mode))
                self.assertEqual(result.error_kind, ErrorKind.AUTH)
                self.assertEqual(transport.calls, [])
            for mode in (0o600, 0o400):
                os.chmod(key, mode)
                transport = FakeTransport(reply=agent_reply('probe'))
                result = self.executor(transport, key_path=str(key)).probe()
                self.assertTrue(result.succeeded, oct(mode))

    def test_windows_skips_permission_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / 'id_ed25519'
            key.write_text('dummy\n', encoding='utf-8')
            os.chmod(key, 0o666)
            transport = FakeTransport(reply=agent_reply('probe'))
            with mock.patch.object(ssh_executor, '_IS_WINDOWS', True):
                result = self.executor(transport, key_path=str(key)).probe()
            self.assertTrue(result.succeeded)

    def test_known_hosts_missing_refused(self):
        transport = FakeTransport(reply=agent_reply('probe'))
        result = self.executor(
            transport, known_hosts_path='/nonexistent-dir/known_hosts').probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertEqual(result.error_kind, ErrorKind.AUTH)
        self.assertIn('known_hosts', result.error_message)
        self.assertEqual(transport.calls, [])
        with tempfile.TemporaryDirectory() as tmp:
            known = Path(tmp) / 'known_hosts'
            known.write_text('host ssh-ed25519 AAAA\n', encoding='utf-8')
            transport = FakeTransport(reply=agent_reply('probe'))
            result = self.executor(
                transport, known_hosts_path=str(known)).probe()
            self.assertTrue(result.succeeded)
            # ディレクトリ指定も拒否する。
            transport = FakeTransport(reply=agent_reply('probe'))
            result = self.executor(
                transport, known_hosts_path=tmp).probe()
            self.assertEqual(result.status, OpStatus.REFUSED)
            self.assertEqual(transport.calls, [])


class FailingAudit(AuditLog):
    """指定イベントで書込失敗する監査ログ。"""

    def __init__(self, fail_on):
        super().__init__()
        self.fail_on = fail_on

    def started(self, request, target=None):
        if self.fail_on == 'started':
            raise OSError('disk full')
        return super().started(request, target=target)

    def finished(self, request, result, target=None):
        if self.fail_on == 'finished':
            raise OSError('disk full')
        return super().finished(request, result, target=target)


class ExecutorFailureHandlingTest(unittest.TestCase):
    def executor(self, transport, audit=None, **overrides):
        return SshExecutor(make_config(**overrides), transport=transport,
                           audit=audit if audit is not None else AuditLog())

    def test_transport_unexpected_exception_becomes_failed(self):
        executor = self.executor(FakeTransport(
            error=RuntimeError('boom token=' + SECRET)))
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.FAILED)
        self.assertEqual(result.error_kind, ErrorKind.REMOTE_ERROR)
        self.assertIn('RuntimeError', result.error_message)
        self.assertNotIn(SECRET, result.error_message)
        self.assertFalse(result.succeeded)

    def test_transport_broken_return_becomes_protocol_failure(self):
        for reply in (None, object(), TransportResult('x', b'', b'')):
            executor = self.executor(FakeTransport(reply=reply))
            result = executor.probe()
            self.assertEqual(result.status, OpStatus.FAILED, reply)
            self.assertEqual(result.error_kind, ErrorKind.PROTOCOL)

    def test_audit_started_failure_is_fail_closed(self):
        transport = FakeTransport(reply=agent_reply('probe'))
        executor = self.executor(transport, audit=FailingAudit('started'))
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertIn('not executed', result.error_message)
        self.assertIn('audit_error', result.data)
        self.assertEqual(transport.calls, [])  # 接続すらしていない

    def test_audit_finished_failure_keeps_result(self):
        transport = FakeTransport(reply=agent_reply('probe'))
        executor = self.executor(transport, audit=FailingAudit('finished'))
        result = executor.probe()
        self.assertTrue(result.succeeded)  # 実施結果を失わない
        self.assertIn('disk full', result.data['audit_error'])

    def test_audit_entries_capped(self):
        audit = AuditLog(max_entries=5)
        request = OpRequest(Operation.PROBE)
        for _ in range(12):
            audit.started(request, target='t')
        self.assertEqual(len(audit.entries), 5)
        default_audit = AuditLog()
        for _ in range(1005):
            default_audit.started(request, target='t')
        self.assertEqual(len(default_audit.entries), 1000)

    def test_succeeded_with_nonzero_exit_is_not_success(self):
        # ssh自体のexit_code非0 + succeeded応答は矛盾として失敗扱い。
        executor = self.executor(FakeTransport(
            reply=agent_reply('probe', ssh_exit=1)))
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.FAILED)
        self.assertEqual(result.error_kind, ErrorKind.PROTOCOL)
        self.assertFalse(result.succeeded)
        # 応答JSON内のexit_code非0でも同じ。
        executor = self.executor(FakeTransport(
            reply=agent_reply('probe', exit_code=3)))
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.FAILED)
        self.assertEqual(result.error_kind, ErrorKind.PROTOCOL)

    def test_ssh_stderr_classification(self):
        cases = [
            (b'@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n'
             b'@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n'
             b'Host key verification failed.',
             ErrorKind.AUTH, 'host key mismatch'),
            (b'Host key verification failed.', ErrorKind.AUTH, 'host key'),
            (b'Permission denied (publickey).', ErrorKind.AUTH,
             'authentication failed'),
            (b'ssh: connect to host 192.168.1.50 port 22: Connection refused',
             ErrorKind.UNREACHABLE, 'connection refused'),
            (b'ssh: Could not resolve hostname pc: Name or service not known',
             ErrorKind.UNREACHABLE, 'hostname resolution failed'),
            (b'ssh: connect to host 192.168.1.50 port 22: '
             b'Network is unreachable',
             ErrorKind.UNREACHABLE, 'host unreachable'),
            (b'ssh: connect to host 192.168.1.50 port 22: No route to host',
             ErrorKind.UNREACHABLE, 'host unreachable'),
        ]
        for stderr, kind, reason in cases:
            executor = self.executor(FakeTransport(
                reply=TransportResult(255, b'', stderr)))
            result = executor.probe()
            self.assertEqual(result.status, OpStatus.FAILED, stderr)
            self.assertEqual(result.error_kind, kind, stderr)
            self.assertIn(reason, result.error_message, stderr)
        # 理由に秘密が混ざってもマスクされる。
        executor = self.executor(FakeTransport(reply=TransportResult(
            255, b'', b'Connection refused token=' + SECRET.encode())))
        result = executor.probe()
        self.assertNotIn(SECRET, result.error_message)
        self.assertNotIn(SECRET, result.log)

    def test_cancel_checks_bypasses_running_lock(self):
        started, release = threading.Event(), threading.Event()

        def transport(argv, stdin, timeout):
            if b'"operation": "cancel_checks"' in stdin:
                release.set()
                return agent_reply('cancel_checks')
            started.set()
            release.wait(10)
            return agent_reply('run_checks', status='failed', exit_code=-15)

        executor = self.executor(FakeTransport(reply=transport))
        results = {}
        thread = threading.Thread(
            target=lambda: results.__setitem__(
                'run', executor.run_checks('job1', 'sleep')))
        thread.start()
        self.assertTrue(started.wait(5))
        began = time.monotonic()
        cancelled = executor.cancel_checks('job1')
        elapsed = time.monotonic() - began
        thread.join(10)
        self.assertTrue(cancelled.succeeded)
        # run_checks の完了を待たずに停止操作が送れている。
        self.assertLess(elapsed, 5)
        self.assertFalse(results['run'].succeeded)

    def test_cancel_checks_not_blocked_by_cancel_flag(self):
        transport = FakeTransport(reply=agent_reply('cancel_checks'))
        executor = self.executor(transport)
        executor.cancel()  # キャンセルフラグが立った状態でも停止操作は送る
        result = executor.cancel_checks('job1')
        self.assertTrue(result.succeeded)
        self.assertEqual(len(transport.calls), 1)


if __name__ == '__main__':
    unittest.main()
