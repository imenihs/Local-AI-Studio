# 隔離した調査コマンド（実行能力設計 §3.5、設計ID AK・T-15）のテスト。
# 判定と結果の扱いは偽の実行役で、隔離そのものは本物の WSL で確かめる。
import importlib.util
import io
import json
import shutil
import sys
import tarfile
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient

from studio import isolated_exec
from studio.chat_agent import ChatAgentTools
from studio.chat_agent_definitions import allowed_tool_names
from studio.isolated_exec import (
    _CONDITIONS, IsolatedExec, IsolationUnavailable, WslRunner)
from studio.jobs.workspace import JobWorkspaceMixin
from studio.ownership import Scope
from studio.target_descriptor import build_target_descriptors
from tests.switching import switch

ADMIN = Scope('user', owner_id='admin-id', username='owner', role='admin')
OPERATOR = Scope('user', owner_id='op-id', username='member', role='operator')
PASSING = {key: expected for key, expected, _ in _CONDITIONS}


class FakeRunner:
    """送られた内容を覚え、決めた結果を返す。"""

    def __init__(self):
        self.boot = 'boot-1'
        self.probe = dict(PASSING)
        self.left = False
        self.probes = 0
        self.runs = []
        self.reply = {'termination': 'exited', 'exit_code': 0,
                      'seconds': 0.1, 'stdout': 'ok\n', 'stderr': '',
                      'stdout_bytes': 3}

    def launch(self, payload, seconds):
        size = int(payload[:8])
        rest = payload[8 + size:]
        size = int(rest[:8])
        config = json.loads(rest[8:8 + size])
        archive = rest[8 + size:]
        if config['expected_boot'] is None:
            self.probes += 1
            text = ''.join('%s=%s\n' % row for row in self.probe.items())
            return {'termination': 'exited', 'exit_code': 0, 'boot': self.boot,
                    'stdout': text}
        if config['expected_boot'] != self.boot:
            return {'refused': 'environment_changed', 'boot': self.boot}
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            names = sorted(tar.getnames())
        self.runs.append((config, names))
        if isinstance(self.reply, Exception):
            raise self.reply
        return {**self.reply, 'boot': self.boot}

    def leftover(self, marker):
        return self.left


class Jobs(JobWorkspaceMixin):
    def __init__(self, base, config):
        self.base, self.config = base, config


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name, text in (('app.py', 'print("app")\n'),
                           ('lib/util.py', 'VALUE = 1\n'),
                           ('docs/note.md', 'memo\n'),
                           ('config.json', '{"x": 1}'),
                           ('config.local.json', '{"x": 1}'),
                           ('.env', 'X=1'), ('.git/config', 'x'),
                           ('id_rsa', 'x')):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        self.remote = {'allow_isolated_exec': True}
        self.config = {'development': {
            'enabled': True, 'allow_source_read': True,
            'workspaces': {'self': str(self.root)}, 'remote': self.remote}}
        self.runner = FakeRunner()
        self.audit = Mock()
        self.exec = self.build(self.runner)

    def build(self, runner):
        return IsolatedExec(Jobs(self.root, self.config), self.config,
                            audit=self.audit, runner=runner)


