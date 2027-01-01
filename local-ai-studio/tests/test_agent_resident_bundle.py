"""Windows常駐化・プロセスツリー停止・配置バンドルのテスト。

Windows 実機は使わず、Job Object API / schtasks / systemctl を
差し替えて割り当て・停止・失敗経路を検証する。実機でしか確認
できない項目（実際の Job Object 停止、タスク登録、pythonw 起動）は
docs/管理/動作確認.md 側の未確認項目として分ける。
"""
import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from agent import client_agent, process_tree, resident
from studio import agent_bundle
from studio.remote_service import RemoteService

TOKEN = 'test-token-0123456789abcdef0123456789'


class FakeProc:
    """Popen 代替。terminate/kill/wait の呼び出しを記録する。"""

    def __init__(self, pid=4242):
        self.pid = pid
        self._handle = 777
        self.returncode = None
        self.calls = []

    def poll(self):
        return self.returncode

    def terminate(self):
        self.calls.append('terminate')
        self.returncode = -15

    def kill(self):
        self.calls.append('kill')
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class FakeJobApi:
    """Win32 Job Object API 代替。失敗箇所を注入できる。"""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = []

    def _maybe_fail(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise process_tree.JobObjectError('%s failed (injected)' % name)

    def create_job(self):
        self._maybe_fail('create_job')
        return 1001

    def assign(self, job, proc_handle):
        self.calls.append(('assign', job, proc_handle))
        if 'assign' in self.fail:
            raise process_tree.JobObjectError('assign failed (injected)')

    def terminate(self, job, exit_code=1):
        self.calls.append(('terminate', job))
        if 'terminate' in self.fail:
            raise process_tree.JobObjectError('terminate failed (injected)')

    def close(self, handle):
        self.calls.append(('close', handle))

    def resume_process_threads(self, pid):
        self.calls.append(('resume', pid))
        if 'resume' in self.fail:
            raise process_tree.JobObjectError('resume failed (injected)')
        return 1


class ProcessTreeTest(unittest.TestCase):
    def _spawn(self, api):
        seen = {}

        def factory(argv, **kwargs):
            seen['argv'] = argv
            seen['kwargs'] = kwargs
            return FakeProc()

        proc, guard = process_tree.spawn_with_tree_guard(
            ['git', 'status'], {'cwd': '/tmp'}, platform_name='nt',
            job_api=api, popen_factory=factory)
        return proc, guard, seen

    def test_job_object_assign_suspended_then_resume_and_stop(self):
        api = FakeJobApi()
        proc, guard, seen = self._spawn(api)
        self.assertEqual(guard.mode, 'job_object')
        self.assertIsNone(guard.warning)
        # 割り当て競合を断つため CREATE_SUSPENDED 付きで起動する。
        flags = seen['kwargs']['creationflags']
        self.assertTrue(flags & process_tree.CREATE_SUSPENDED)
        self.assertTrue(flags & process_tree.CREATE_NEW_PROCESS_GROUP)
        self.assertEqual(api.calls[0], 'create_job')
        self.assertIn(('assign', 1001, 777), api.calls)
        self.assertIn(('resume', 4242), api.calls)
        # 停止は TerminateJobObject（孫まで止める経路）。
        guard.stop(proc)
        self.assertIn(('terminate', 1001), api.calls)
        self.assertNotIn('terminate', proc.calls)
        # 通常後始末でハンドルを閉じる（KILL_ON_JOB_CLOSE）。
        guard.close()
        guard.close()  # 二重 close は無害
        self.assertEqual(api.calls.count(('close', 1001)), 1)

    def test_job_create_failure_falls_back_with_warning(self):
        api = FakeJobApi(fail={'create_job'})
        proc, guard, seen = self._spawn(api)
        self.assertEqual(guard.mode, 'terminate_only')
        self.assertIn('Job Object creation failed', guard.warning)
        self.assertIn('grandchild', guard.warning)
        # Job が無い場合は suspended にしない（固まらせない）。
        self.assertFalse(seen['kwargs']['creationflags']
                         & process_tree.CREATE_SUSPENDED)
        guard.stop(proc)
        self.assertIn('terminate', proc.calls)

    def test_assign_failure_resumes_and_falls_back(self):
        api = FakeJobApi(fail={'assign'})
        proc, guard, _ = self._spawn(api)
        self.assertEqual(guard.mode, 'terminate_only')
        self.assertIn('AssignProcessToJobObject failed', guard.warning)
        # suspended のまま放置せず再開し、Job ハンドルは閉じる。
        self.assertIn(('resume', 4242), api.calls)
        self.assertIn(('close', 1001), api.calls)
        guard.stop(proc)
        self.assertIn('terminate', proc.calls)

    def test_resume_failure_terminates_and_raises(self):
        api = FakeJobApi(fail={'resume'})
        with self.assertRaises(process_tree.JobObjectError):
            self._spawn(api)
        self.assertIn(('terminate', 1001), api.calls)
        self.assertIn(('close', 1001), api.calls)

    def test_assign_and_resume_failure_kills_and_raises(self):
        api = FakeJobApi(fail={'assign', 'resume'})
        with self.assertRaises(process_tree.JobObjectError):
            self._spawn(api)

    def test_terminate_job_failure_falls_back_with_warning(self):
        api = FakeJobApi(fail={'terminate'})
        proc, guard, _ = self._spawn(api)
        guard.stop(proc)
        self.assertIn('TerminateJobObject failed', guard.warning)
        self.assertIn('terminate', proc.calls)

    def test_posix_spawn_uses_process_group(self):
        seen = {}

        def factory(argv, **kwargs):
            seen.update(kwargs)
            return FakeProc(pid=os.getpid())

        proc, guard = process_tree.spawn_with_tree_guard(
            ['true'], {}, platform_name='posix', popen_factory=factory)
        self.assertEqual(guard.mode, 'process_group')
        self.assertTrue(seen['start_new_session'])
        guard.close()


class FakeRunner:
    """schtasks / systemctl 代替。argv を記録し結果を返す。"""

    def __init__(self, results=None):
        self.results = results or {}
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        key = tuple(argv[:3])
        return self.results.get(key, (0, '', ''))


def make_manager(runner, platform='nt', home=None):
    return resident.ResidentManager(
        python_exe=r'C:\Python312\pythonw.exe' if platform == 'nt'
        else '/usr/bin/python3',
        entry_path=r'C:\agent dir\client_agent.pyz' if platform == 'nt'
        else '/home/user/agent/client_agent.pyz',
        config_path=r'C:\agent dir\agent-config.json' if platform == 'nt'
        else '/home/user/agent/agent-config.json',
        state_dir='/tmp/agent-state', platform_name=platform,
        runner=runner, home=home)


class ResidentWindowsTest(unittest.TestCase):
    def test_task_xml_contents(self):
        xml = resident.build_windows_task_xml(
            r'C:\Python312\pythonw.exe', r'C:\agent dir\client_agent.pyz',
            r'C:\agent dir\agent-config.json', r'C:\agent dir')
        self.assertIn('<LogonTrigger>', xml)
        self.assertIn('<RunLevel>LeastPrivilege</RunLevel>', xml)
        self.assertIn('<RestartOnFailure>', xml)
        self.assertIn('<MultipleInstancesPolicy>IgnoreNew', xml)
        self.assertIn('<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>', xml)
        # 空白入りパスは引用され、固定サブコマンドだけが入る。
        self.assertIn(r'"C:\agent dir\client_agent.pyz" run --config '
                      r'"C:\agent dir\agent-config.json"', xml)
        parsed = resident.parse_windows_task_command(xml)
        self.assertEqual(parsed[0], r'C:\Python312\pythonw.exe')

    def test_install_uses_fixed_task_name_and_xml(self):
        runner = FakeRunner({('schtasks.exe', '/Query', '/TN'): (1, '', 'not found')})
        result = make_manager(runner).install()
        self.assertTrue(result['installed'])
        self.assertEqual(result['task_name'], resident.TASK_NAME)
        create = [c for c in runner.calls if '/Create' in c][0]
        self.assertEqual(create[:4],
                         ['schtasks.exe', '/Create', '/TN', resident.TASK_NAME])
        self.assertIn('/XML', create)

    def test_install_refuses_different_existing_task(self):
        other_xml = resident.build_windows_task_xml(
            r'C:\evil\python.exe', r'C:\evil\other.pyz',
            r'C:\evil\config.json', r'C:\evil')
        runner = FakeRunner({('schtasks.exe', '/Query', '/TN'):
                             (0, other_xml, '')})
        with self.assertRaises(resident.ResidentError):
            make_manager(runner).install()
        self.assertFalse(any('/Create' in c for c in runner.calls))
        # --force なら置換できる。
        result = make_manager(runner).install(force=True)
        self.assertTrue(result['replaced_existing'])

    def test_install_failure_is_not_success(self):
        runner = FakeRunner({
            ('schtasks.exe', '/Query', '/TN'): (1, '', ''),
            ('schtasks.exe', '/Create', '/TN'): (1, '', 'access denied')})
        with self.assertRaises(resident.ResidentError) as ctx:
            make_manager(runner).install()
        self.assertIn('access denied', str(ctx.exception))

    def test_uninstall_start_stop_status_argv(self):
        runner = FakeRunner()
        manager = make_manager(runner)
        manager.start()
        manager.stop()
        status = manager.status()
        self.assertTrue(status['installed'])
        manager.uninstall()
        verbs = [c[1] for c in runner.calls]
        self.assertEqual(verbs, ['/Run', '/End', '/Query', '/Query', '/Delete'])
        for call in runner.calls:
            self.assertIn(resident.TASK_NAME, call)

    def test_uninstall_not_installed_is_error(self):
        runner = FakeRunner({('schtasks.exe', '/Query', '/TN'): (1, '', '')})
        with self.assertRaises(resident.ResidentError):
            make_manager(runner).uninstall()

    def test_quote_in_path_rejected(self):
        with self.assertRaises(resident.ResidentError):
            resident.ResidentManager(
                python_exe='python', entry_path='a"b.pyz',
                config_path='config.json', state_dir='/tmp',
                platform_name='nt', runner=FakeRunner())


class ResidentLinuxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_unit_contents_and_install(self):
        runner = FakeRunner()
        manager = make_manager(runner, platform='posix', home=self.home)
        result = manager.install()
        unit = Path(result['unit_path'])
        content = unit.read_text(encoding='utf-8')
        self.assertIn('Restart=on-failure', content)
        self.assertIn('WantedBy=default.target', content)
        self.assertIn('"run" "--config"', content)
        self.assertEqual(
            runner.calls,
            [['systemctl', '--user', 'daemon-reload'],
             ['systemctl', '--user', 'enable', resident.UNIT_NAME]])
        # 同内容の再 install は冪等。
        self.assertTrue(manager.install()['replaced_existing'])

    def test_install_refuses_different_existing_unit(self):
        manager = make_manager(FakeRunner(), platform='posix',
                               home=self.home)
        unit = manager.unit_path()
        unit.parent.mkdir(parents=True)
        unit.write_text('[Service]\nExecStart=/bin/evil\n',
                        encoding='utf-8')
        with self.assertRaises(resident.ResidentError):
            manager.install()
        self.assertIn('/bin/evil', unit.read_text(encoding='utf-8'))

    def test_install_failure_rolls_back_new_unit(self):
        runner = FakeRunner({('systemctl', '--user', 'enable'):
                             (1, '', 'failed')})
        manager = make_manager(runner, platform='posix', home=self.home)
        with self.assertRaises(resident.ResidentError):
            manager.install()
        self.assertFalse(manager.unit_path().exists())

    def test_uninstall_and_status(self):
        runner = FakeRunner({('systemctl', '--user', 'is-active'):
                             (3, 'inactive\n', '')})
        manager = make_manager(runner, platform='posix', home=self.home)
        with self.assertRaises(resident.ResidentError):
            manager.uninstall()  # 未登録は成功扱いにしない
        manager.install()
        status = manager.status()
        self.assertTrue(status['installed'])
        self.assertEqual(status['service_state'], 'inactive')
        manager.uninstall()
        self.assertFalse(manager.unit_path().exists())


class LockAndLogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_single_instance_lock_posix(self):
        first = resident.SingleInstanceLock(
            self.dir / 'config.json', self.dir / 'state')
        first.acquire()
        second = resident.SingleInstanceLock(
            self.dir / 'config.json', self.dir / 'state')
        with self.assertRaises(resident.AlreadyRunningError):
            second.acquire()
        first.release()
        second.acquire()
        second.release()

    def test_single_instance_mutex_windows_fake(self):
        class FakeMutex:
            def __init__(self):
                self.held = set()

            def create_mutex(self, name):
                already = name in self.held
                self.held.add(name)
                return object(), already

            def close(self, handle):
                pass

        api = FakeMutex()
        first = resident.SingleInstanceLock(
            r'C:\agent\config.json', self.dir, platform_name='nt',
            mutex_api=api)
        first.acquire()
        second = resident.SingleInstanceLock(
            r'C:\agent\config.json', self.dir, platform_name='nt',
            mutex_api=api)
        with self.assertRaises(resident.AlreadyRunningError):
            second.acquire()
        first.release()

    def test_log_dated_timestamped_and_retention(self):
        log_dir = self.dir / 'logs'
        log_dir.mkdir()
        old = log_dir / 'agent-20200101.log'
        old.write_text('old\n', encoding='utf-8')
        other = log_dir / 'keep.txt'
        other.write_text('keep\n', encoding='utf-8')
        now = time.mktime(time.strptime('2026-12-13 10:00:00',
                                        '%Y-%m-%d %H:%M:%S'))
        log = resident.AgentLog(log_dir, retention_days=14,
                                now_fn=lambda: now)
        self.assertFalse(old.exists())       # 保持期間超過だけ掃除
        self.assertTrue(other.exists())      # 無関係ファイルは残す
        log.write_line('hello')
        writer = log.writer()
        writer.write('partial')
        writer.write(' line\nsecond\n')
        writer.flush()
        text = (log_dir / 'agent-20261213.log').read_text(encoding='utf-8')
        self.assertIn('[2026-12-13 10:00:00] hello', text)
        self.assertIn('partial line', text)
        self.assertIn('second', text)

    def test_log_size_rotation(self):
        log = resident.AgentLog(self.dir / 'logs', max_bytes=10)
        log.write_line('x' * 50)
        log.write_line('next')
        names = sorted(p.name for p in (self.dir / 'logs').iterdir())
        self.assertEqual(len(names), 2)


class ConfigValidationTest(unittest.TestCase):
    def _config(self, **overrides):
        config = {'server_url': 'https://example.com',
                  'agent_id': 'agent-0123456789abcdef', 'token': TOKEN,
                  'workspaces': {'proj': r'C:\repos\proj'}}
        config.update(overrides)
        return config

    def test_valid_windows_root(self):
        # Windows形式の絶対パスは、対象PCがWindowsの場合の正規形。
        # 実行ホストによらず受け付ける（agent_common側の明示判定）。
        client_agent.validate_agent_config(self._config())

    @unittest.skipUnless(os.name == 'posix',
                         'POSIX workspace root: must run separately '
                         'on Linux; not verified on Windows')
    def test_valid_posix_root(self):
        # POSIX形式の絶対パスは対象PCがLinuxの場合の正規形。
        # Windows上ではドライブ無しパスとして製品側検証が拒否するのが
        # 正しく、検証を緩めずWindowsでは未実施として明示する。
        client_agent.validate_agent_config(
            self._config(workspaces={'proj': '/home/user/proj'}))

    def test_invalid_configs_do_not_leak_token(self):
        for overrides in (
                {'server_url': 'http://example.com'},
                {'agent_id': 'bad id!'},
                {'workspaces': {'proj': 'relative/path'}},
                {'workspaces': {'proj': '/home/../etc'}},
                {'workspaces': {}},
                {'test_profiles': {'x': {'argv': ['powershell', '-c', 'x']}}}):
            with self.assertRaises(ValueError) as ctx:
                client_agent.validate_agent_config(self._config(**overrides))
            self.assertNotIn(TOKEN, str(ctx.exception))

    def test_missing_and_invalid_config_file_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'nope.json'
            self.assertEqual(
                client_agent.main(['status', '--config', str(missing)]), 1)
            bad = Path(tmp) / 'bad.json'
            bad.write_text('{not json', encoding='utf-8')
            self.assertEqual(
                client_agent.main(['status', '--config', str(bad)]), 1)


def validated_bundle():
    return agent_bundle.validate_bundle_inputs(
        'https://example.com', {'proj': r'C:\repos\proj'},
        {'unit': {'argv': ['python', '-m', 'unittest'],
                  'timeout_seconds': 120}})


class BundleTest(unittest.TestCase):
    def test_bundle_contents_checksums_and_token_isolation(self):
        files, manifest = agent_bundle.build_bundle_files(
            'agent-0123456789abcdef', TOKEN, validated_bundle())
        expected = {'client_agent.pyz', 'agent-config.json', 'README.md',
                    'MANIFEST.json', 'SHA256SUMS.txt'}
        for command in ('install', 'start', 'stop', 'status', 'uninstall'):
            expected.add('%s-windows.bat' % command)
            expected.add('%s-linux.sh' % command)
        self.assertEqual(set(files), expected)
        # トークンは設定ファイルにだけ入る。
        for name, data in files.items():
            if name != 'agent-config.json':
                self.assertNotIn(TOKEN.encode(), data, name)
        config = json.loads(files['agent-config.json'])
        self.assertEqual(config['token'], TOKEN)
        self.assertEqual(config['workspaces'], {'proj': r'C:\repos\proj'})
        # マニフェスト/チェックサムは設定を除き検証できる。
        self.assertNotIn('agent-config.json',
                         [f['path'] for f in manifest['files']])
        for entry in manifest['files']:
            self.assertEqual(
                entry['sha256'],
                hashlib.sha256(files[entry['path']]).hexdigest())
        sums = files['SHA256SUMS.txt'].decode()
        self.assertNotIn('agent-config.json', sums)
        self.assertIn('client_agent.pyz', sums)
        # スクリプトは固定コマンドのみで引数を転送しない。
        for name, data in files.items():
            if name.endswith(('.bat', '.sh')):
                self.assertNotIn(b'%*', data, name)
                self.assertNotIn(b'"$@"', data, name)

    def test_pyz_is_runnable_zipapp(self):
        files, _ = agent_bundle.build_bundle_files(
            'agent-0123456789abcdef', TOKEN, validated_bundle())
        with zipfile.ZipFile(io.BytesIO(files['client_agent.pyz'][len(
                b'#!/usr/bin/env python3\n'):])) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {'__main__.py', 'agent_common.py', 'shared_text.py',
                 'shared_files.py',
                 'fixed_operations.py',
         'fixed_operations_checks.py',
                 'process_tree.py', 'resident.py', 'resident_runtime.py'})
        with tempfile.TemporaryDirectory() as tmp:
            pyz = Path(tmp) / 'client_agent.pyz'
            pyz.write_bytes(files['client_agent.pyz'])
            proc = subprocess.run(
                [sys.executable, str(pyz), '--self-test'],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(json.loads(proc.stdout)['ok'])
            # 常駐 status も pyz から動く（未登録でも状態を返す）。
            config = Path(tmp) / 'agent-config.json'
            config.write_bytes(files['agent-config.json'])
            proc = subprocess.run(
                [sys.executable, str(pyz), 'status', '--config',
                 str(config)],
                capture_output=True, text=True, timeout=60,
                env={**os.environ, 'HOME': tmp})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn('installed', json.loads(proc.stdout))

    def test_bundle_zip_and_extract_permissions(self):
        files, _ = agent_bundle.build_bundle_files(
            'agent-0123456789abcdef', TOKEN, validated_bundle())
        data = agent_bundle.bundle_zip_bytes(files)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            modes = {info.filename: info.external_attr >> 16
                     for info in archive.infolist()}
        self.assertEqual(
            modes['local-ai-studio-agent/agent-config.json'], 0o600)
        self.assertEqual(
            modes['local-ai-studio-agent/install-linux.sh'], 0o755)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / 'agent'
            written = agent_bundle.extract_bundle_zip(data, dest)
            self.assertIn('agent-config.json', written)
            if os.name == 'posix':
                mode = stat.S_IMODE(
                    (dest / 'agent-config.json').stat().st_mode)
                self.assertEqual(mode, 0o600)
            # 既存設定を黙って上書きしない。
            with self.assertRaises(agent_bundle.BundleError):
                agent_bundle.extract_bundle_zip(data, dest)

    def test_write_refuses_overwrite_and_traversal(self):
        files, _ = agent_bundle.build_bundle_files(
            'agent-0123456789abcdef', TOKEN, validated_bundle())
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / 'agent'
            dest.mkdir()
            (dest / 'agent-config.json').write_text('existing',
                                                    encoding='utf-8')
            with self.assertRaises(agent_bundle.BundleError):
                agent_bundle.write_bundle_files(dest, files)
            self.assertEqual(
                (dest / 'agent-config.json').read_text(encoding='utf-8'),
                'existing')
            with self.assertRaises(agent_bundle.BundleError):
                agent_bundle.write_bundle_files(
                    Path(tmp) / 'x', {'../evil.txt': b'x'})
            # zip 内の脱出メンバーも拒否する。
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, 'w') as archive:
                archive.writestr('../evil.txt', 'x')
            with self.assertRaises(agent_bundle.BundleError):
                agent_bundle.extract_bundle_zip(buffer.getvalue(),
                                                Path(tmp) / 'y')

    def test_invalid_bundle_inputs(self):
        cases = [
            ('http://example.com', {'p': r'C:\repos\p'}, None),
            ('https://example.com', {'p': 'relative'}, None),
            ('https://example.com', {'p': '/tmp/../etc'}, None),
            ('https://example.com', {}, None),
            ('https://example.com', {'bad name': r'C:\repos\p'}, None),
            ('https://example.com', {'p': r'C:\repos\p'},
             {'x': {'argv': ['cmd.exe', '/c', 'dir']}}),
            ('https://example.com', {'p': r'C:\repos\p'},
             {'x': {'argv': []}}),
        ]
        for server_url, workspaces, profiles in cases:
            with self.assertRaises(agent_bundle.BundleError):
                agent_bundle.validate_bundle_inputs(
                    server_url, workspaces, profiles)
        with self.assertRaises(agent_bundle.BundleError) as ctx:
            agent_bundle.build_bundle_files(
                'agent-0123456789abcdef', 'short', validated_bundle())
        self.assertNotIn('short', str(ctx.exception))


class RegisterBundleServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / 'local-ai-studio'
        self.base.mkdir(parents=True)
        self.service = RemoteService(
            self.base, {'development': {'remote': {'agent': {}}}})

    def test_register_bundle_token_only_inside_bundle(self):
        result = self.service.agent_register_bundle(
            'office-pc', 'https://example.com', {'proj': r'C:\repos\proj'})
        self.assertNotIn('token', result)
        self.assertEqual(result['bundle_filename'],
                         'local-ai-studio-agent-%s.zip'
                         % result['agent_id'])
        data = base64.b64decode(result['bundle_base64'])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            config = json.loads(archive.read(
                'local-ai-studio-agent/agent-config.json'))
        self.assertEqual(config['agent_id'], result['agent_id'])
        # バンドル内トークンで実際に認証できる。
        self.assertTrue(self.service.agent_server_for_admin().authenticate(
            result['agent_id'], config['token']))

    def test_invalid_input_registers_nothing(self):
        with self.assertRaises(agent_bundle.BundleError):
            self.service.agent_register_bundle(
                'office-pc', 'http://example.com', {'proj': r'C:\repos\proj'})
        self.assertEqual(self.service.agent_list(), [])

    def test_build_failure_revokes_registration(self):
        with mock.patch.object(agent_bundle, 'build_bundle_files',
                               side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                self.service.agent_register_bundle(
                    'office-pc', 'https://example.com',
                    {'proj': r'C:\repos\proj'})
        agents = self.service.agent_list()
        self.assertEqual(len(agents), 1)
        self.assertIsNotNone(agents[0]['revoked_at'])



class RegisterBundleApiTest(unittest.TestCase):
    """REST入口: 設定変更ゲートを弱めず、監査へトークンを出さない。"""

    def _client(self, client_host):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from studio.integration import install
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name) / 'local-ai-studio'
        (base / 'static').mkdir(parents=True)
        for name in ('remote.html', 'remote.css', 'remote.js',
                     'remote-settings.js', 'dev.html'):
            (base / 'static' / name).write_text('x', encoding='utf-8')
        config = {'models': {},
                  'development': {'enabled': True, 'remote': {}}}
        (base / 'config.json').write_text(json.dumps(config),
                                          encoding='utf-8')

        def db():
            import sqlite3
            conn = sqlite3.connect(':memory:')
            conn.execute('CREATE TABLE vram_measurements'
                         '(id INTEGER PRIMARY KEY, measurement TEXT,'
                         ' created REAL)')
            return conn

        app = FastAPI()
        install(app, db, base, config, ask=None,
                url='http://127.0.0.1:11434')
        return (TestClient(app, client=(client_host, 12345),
                           raise_server_exceptions=False), base)

    def test_bundle_registration_gate_and_audit(self):
        payload = {'name': 'office-pc', 'confirm': True,
                   'bundle': {'server_url': 'https://example.com',
                              'workspaces': {'proj': r'C:\repos\proj'}}}
        # 許可ネットワーク外からはバンドル生成もできない。
        client, _ = self._client('192.168.2.10')
        self.assertEqual(
            client.post('/api/v1/remote/agents', json=payload).status_code,
            403)
        client, base = self._client('127.0.0.1')
        res = client.post('/api/v1/remote/agents', json=payload)
        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertNotIn('token', body)
        data = base64.b64decode(body['bundle_base64'])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            config = json.loads(archive.read(
                'local-ai-studio-agent/agent-config.json'))
        token = config['token']
        # 監査ログにトークンもバンドル本体も残らない。
        log = ''.join(p.read_text(encoding='utf-8') for p in sorted(
            (base.parent / 'runtime').glob(
                'remote-settings-audit-*.jsonl')))
        self.assertIn('agent_registered', log)
        self.assertNotIn(token, log)
        self.assertNotIn(body['bundle_base64'][:40], log)


if __name__ == '__main__':
    unittest.main()
