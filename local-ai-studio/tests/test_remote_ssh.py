"""A方式（SSH）基盤: 固定操作・パス/秘密拒否・LAN限定・基準SHA固定の検証。

実SSHは使わない。transportフェイクでクライアント側を、エージェント
スクリプトをローカルで実走行させて対象PC側をそれぞれ検証する。
"""
import atexit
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
        self.assertGreater(rest.data['matches'][0]['byte_offset'],
                           found.data['matches'][-1]['byte_offset'])
        # 型拒否: bool を int として渡さない。
        with self.assertRaises(Exception):
            OpRequest(Operation.READ_FILE_PAGE,
                      params={'path': 'big.py', 'offset_bytes': True}).validate()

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