class PolicyTest(Base):
    """許可と、隔離が成立しないときの扱い。"""

    def test_disabled_by_default_and_nothing_starts(self):
        for value in ({}, {'allow_isolated_exec': False}):
            self.config['development']['remote'] = value
            with self.assertRaisesRegex(ValueError, '許可されていません'):
                self.exec.run('self', 'ls')
        self.assertEqual((self.runner.probes, self.runner.runs), (0, []))
        self.assertEqual(self.exec.status()['state'], 'disabled')

    def test_source_read_permission_is_also_required(self):
        self.config['development']['allow_source_read'] = False
        with self.assertRaisesRegex(ValueError, 'allow_source_read'):
            self.exec.run('self', 'ls')
        self.assertEqual(self.runner.runs, [])

    def test_any_unmet_condition_refuses_without_running(self):
        for key, expected in PASSING.items():
            if key == 'no_leftover':
                continue
            with self.subTest(key):
                runner = FakeRunner()
                runner.probe[key] = 'pass' if expected == 'block' else 'block'
                target = self.build(runner)
                with self.assertRaisesRegex(ValueError, '実行していません'):
                    target.run('self', 'ls')
                self.assertEqual(runner.runs, [])
                self.assertEqual(target.status()['state'], 'unavailable')

    def test_missing_result_and_leftover_process_count_as_failure(self):
        del self.runner.probe['network']
        check = self.exec.check()
        self.assertFalse(check['ok'])
        self.assertIn('外部への通信', check['reason'])
        self.runner.probe = dict(PASSING)
        self.runner.left = True
        check = self.exec.check()
        self.assertFalse(check['ok'])
        self.assertIn('子プロセス', check['reason'])

    def test_verified_once_then_again_after_wsl_restart(self):
        self.exec.run('self', 'ls')
        self.exec.run('self', 'ls')
        self.assertEqual(self.runner.probes, 1)
        self.runner.boot = 'boot-2'
        self.assertEqual(self.exec.run('self', 'ls')['status'], 'completed')
        self.assertEqual(self.runner.probes, 2)
        self.assertEqual(len(self.runner.runs), 3)
        # 再起動後の環境で成立しなければ、以前の合格を使い回さない。
        self.runner.boot = 'boot-3'
        self.runner.probe['network'] = 'pass'
        with self.assertRaisesRegex(ValueError, '外部への通信'):
            self.exec.run('self', 'ls')
        self.assertEqual(len(self.runner.runs), 3)

    def test_recovers_when_isolation_becomes_available(self):
        self.runner.probe['network'] = 'pass'
        with self.assertRaises(ValueError):
            self.exec.run('self', 'ls')
        self.runner.probe['network'] = 'block'
        self.assertEqual(self.exec.run('self', 'ls')['status'], 'completed')
        self.assertEqual(self.exec.status()['state'], 'ready')

    def test_wsl_missing_is_reported_and_not_replaced(self):
        self.runner.launch = Mock(
            side_effect=IsolationUnavailable('WSLを起動できません'))
        with self.assertRaisesRegex(ValueError, 'WSLを起動できません'):
            self.exec.run('self', 'ls')
        self.assertEqual(self.exec.status()['state'], 'unavailable')

    def test_descriptor_follows_the_verified_state(self):
        def capability():
            rows = build_target_descriptors(
                {}, ('self',), isolated=self.exec.status())
            row = next(r for r in rows if 'self' in json.dumps(r))
            return next(c for c in row['capabilities']
                        if c.get('operation') == 'exec.inspect'
                        or 'exec.inspect' in c.values())
        before = capability()
        self.exec.check()
        self.assertNotEqual(before, capability())
        self.assertIs(capability()['available'], True)
        self.assertNotIn('checked_on_use', capability())
        self.assertIs(before['available'], False)
        # 使えないのではなく、頼まれたときに確かめる（画面の書き分けに使う）。
        self.assertIs(before['checked_on_use'], True)


