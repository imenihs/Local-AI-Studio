"""A方式（SSH）のworktree自動破棄（cleanup_expired_worktrees）のテスト。

確認すること:
- 明示操作で、保持期限切れ・変更なし・実行中でないworktreeだけが消える。
  期限内・dirty・locked・未登録・symlink・想定外名・現在ジョブ・実行中は
  理由付きで残り、実行中プロセスは止められない。
- create_worktree時に自動で掃除され、結果が data.worktree_cleanup に
  明示される。掃除の部分失敗で作成は止まらないが、失敗は隠れない。
- 保持日数は個別設定→全体設定→既定7日の順で決まり、不正値は明示
  エラーになる。呼び出し側は保持日数を指定できない。
- 削除失敗・判定不能は成功扱いにせず、未実施（not_executed）と区別する。

実SSHは使わない。transportフェイク経由で対象PC側スクリプトを
ローカルgitに対して実際に走らせる。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from studio.remote_agent import REMOTE_AGENT_SCRIPT
from studio.remote_ops import (AuditLog, OpRequest, OpStatus, Operation,
                               RemoteOpError, plan_for_requests)
from studio.remote_service import RemoteService
from studio.remote_settings import SettingsError, validate_remote_settings
from studio.ssh_executor import SshExecutor, SshTargetConfig, TransportResult
from tests.static_text import read_static

DAY = 86400


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args],
                          capture_output=True, text=True, check=True).stdout


def backdate_tree(root, when):
    """配下すべてのmtimeを when へ戻す（深い順にディレクトリも）。"""
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            os.utime(Path(dirpath) / name, (when, when))
        os.utime(dirpath, (when, when))


def load_agent(config):
    """エージェントスクリプトを同一プロセスで読み込み Agent を返す。"""
    namespace = {'__name__': 'remote_agent_under_test'}
    exec(compile(REMOTE_AGENT_SCRIPT, 'remote_agent', 'exec'), namespace)
    return namespace, namespace['Agent'](config)


# 対象PC（POSIX）の実走行模擬。remote_rootへローカル一時パスを渡すため、
# WindowsパスはPOSIXパス検証で拒否される。製品側の検証は緩めず、
# Windowsでは未実施として明示し、POSIX環境で実行する。
@unittest.skipUnless(os.name == 'posix',
                     'POSIX SSH target integration: must run separately '
                     'on Linux; not verified on Windows')
@unittest.skipUnless(shutil.which('git'), 'git not installed')
class SshWorktreeCleanupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'project'
        self.root.mkdir()
        git(self.root, 'init', '-q', '-b', 'main')
        git(self.root, 'config', 'user.name', 'Tester')
        git(self.root, 'config', 'user.email', 'tester@example.invalid')
        git(self.root, 'config', 'commit.gpgsign', 'false')
        (self.root / 'a.py').write_text('VALUE = 1\n', encoding='utf-8')
        # 追跡済み .pyc: __pycache__配下でも実変更として扱う確認用。
        pycache = self.root / '__pycache__'
        pycache.mkdir()
        (pycache / 'tracked.pyc').write_bytes(b'tracked\n')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-qm', '初期コミット')
        self.head = git(self.root, 'rev-parse', 'HEAD').strip()
        self.worktrees = self.base / 'worktrees'
        self.worktrees.mkdir()
        key = self.base / 'id_ed25519'
        key.write_text('dummy-not-a-real-key\n', encoding='utf-8')
        os.chmod(key, 0o600)
        self.key_path = str(key)
        self.now0 = time.time()

    # --- 補助 -----------------------------------------------------------
    def make_executor(self, retention=7, audit=None):
        def local_transport(argv, stdin_bytes, timeout):
            proc = subprocess.run([sys.executable, '-'], input=stdin_bytes,
                                  capture_output=True, timeout=timeout)
            return TransportResult(proc.returncode, proc.stdout, proc.stderr)
        config = SshTargetConfig(
            name='local-test', host='127.0.0.1', user='tester',
            key_path=self.key_path, remote_root=str(self.root),
            worktree_root=str(self.worktrees), allowed=True,
            worktree_retention_days=retention)
        return SshExecutor(config, transport=local_transport,
                           audit=audit if audit is not None else AuditLog())

    def agent_config(self, retention=7):
        return {'remote_root': str(self.root),
                'worktree_root': str(self.worktrees),
                'test_profiles': {},
                'worktree_retention_days': retention}

    def add_worktree(self, job_id, age_days):
        """agentが作った体裁（状態ファイル付き）でworktreeを用意する。"""
        path = self.worktrees / job_id
        git(self.root, 'worktree', 'add', '--detach', '-q',
            str(path), self.head)
        state = self.worktrees / f'.las-job-{job_id}.json'
        state.write_text(json.dumps({
            'job_id': job_id, 'base_sha': self.head, 'phase': 'created',
            'applied': {}, 'pending': {},
            'updated': self.now0 - age_days * DAY}), encoding='utf-8')
        backdate_tree(path, self.now0 - age_days * DAY)
        os.utime(state, (self.now0 - age_days * DAY,) * 2)
        return path

    def reasons(self, skipped):
        return {s['job_id']: s['reason'] for s in skipped}

    # --- 明示操作 ---------------------------------------------------------
    def test_explicit_cleanup_removes_only_expired_clean(self):
        expired = self.add_worktree('expired', 8)
        generated = self.add_worktree('generated', 30)
        # 検査の生成物だけが残っているものは消える。
        cache = generated / 'sub' / '__pycache__'
        cache.mkdir(parents=True)
        (cache / 'b.pyc').write_bytes(b'generated\n')
        backdate_tree(generated, self.now0 - 30 * DAY)
        recent = self.add_worktree('recent', 6)
        dirty = self.add_worktree('dirty', 30)
        (dirty / 'a.py').write_text('VALUE = 2\n', encoding='utf-8')
        backdate_tree(dirty, self.now0 - 30 * DAY)
        tracked_pyc = self.add_worktree('trackedpyc', 30)
        (tracked_pyc / '__pycache__' / 'tracked.pyc').write_bytes(b'changed\n')
        backdate_tree(tracked_pyc, self.now0 - 30 * DAY)
        locked = self.add_worktree('locked', 30)
        git(self.root, 'worktree', 'lock', str(locked))
        backdate_tree(locked, self.now0 - 30 * DAY)
        current = self.add_worktree('current', 30)
        # 実行中の3形態: ジョブロック・検査ロック・検査pid。
        job_running = self.add_worktree('jobrunning', 30)
        (self.worktrees / '.las-job-jobrunning.lock').write_text(
            json.dumps({'pid': os.getpid(), 'started': self.now0}),
            encoding='utf-8')
        check_running = self.add_worktree('checkrunning', 30)
        (self.worktrees / '.las-check-checkrunning.lock').write_text(
            json.dumps({'pid': os.getpid(), 'started': self.now0}),
            encoding='utf-8')
        pid_running = self.add_worktree('pidrunning', 30)
        sleeper = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(30)'])
        self.addCleanup(lambda: (sleeper.kill(), sleeper.wait()))
        (self.worktrees / '.las-check-pidrunning.json').write_text(
            json.dumps({'pid': sleeper.pid, 'pgid': sleeper.pid}),
            encoding='utf-8')
        unregistered = self.worktrees / 'unregistered'
        unregistered.mkdir()
        (unregistered / 'keep.txt').write_text('keep\n', encoding='utf-8')
        backdate_tree(unregistered, self.now0 - 30 * DAY)
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'keep.txt').write_text('keep\n', encoding='utf-8')
        backdate_tree(outside, self.now0 - 30 * DAY)
        link = self.worktrees / 'linkjob'
        try:
            link.symlink_to(outside, target_is_directory=True)
            has_link = True
        except OSError:
            has_link = False  # symlinkが作れない環境ではこの確認を省く
        bad_name = self.worktrees / 'bad name'
        bad_name.mkdir()
        backdate_tree(bad_name, self.now0 - 30 * DAY)
        (self.worktrees / 'plainfile').write_text('x\n', encoding='utf-8')

        executor = self.make_executor()
        result = executor.cleanup_expired_worktrees(job_id='current')
        self.assertTrue(result.succeeded, result.error_message)
        self.assertEqual(result.data['retention_days'], 7)
        self.assertEqual(sorted(result.data['removed']),
                         ['expired', 'generated'])
        reasons = self.reasons(result.data['skipped'])
        self.assertEqual(reasons['recent'], 'within_retention')
        self.assertEqual(reasons['dirty'], 'dirty')
        self.assertEqual(reasons['trackedpyc'], 'dirty')
        self.assertEqual(reasons['locked'], 'locked')
        self.assertEqual(reasons['current'], 'active')
        self.assertEqual(reasons['jobrunning'], 'running')
        self.assertEqual(reasons['checkrunning'], 'running')
        self.assertEqual(reasons['pidrunning'], 'running')
        self.assertEqual(reasons['unregistered'], 'unregistered')
        if has_link:
            self.assertEqual(reasons['linkjob'], 'symlink')
        self.assertEqual(reasons['bad name'], 'unexpected_name')
        self.assertEqual(reasons['plainfile'], 'not_a_worktree_dir')
        self.assertFalse(expired.exists())
        self.assertFalse(generated.exists())
        for kept in (recent, dirty, tracked_pyc, locked, current,
                     job_running, check_running, pid_running,
                     unregistered, outside, bad_name):
            self.assertTrue(kept.exists(), kept)
        # 自動破棄は実行中検査を止めない（remove_worktreeとの違い）。
        self.assertIsNone(sleeper.poll())
        # 既存作業ツリーは不変。
        self.assertEqual((self.root / 'a.py').read_text(encoding='utf-8'),
                         'VALUE = 1\n')
        self.assertEqual(git(self.root, 'rev-parse', 'HEAD').strip(),
                         self.head)
        # 現在ジョブ指定が無ければ current も期限切れとして消える。
        audit = AuditLog()
        result = self.make_executor(audit=audit).cleanup_expired_worktrees()
        self.assertTrue(result.succeeded, result.error_message)
        self.assertEqual(result.data['removed'], ['current'])
        self.assertFalse(current.exists())
        # 何を消したかが監査ログに残る。
        finished = [e for e in audit.entries if e['event'] == 'finished']
        self.assertIn("removed=['current']", finished[-1]['detail'])
        self.assertIn('retention_days=7', finished[-1]['detail'])

    def test_not_executed_and_invalid_agent_config(self):
        # 隔離ルートが無い場合は未実施であり、成功とは言わない。
        shutil.rmtree(self.worktrees)
        result = self.make_executor().cleanup_expired_worktrees()
        self.assertEqual(result.status, OpStatus.NOT_EXECUTED)
        self.assertFalse(result.succeeded)
        self.assertEqual(result.data['removed'], [])
        self.assertEqual(result.data['retention_days'], 7)
        # 設定の保持日数が不正なら何も消さず明示拒否する。
        self.worktrees.mkdir()
        expired = self.add_worktree('expired', 30)
        _, agent = load_agent(self.agent_config(retention=0))
        out = agent.op_cleanup_expired_worktrees({})
        self.assertEqual(out['status'], 'refused')
        self.assertEqual(out['data']['removed'], [])
        self.assertIsNone(out['data']['retention_days'])
        self.assertTrue(expired.exists())

    def test_remove_and_status_failure_are_explicit(self):
        expired = self.add_worktree('expired', 30)
        _, agent = load_agent(self.agent_config())
        original_git = agent.git

        def failing_remove(root, *args, **kwargs):
            if args[:2] == ('worktree', 'remove'):
                return 1, '', 'simulated remove failure'
            return original_git(root, *args, **kwargs)
        agent.git = failing_remove
        out = agent.op_cleanup_expired_worktrees({})
        self.assertEqual(out['status'], 'failed')
        self.assertEqual(out['data']['removed'], [])
        self.assertEqual(self.reasons(out['data']['skipped'])['expired'],
                         'remove_failed')
        self.assertIn('expired:remove_failed', out['error_message'])
        self.assertTrue(expired.exists())

        def failing_status(root, *args, **kwargs):
            if args and args[0] == 'status':
                return 1, '', 'simulated status failure'
            return original_git(root, *args, **kwargs)
        agent.git = failing_status
        out = agent.op_cleanup_expired_worktrees({})
        self.assertEqual(out['status'], 'failed')
        self.assertEqual(self.reasons(out['data']['skipped'])['expired'],
                         'status_unknown')
        self.assertTrue(expired.exists())

    def test_state_activity_unknown_and_main_worktree_kept(self):
        bad_state = self.add_worktree('badstate', 30)
        (self.worktrees / '.las-job-badstate.json').write_text(
            '{broken', encoding='utf-8')
        _, agent = load_agent(self.agent_config())
        out = agent.op_cleanup_expired_worktrees({})
        self.assertEqual(out['status'], 'failed')
        self.assertEqual(self.reasons(out['data']['skipped'])['badstate'],
                         'state_unknown')
        self.assertTrue(bad_state.exists())
        # 走査上限超過は判定不能として消さない。
        namespace, agent = load_agent(self.agent_config())
        namespace['CLEANUP_SCAN_LIMIT'] = 1
        clean = self.add_worktree('cleanold', 30)
        out = agent.op_cleanup_expired_worktrees({})
        self.assertEqual(out['status'], 'failed')
        self.assertEqual(self.reasons(out['data']['skipped'])['cleanold'],
                         'activity_unknown')
        self.assertTrue(clean.exists())
        # 本体リポジトリが隔離ルート直下にあっても消さない。
        main_root = self.worktrees / 'mainrepo'
        main_root.mkdir()
        git(main_root, 'init', '-q', '-b', 'main')
        git(main_root, 'config', 'user.name', 'Tester')
        git(main_root, 'config', 'user.email', 'tester@example.invalid')
        (main_root / 'a.py').write_text('VALUE = 1\n', encoding='utf-8')
        git(main_root, 'add', '.')
        git(main_root, 'commit', '-qm', '初期コミット')
        backdate_tree(main_root, self.now0 - 30 * DAY)
        _, agent = load_agent({
            'remote_root': str(main_root),
            'worktree_root': str(self.worktrees), 'test_profiles': {},
            'worktree_retention_days': 7})
        out = agent.op_cleanup_expired_worktrees({})
        self.assertEqual(self.reasons(out['data']['skipped'])['mainrepo'],
                         'main_worktree')
        self.assertTrue(main_root.exists())

    # --- 自動契機 ---------------------------------------------------------
    def test_auto_cleanup_on_create(self):
        expired = self.add_worktree('oldjob', 30)
        dirty = self.add_worktree('dirtyold', 30)
        (dirty / 'a.py').write_text('VALUE = 2\n', encoding='utf-8')
        backdate_tree(dirty, self.now0 - 30 * DAY)
        executor = self.make_executor()
        executor.repo_state(job_id='newjob')
        created = executor.create_worktree('newjob')
        self.assertTrue(created.succeeded, created.error_message)
        cleanup = created.data['worktree_cleanup']
        self.assertEqual(cleanup['status'], 'succeeded')
        self.assertEqual(cleanup['removed'], ['oldjob'])
        self.assertEqual(cleanup['retention_days'], 7)
        self.assertEqual(self.reasons(cleanup['skipped'])['dirtyold'],
                         'dirty')
        self.assertFalse(expired.exists())
        self.assertTrue(dirty.exists())
        self.assertTrue((self.worktrees / 'newjob').is_dir())

    def test_auto_cleanup_partial_failure_does_not_block_create(self):
        expired = self.add_worktree('oldjob', 30)
        _, agent = load_agent(self.agent_config())
        original_git = agent.git

        def failing_remove(root, *args, **kwargs):
            if args[:2] == ('worktree', 'remove'):
                return 1, '', 'simulated remove failure'
            return original_git(root, *args, **kwargs)
        agent.git = failing_remove
        out = agent.op_create_worktree(
            {'job_id': 'newjob', 'base_sha': self.head})
        # 作成は成功するが、掃除の失敗は結果に明示される。
        self.assertEqual(out['status'], 'succeeded')
        cleanup = out['data']['worktree_cleanup']
        self.assertEqual(cleanup['status'], 'failed')
        self.assertEqual(cleanup['removed'], [])
        self.assertEqual(self.reasons(cleanup['skipped'])['oldjob'],
                         'remove_failed')
        self.assertIn('partially failed', cleanup['error_message'])
        self.assertTrue(expired.exists())
        self.assertTrue((self.worktrees / 'newjob').is_dir())

    def test_create_failure_reports_cleanup(self):
        expired = self.add_worktree('oldjob', 30)
        dup = self.add_worktree('dup', 0)
        (dup / 'a.py').write_text('VALUE = 9\n', encoding='utf-8')
        _, agent = load_agent(self.agent_config())
        namespace_refused = None
        try:
            agent.op_create_worktree(
                {'job_id': 'dup', 'base_sha': self.head})
        except Exception as e:  # Refused（スクリプト内定義）
            namespace_refused = e
        self.assertIsNotNone(namespace_refused)
        self.assertIn('worktree_cleanup', str(namespace_refused))
        self.assertIn('oldjob', str(namespace_refused))
        self.assertFalse(expired.exists())
        self.assertTrue(dup.exists())

    # --- 保持日数の指定不可・設定解決 --------------------------------------
    def test_caller_cannot_specify_retention(self):
        for params in ({'retention_days': 1},
                       {'worktree_retention_days': 1},
                       {'now': 0}):
            with self.assertRaises(RemoteOpError, msg=repr(params)):
                OpRequest(Operation.CLEANUP_EXPIRED_WORKTREES,
                          params=params).validate()
        with self.assertRaises(RemoteOpError):
            OpRequest(Operation.CREATE_WORKTREE, job_id='job1',
                      base_sha=self.head,
                      params={'worktree_retention_days': 1}).validate()
        # クライアント側で拒否され、送信されない。
        executor = self.make_executor()
        result = executor.execute(OpRequest(
            Operation.CLEANUP_EXPIRED_WORKTREES,
            params={'retention_days': 1}))
        self.assertEqual(result.status, OpStatus.REFUSED)
        # クライアントを迂回して対象PC側へ直接送っても拒否される。
        expired = self.add_worktree('expired', 30)
        request = {'operation': 'cleanup_expired_worktrees',
                   'job_id': None, 'base_sha': None,
                   'params': {'retention_days': 1}, 'files': []}
        payload = ('AGENT_CONFIG_JSON = %r\nREQUEST_JSON = %r\n'
                   % (json.dumps(self.agent_config()),
                      json.dumps(request)))
        proc = subprocess.run([sys.executable, '-'],
                              input=(payload + REMOTE_AGENT_SCRIPT).encode(),
                              capture_output=True, timeout=30)
        body = json.loads(proc.stdout.decode().strip().splitlines()[-1])
        self.assertEqual(body['status'], 'refused')
        self.assertTrue(expired.exists())

    def test_config_resolution_global_individual_invalid(self):
        target = {'host': '192.168.1.50', 'user': 'dev',
                  'key_file': '/tmp/key', 'project_root': '/srv/proj',
                  'allowed': True}
        app_base = self.base / 'app'
        app_base.mkdir()

        def service(remote):
            return RemoteService(app_base, {'development': {'remote': {
                'allow_ssh': True, 'ssh_targets': {'t': target},
                **remote}}})
        # 全体設定が効く。
        executor = service({'worktree_retention_days': 30}).ssh_executor('t')
        self.assertEqual(executor.config.worktree_retention_days, 30)
        self.assertEqual(
            executor.config.agent_config()['worktree_retention_days'], 30)
        # 個別指定が全体より優先される。
        target_with = {**target, 'worktree_retention_days': 3}
        svc = RemoteService(app_base, {'development': {'remote': {
            'allow_ssh': True, 'worktree_retention_days': 30,
            'ssh_targets': {'t': target_with}}}})
        self.assertEqual(svc.ssh_executor('t').config.worktree_retention_days,
                         3)
        # どちらも無ければ既定7日。
        self.assertEqual(service({}).ssh_executor('t')
                         .config.worktree_retention_days, 7)
        # 不正値は全体・個別とも明示エラー（黙って既定値にしない）。
        with self.assertRaises(ValueError):
            service({'worktree_retention_days': '7'}).ssh_executor('t')
        svc = RemoteService(app_base, {'development': {'remote': {
            'allow_ssh': True,
            'ssh_targets': {'t': {**target, 'worktree_retention_days': 0}}}}})
        with self.assertRaises(ValueError):
            svc.ssh_executor('t')
        # 設定保存: 個別指定がある場合だけ残り、不正値は弾かれる。
        remote = validate_remote_settings(
            {'ssh_targets': {'t': target_with}})
        self.assertEqual(remote['ssh_targets']['t']['worktree_retention_days'],
                         3)
        remote = validate_remote_settings({'ssh_targets': {'t': target}})
        self.assertNotIn('worktree_retention_days', remote['ssh_targets']['t'])
        for bad in (0, '7', True, 3651):
            with self.assertRaises(SettingsError, msg=repr(bad)):
                validate_remote_settings({'ssh_targets': {'t': {
                    **target, 'worktree_retention_days': bad}}})

    def test_retention_days_effect_and_boundary(self):
        path = self.add_worktree('oldish', 8)
        result = self.make_executor(retention=30) \
            .cleanup_expired_worktrees()
        self.assertTrue(result.succeeded, result.error_message)
        self.assertEqual(result.data['removed'], [])
        self.assertEqual(result.data['retention_days'], 30)
        self.assertTrue(path.exists())
        result = self.make_executor(retention=3).cleanup_expired_worktrees()
        self.assertEqual(result.data['removed'], ['oldish'])
        self.assertFalse(path.exists())
        # ちょうど保持日数は保持し、超過したら消える。
        boundary = self.add_worktree('boundary', 7)
        _, agent = load_agent(self.agent_config())
        out = agent._cleanup_expired_worktrees(now=self.now0)
        self.assertEqual(self.reasons(out['data']['skipped'])['boundary'],
                         'within_retention')
        self.assertTrue(boundary.exists())
        out = agent._cleanup_expired_worktrees(now=self.now0 + 60)
        self.assertEqual(out['data']['removed'], ['boundary'])
        self.assertFalse(boundary.exists())

    def test_planning_and_ui_mentions(self):
        plan = plan_for_requests(
            [OpRequest(Operation.CLEANUP_EXPIRED_WORKTREES, job_id='job1')],
            target='t')
        step = plan.to_dict()['steps'][0]
        self.assertEqual(step['operation'], 'cleanup_expired_worktrees')
        self.assertEqual(step['impact'], 'write-isolated')
        self.assertFalse(step['mutates_existing_tree'])
        static = Path(__file__).resolve().parent.parent / 'static'
        html = (static / 'remote.html').read_text(encoding='utf-8')
        self.assertIn('cleanup_expired_worktrees', html)
        self.assertIn('set-ssh-retention', html)
        js = read_static('remote-settings.js')
        self.assertIn('worktree_retention_days', js)


if __name__ == '__main__':
    unittest.main()