class RequestTest(Base):
    """渡すファイル・入力の検査・結果の区別・監査。"""

    def test_only_readable_sources_are_copied(self):
        result = self.exec.run('self', 'ls')
        names = self.runner.runs[0][1]
        self.assertEqual(names, ['app.py', 'docs/note.md', 'lib/util.py'])
        self.assertEqual(result['source']['files'], 3)
        self.assertTrue(result['source']['complete'])

    def test_paths_narrow_the_copy_but_cannot_widen_it(self):
        self.exec.run('self', 'ls', ['lib', 'app.py'])
        self.assertEqual(self.runner.runs[0][1], ['app.py', 'lib/util.py'])
        for paths in (['.env'], ['config.json'], ['../x'], ['.git'],
                      ['li'], [], 'lib', [1], ['/']):
            with self.subTest(paths), self.assertRaises(ValueError):
                self.exec.run('self', 'ls', paths)
        self.assertEqual(len(self.runner.runs), 1)

    def test_files_not_copied_are_reported_by_type_only(self):
        # 黙って落とすと、モデルが足りない件数を正しい総数として答える。
        (self.root / 'lib' / 'config.py').write_text('X = 1\n', encoding='utf-8')
        (self.root / 'lib' / 'password_note.txt').write_text(
            'x', encoding='utf-8')
        value = self.exec.run('self', 'ls', ['lib'])
        self.assertEqual(value['source']['not_copied'],
                         {'.py': 1, '.txt': 1})
        self.assertIn('.py 1件', value['note'])
        self.assertEqual(value['stdout_lines'],
                         len(value['stdout'].splitlines()))
        self.assertNotIn('password', json.dumps(value))
        self.assertEqual(self.runner.runs[-1][1], ['lib/util.py'])
        # 範囲の外の分は数えない。全部写せたときは注記を出さない。
        value = self.exec.run('self', 'ls', ['docs'])
        self.assertEqual(value['source']['not_copied'], {})
        self.assertTrue(value['source']['complete'])
        self.assertNotIn('note', value)

    def test_a_zero_from_a_file_that_was_not_copied_is_not_an_answer(self):
        # grep data/*.json | wc -l は、写していなければ「0」で正常に終わる。
        self.runner.reply = {**self.runner.reply, 'stdout': '0\n', 'stderr':
                             'grep: data/a.json: No such file or directory\n'}
        note = self.exec.run('self', 'grep x data/a.json | wc -l')['note']
        self.assertLess(note.index('「0件」「無い」と結論せず'),
                        note.index('読ませない決まり'))
        self.runner.reply = {**self.runner.reply, 'stderr': ''}
        self.assertNotIn('結論せず', self.exec.run('self', 'true')['note'])

    def test_paths_written_from_the_mount_point_mean_the_same_place(self):
        # 実モデルは、写しの置き場所として伝えた /work をそのまま書いてくる。
        whole = self.exec.run('self', 'ls')['source']
        for same in (['/work'], ['/work/']):
            self.assertEqual(self.exec.run('self', 'ls', same)['source'],
                             whole)
        name = self.exec._source('self', None)[0][0][0]
        entries, _ = self.exec._source('self', ['/work/' + name])
        self.assertEqual([entry[0] for entry in entries], [name])
        # 読めないものは、この書き方でも読めない。間違いには直し方を返す。
        for paths in (['/work/.env'], ['/work/../x'], ['/'], ['/etc'],
                      ['work']):
            with self.subTest(paths), \
                    self.assertRaisesRegex(ValueError, 'paths を省略'):
                self.exec.run('self', 'ls', paths)
        with self.assertRaisesRegex(ValueError, '登録名'):
            self.exec.run('studio', 'ls')

    def test_invalid_input_is_refused_before_start(self):
        for command in ('', '  ', None, 3, 'a\0b', 'x' * 8001):
            with self.subTest(str(command)[:5]), self.assertRaises(ValueError):
                self.exec.run('self', command)
        for seconds in (0, 121, -1, 1.5, '5', True):
            with self.subTest(seconds), self.assertRaises(ValueError):
                self.exec.run('self', 'ls', timeout_seconds=seconds)
        with self.assertRaises(ValueError):
            self.exec.run('unknown', 'ls')
        self.assertEqual(self.runner.runs, [])

    def test_time_limit_is_capped_by_the_caller(self):
        result = self.exec.run('self', 'ls', timeout_seconds=100,
                               max_seconds=20)
        self.assertEqual(result['time_limit_seconds'], 20)
        self.assertEqual(self.runner.runs[0][0]['seconds'], 20)

    def test_oversized_source_is_refused(self):
        with unittest.mock.patch.object(isolated_exec, 'MAX_SOURCE_BYTES', 5):
            with self.assertRaisesRegex(ValueError, 'paths で範囲'):
                self.exec.run('self', 'ls')

    def test_outcomes_are_not_reported_as_success(self):
        base = dict(self.runner.reply)
        self.runner.reply = {**base, 'exit_code': 3}
        result = self.exec.run('self', 'false')
        self.assertEqual((result['status'], result['exit_code']),
                         ('completed', 3))
        self.runner.reply = {**base, 'termination': 'time_limit',
                             'exit_code': None}
        result = self.exec.run('self', 'sleep 99')
        self.assertEqual((result['status'], result['cleanup']),
                         ('time_limit', 'terminated'))
        self.runner.reply = {'termination': 'unknown', 'exit_code': None}
        result = self.exec.run('self', 'x')
        self.assertEqual((result['status'], result['cleanup']),
                         ('unknown', 'unknown'))
        self.assertIsNone(result['exit_code'])
        self.runner.reply = {**base, 'stdout_truncated': True}
        result = self.exec.run('self', 'cat x')
        self.assertTrue(result['stdout_truncated'])
        self.assertIn('先頭だけ', result['note'])

    def test_output_is_masked_and_command_is_summarized_in_audit(self):
        secret = 'password=' + 'abcd' * 4
        self.runner.reply['stdout'] = secret
        result = self.exec.run('self', 'echo ' + 'y' * 900)
        self.assertNotIn('abcd' * 4, result['stdout'])
        event = self.audit.record.call_args
        self.assertEqual(event.args, ('isolated_exec', 'exec.inspect'))
        self.assertEqual(event.kwargs['target'], 'workspace:self')
        self.assertIn('sha256=', event.kwargs['detail'])
        self.assertLess(len(event.kwargs['detail']), 300)

    def test_parallel_limit_is_released_after_failure(self):
        self.runner.reply = IsolationUnavailable('途中で失敗')
        for _ in range(isolated_exec.MAX_PARALLEL + 1):
            with self.assertRaisesRegex(ValueError, '途中で失敗'):
                self.exec.run('self', 'ls')


class ChatTest(Base):
    """チャットのツール。"""

    def test_tool_is_offered_only_while_enabled(self):
        for scope in (ADMIN, OPERATOR):
            self.assertIn('run_isolated_command',
                          allowed_tool_names(scope, self.config))
        self.remote['allow_isolated_exec'] = False
        for scope in (ADMIN, OPERATOR):
            self.assertNotIn('run_isolated_command',
                             allowed_tool_names(scope, self.config))

    def test_runs_in_allowed_workspace_within_the_tool_time_limit(self):
        self.config['development']['workspaces']['project'] = str(self.root)
        jobs = Jobs(self.root, self.config)
        jobs.isolated = self.exec
        grants = Mock()
        grants.list_for.return_value = ['self']
        tools = ChatAgentTools(jobs, Mock(), grants, SimpleNamespace(
            remote=self.remote), self.config)
        turn = {'chat_id': 'c', 'user_text': '調べて', 'turn_id': 't'}
        result = tools.execute(
            OPERATOR, 'run_isolated_command',
            {'workspace': 'self', 'command': 'ls', 'timeout_seconds': 100},
            turn)
        self.assertEqual(result['status'], 'completed', result)
        # 既定のツール上限30秒より手前で終わる。
        self.assertEqual(self.runner.runs[0][0]['seconds'], 20)
        refused = tools.execute(
            OPERATOR, 'run_isolated_command',
            {'workspace': 'project', 'command': 'ls'}, turn)
        self.assertIn('error', refused)
        self.assertEqual(len(self.runner.runs), 1)


class EntryTest(unittest.TestCase):
    """MCP・設定APIを通した確認（実行役だけを偽物に替える）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve() / 'local-ai-studio'
        self.base.mkdir()
        src = Path(__file__).parents[1]
        shutil.copy2(src / 'app.py', self.base / 'app.py')
        # 設定の保存後はファイルから読み直されるので、前提もファイルに書く。
        config = json.loads(
            (src / 'config.json').read_text(encoding='utf-8-sig'))
        config['development'].update(
            enabled=True, allow_source_read=True,
            workspaces={'self': str(self.base)})
        (self.base / 'config.json').write_text(
            json.dumps(config), encoding='utf-8')
        spec = importlib.util.spec_from_file_location(
            'isolated_entry_' + str(time.time_ns()), self.base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        self.addCleanup(sys.modules.pop, spec.name, None)
        self.runner = FakeRunner()
        with unittest.mock.patch.object(isolated_exec, 'WslRunner',
                                        lambda: self.runner):
            spec.loader.exec_module(self.m)
        self.client = TestClient(self.m.app, client=('127.0.0.1', 50000))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.client.headers.update(
            {'Authorization': 'Bearer ' + self.m.API_KEY})

    def call(self, args):
        result = self.client.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
                'name': 'run_isolated_command', 'arguments': args}}
        ).json()['result']
        return result['isError'], json.loads(result['content'][0]['text'])

    def enable(self):
        remote = self.client.get('/api/v1/remote/settings').json()['remote']
        self.assertIs(remote['allow_isolated_exec'], False)  # 既定は無効
        remote['allow_isolated_exec'] = True
        # 共有キーの保存では増やせない。キーを持つAIが、自分に許可しないように。
        saved = self.client.put('/api/v1/remote/settings', json={
            'confirm': True, 'remote': remote})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertIs(saved.json()['remote']['allow_isolated_exec'], False)
        switch(self.m, 'allow_isolated_exec')

    def test_refused_until_enabled_in_settings_then_runs(self):
        error, body = self.call({'command': 'ls'})
        self.assertTrue(error)
        self.assertEqual(self.runner.runs, [])
        self.enable()
        error, body = self.call({'command': 'ls'})
        self.assertFalse(error, body)
        self.assertEqual(body['status'], 'completed')
        self.assertIn('app.py', self.runner.runs[0][1])
        status = self.client.get('/api/v1/remote/status').json()
        self.assertEqual(status['isolated_exec']['state'], 'ready')

    def test_operation_deny_stops_it_before_it_starts(self):
        self.enable()
        self.m.CONFIG['development']['capability_resource_operations'] = {
            'workspace:self': {'exec.inspect': False}}
        for args in ({'command': 'ls'},
                     {'command': 'ls', 'workspace': 'self'}):
            self.assertTrue(self.call(args)[0])
        self.assertEqual((self.runner.probes, self.runner.runs), (0, []))

    def test_check_works_before_enabling_and_only_from_allowed_network(self):
        url = '/api/v1/remote/isolated-exec/check'
        body = self.client.post(url).json()
        self.assertEqual(body['state'], 'disabled')
        self.assertTrue(body['last_check']['ok'])
        outside = TestClient(self.m.app, client=('203.0.113.9', 50000))
        outside.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})
        self.assertEqual(outside.post(url).status_code, 403)
        self.assertEqual(self.runner.probes, 1)


def _isolation_missing():
    """本物で試せない理由。試せるなら None。"""
    if sys.platform != 'win32' or not shutil.which('wsl.exe'):
        return 'WSL がない'
    try:
        check = IsolatedExec(None, {}).check()
    except Exception as error:
        return 'WSL を確認できない: %s' % error
    # 条件の一部だけが不成立なら環境の都合ではないので、スキップせず落とす。
    return None if check['conditions'] else check['reason']


class RealIsolationTest(Base):
    """本物の WSL で、隔離と後始末を確かめる。"""

    @classmethod
    def setUpClass(cls):
        reason = _isolation_missing()
        if reason:
            raise unittest.SkipTest(reason)

    def setUp(self):
        super().setUp()
        self.exec = self.build(WslRunner())

    def test_every_condition_holds(self):
        check = self.exec.check()
        self.assertTrue(check['ok'], check['reason'])
        self.assertEqual(len(check['conditions']), len(_CONDITIONS))

    def test_command_reads_the_copy_and_cannot_change_the_original(self):
        result = self.exec.run(
            'self', 'python3 -c "import lib.util as u; print(u.VALUE)";'
            ' echo broken > app.py; rm -rf lib; ls -A; exit 5')
        self.assertEqual((result['status'], result['exit_code']),
                         ('completed', 5), result)
        self.assertEqual(result['stdout'].split(),
                         ['1', 'app.py', 'docs', 'lib'])
        self.assertIn('Read-only', result['stderr'])
        self.assertEqual((self.root / 'app.py').read_text(encoding='utf-8'),
                         'print("app")\n')
        self.assertTrue((self.root / 'lib/util.py').is_file())

    def test_time_limit_output_limit_and_background_processes(self):
        started = time.monotonic()
        mark = '8%09d' % (time.time_ns() % 1_000_000_000)
        result = self.exec.run('self', 'sleep %s & sleep 60' % mark,
                               timeout_seconds=1)
        self.assertEqual(result['status'], 'time_limit', result)
        self.assertLess(time.monotonic() - started, 30)
        self.assertFalse(self.exec.runner.leftover(mark))
        result = self.exec.run('self', 'yes', timeout_seconds=1)
        self.assertTrue(result['stdout_truncated'])
        self.assertEqual(len(result['stdout']), isolated_exec.OUTPUT_LIMIT)


if __name__ == '__main__':
    unittest.main()
