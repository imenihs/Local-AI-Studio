"""B方式（GitHub直接編集の検証連携）基盤のテスト。

GitHubの代替としてローカルbareリポジトリを使う。監督AIが作業
ブランチへpushした状態をseedリポジトリで作り、Local AI Studio側の
clone（既存作業ツリーはdirty）から、指定SHAの取得・独立worktree
での検証・SHA紐付け・監査記録を確認する。
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from studio.github_source import (

    GitHubSource, GitHubSourceConfig, GitHubSourceError,
    validate_japanese_commit_message)

# Windowsにはpython3コマンドが無い場合があるため、現在のインタプリタ名を使う。
PYTHON_EXE = Path(sys.executable).name

BRANCH = 'work/github-source'
# 固定プロファイルはargv列のみ。-Bで__pycache__を作らずworktreeを汚さない。
PROFILES = {
    'default': {'commands': [[PYTHON_EXE, '-B', '-c',
                              'import a; assert a.VALUE == 2; print("ok")']],
                'timeout_seconds': 30},
    'failing': {'commands': [[PYTHON_EXE, '-B', '-c',
                              'import sys; print("ng"); sys.exit(3)']],
                'timeout_seconds': 30},
    'slow': {'commands': [[PYTHON_EXE, '-B', '-c',
                           'import time; time.sleep(5)']],
             'timeout_seconds': 1},
}


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args],
                          capture_output=True, text=True, check=True).stdout


def configure(root):
    git(root, 'config', 'user.name', 'Tester')
    git(root, 'config', 'user.email', 'tester@example.invalid')
    git(root, 'config', 'commit.gpgsign', 'false')


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class GitHubSourceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

        # 監督AI側: mainから作業ブランチを切り、変更をpushした状態。
        seed = self.tmp / 'seed'
        seed.mkdir()
        git(seed, 'init', '-q', '-b', 'main')
        configure(seed)
        (seed / 'a.py').write_text('VALUE = 1\n')
        git(seed, 'add', '.')
        git(seed, 'commit', '-qm', '初期コミット')
        self.base_sha = git(seed, 'rev-parse', 'HEAD').strip()
        git(seed, 'checkout', '-qb', BRANCH)
        (seed / 'a.py').write_text('VALUE = 2\n')
        git(seed, 'commit', '-qam', '値を2へ変更')
        self.work_sha = git(seed, 'rev-parse', 'HEAD').strip()
        self.seed = seed

        # GitHub代替のbareリポジトリ。SHA直接fetchも許可しておく。
        self.bare = self.tmp / 'remote.git'
        git(self.tmp, 'init', '-q', '--bare', '-b', 'main', str(self.bare))
        git(self.bare, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
        git(self.bare, 'config', 'uploadpack.allowReachableSHA1InWant', 'true')
        git(seed, 'remote', 'add', 'origin', str(self.bare))
        git(seed, 'push', '-q', 'origin', 'main', BRANCH)

        # Local AI Studio側clone。既存作業ツリーはdirtyにしておき、
        # 本連携が一切触らないことを各テストで確認する。
        self.local = self.tmp / 'local'
        git(self.tmp, 'clone', '-q', str(self.bare), str(self.local))
        configure(self.local)
        (self.local / 'a.py').write_text('VALUE = 99  # 未コミットの手作業\n')
        (self.local / 'memo.txt').write_text('手元のメモ\n')
        self.local_status = git(self.local, 'status', '--short')
        self.local_head = git(self.local, 'rev-parse', 'HEAD').strip()

        self.worktrees = self.tmp / 'worktrees'
        self.config = GitHubSourceConfig(
            repository_root=self.local, worktree_root=self.worktrees,
            branch=BRANCH, remote='origin', base_sha=self.base_sha,
            enabled=True, allow_check_execution=True,
            test_profiles=PROFILES,
            verification_record_path=self.tmp / 'records' / 'verification.json')
        self.source = GitHubSource(self.config)

    def assert_local_untouched(self):
        """既存作業ツリー（dirty）と現在ブランチが不変であること。"""
        self.assertEqual((self.local / 'a.py').read_text(),
                         'VALUE = 99  # 未コミットの手作業\n')
        self.assertEqual((self.local / 'memo.txt').read_text(), '手元のメモ\n')
        self.assertEqual(git(self.local, 'status', '--short'), self.local_status)
        self.assertEqual(git(self.local, 'rev-parse', 'HEAD').strip(),
                         self.local_head)
        self.assertEqual(git(self.local, 'branch', '--show-current').strip(),
                         'main')

    def fetch_and_create(self, job_id='job-1', sha=None):
        sha = sha or self.work_sha
        fetched = self.source.fetch_sha(sha)
        created = self.source.create_worktree(sha, job_id)
        return fetched, created

    # --- 主経路 -------------------------------------------------------
    def test_fetch_worktree_checks_diff_remove_flow(self):
        # 未取得のSHAではworktreeを作れない（裏付けのない検証を防ぐ）。
        with self.assertRaisesRegex(GitHubSourceError, '未取得'):
            self.source.create_worktree(self.work_sha, 'job-1')

        fetched, created = self.fetch_and_create()
        self.assertTrue(fetched['verified'])
        self.assertEqual(fetched['sha'], self.work_sha)
        self.assertEqual(fetched['fetched_via'], 'branch')
        self.assertEqual(created['sha'], self.work_sha)
        worktree = Path(created['worktree'])
        self.assertEqual((worktree / 'a.py').read_text(), 'VALUE = 2\n')
        self.assert_local_untouched()

        # 同名worktreeは上書きせず明示エラー。
        with self.assertRaisesRegex(GitHubSourceError, '既に存在'):
            self.source.create_worktree(self.work_sha, 'job-1')

        result = self.source.run_checks_in_worktree(
            'job-1', 'default', expected_sha=self.work_sha)
        self.assertEqual(result['status'], 'pass')
        self.assertTrue(result['passed'])
        self.assertEqual(result['sha'], self.work_sha)
        self.assertEqual(result['job_id'], 'job-1')
        self.assertEqual(result['exit_code'], 0)
        self.assertGreaterEqual(result['duration_seconds'], 0)
        self.assertIn('ok', result['log_tail'])
        self.assert_local_untouched()

        # 検証記録はSHA完全一致で照会できる。
        record = self.source.get_verification(self.work_sha)
        self.assertEqual(record['status'], 'pass')
        self.assertEqual(record['job_id'], 'job-1')

        # 差分取得: クリーン時は空、変更後は内容とハッシュが返る。
        clean = self.source.collect_diff('job-1')
        self.assertEqual(clean['changed_files'], [])
        self.assertEqual(clean['diff'], '')
        (worktree / 'a.py').write_text('VALUE = 3\n')
        diff = self.source.collect_diff('job-1')
        self.assertEqual(diff['sha'], self.work_sha)
        self.assertEqual(diff['changed_files'], ['a.py'])
        self.assertIn('+VALUE = 3', diff['diff'])
        self.assertEqual(len(diff['diff_sha256']), 64)

        # 変更が残るworktreeはforce無しでは消えない。
        with self.assertRaisesRegex(GitHubSourceError, 'force'):
            self.source.remove_worktree('job-1')
        self.assertTrue(worktree.exists())
        removed = self.source.remove_worktree('job-1', force=True)
        self.assertTrue(removed['removed'])
        self.assertFalse(worktree.exists())
        # 検証記録は監査のため残る。既存ツリーも不変。
        self.assertEqual(self.source.get_verification(self.work_sha)['status'],
                         'pass')
        self.assert_local_untouched()

    def test_fetch_sha_direct_and_base_ancestry(self):
        # main側だけを進めたコミットは作業ブランチ履歴に無いが、
        # SHA直接fetchで取得・一致検証できる。
        git(self.seed, 'checkout', '-q', 'main')
        (self.seed / 'b.py').write_text('B = 1\n')
        git(self.seed, 'add', '.')
        git(self.seed, 'commit', '-qm', 'main側の変更')
        main_sha = git(self.seed, 'rev-parse', 'HEAD').strip()
        git(self.seed, 'push', '-q', 'origin', 'main')
        fetched = self.source.fetch_sha(main_sha)
        self.assertEqual(fetched['fetched_via'], 'sha')
        self.assertEqual(fetched['sha'], main_sha)
        self.assert_local_untouched()

        # 基準SHAの子孫でない対象は明示エラー（基準の取り違え防止）。
        wrong_base = GitHubSource(replace(self.config, base_sha=self.work_sha))
        with self.assertRaisesRegex(GitHubSourceError, '子孫ではありません'):
            wrong_base.fetch_sha(self.base_sha)

    # --- SHA不一致・取得失敗 -------------------------------------------
    def test_fetch_rejects_unknown_and_local_only_sha(self):
        with self.assertRaisesRegex(GitHubSourceError, '取得・検証できません'):
            self.source.fetch_sha('0' * 40)
        # 短縮SHA・非16進は受け付けない。
        for bad in (self.work_sha[:12], 'HEAD', 'main', '', 123):
            with self.assertRaises(GitHubSourceError, msg=repr(bad)):
                self.source.fetch_sha(bad)
        # ローカルにだけ存在するコミットは、オブジェクトがあっても
        # GitHub側の裏付けが無いため合格にしない。
        tree = git(self.local, 'rev-parse', 'HEAD^{tree}').strip()
        local_only = git(self.local, 'commit-tree', tree, '-p', 'HEAD',
                         '-m', 'ローカルだけのコミット').strip()
        with self.assertRaisesRegex(GitHubSourceError, '取得・検証できません'):
            self.source.fetch_sha(local_only)
        self.assert_local_untouched()

    # --- 未許可・安全条件 ------------------------------------------------
    def test_disabled_by_default(self):
        config = GitHubSourceConfig(
            repository_root=self.local, worktree_root=self.worktrees,
            branch=BRANCH)  # enabled / allow_check_execution は初期False
        self.assertFalse(config.enabled)
        self.assertFalse(config.allow_check_execution)
        source = GitHubSource(config)
        self.assertFalse(source.describe()['enabled'])
        for call in (lambda: source.fetch_sha(self.work_sha),
                     lambda: source.create_worktree(self.work_sha, 'job-1'),
                     lambda: source.run_checks_in_worktree('job-1'),
                     lambda: source.collect_diff('job-1'),
                     lambda: source.remove_worktree('job-1')):
            with self.assertRaisesRegex(GitHubSourceError, '無効'):
                call()
        self.assertIsNone(source.get_verification(self.work_sha))
        self.assert_local_untouched()

    def test_userinfo_url_rejected_without_leaking(self):
        for remote in ('https://token-value@example.com/repo.git',
                       'https://user:password-value@example.com/repo.git',
                       'ssh://git@github.com/owner/repo.git',
                       'https://example.com/repo.git?token=secret-value',
                       'ext::sh -c evil', '-oProxyCommand=evil',
                       'http://example.com/repo.git'):
            with self.assertRaises(GitHubSourceError, msg=remote):
                replace(self.config, remote=remote)
        # 認証情報なしのURLとscp形式は許可する。
        replace(self.config, remote='https://github.com/owner/repo.git')
        replace(self.config, remote='git@github.com:owner/repo.git')

        # remote名の登録URLに認証情報が埋まっている場合もfetch前に拒否し、
        # エラー文に秘密そのものを含めない。
        git(self.local, 'remote', 'set-url', 'origin',
            'https://token-value@example.com/repo.git')
        with self.assertRaises(GitHubSourceError) as ctx:
            self.source.fetch_sha(self.work_sha)
        self.assertNotIn('token-value', str(ctx.exception))

    def test_no_main_direct_operation_api(self):
        # mainへの直接操作（push/merge等）はAPIとして存在しない。
        for name in ('push', 'merge', 'pull', 'checkout', 'commit', 'reset',
                     'rebase', 'delete_branch', 'create_branch', 'amend'):
            self.assertFalse(hasattr(self.source, name), name)
        for branch in ('main', 'master', 'HEAD', 'refs/heads/main',
                       '-x', 'a..b', 'a b'):
            with self.assertRaises(GitHubSourceError, msg=branch):
                replace(self.config, branch=branch)
        # worktree配置先が既存ツリーと重なる設定も拒否する。
        with self.assertRaises(GitHubSourceError):
            replace(self.config, worktree_root=self.local / 'wt')
        with self.assertRaises(GitHubSourceError):
            replace(self.config, worktree_root=self.tmp)

    def test_shell_and_string_profiles_rejected(self):
        for profiles in ({'x': [['sh', '-c', 'echo hi']]},
                         {'x': 'python3 -m unittest'},
                         {'x': [['/usr/bin/python3', '-V']]},
                         {'x': [['../evil', '-V']]},
                         {'x': []}):
            with self.assertRaises(GitHubSourceError, msg=repr(profiles)):
                replace(self.config, test_profiles=profiles)

    # --- チェック結果の紐付け ---------------------------------------------
    def test_old_pass_not_returned_for_new_sha(self):
        self.fetch_and_create('job-1')
        self.assertTrue(self.source.run_checks_in_worktree('job-1')['passed'])

        # 作業ブランチへ新しいコミットを積む（監督AIの次の編集）。
        git(self.seed, 'checkout', '-q', BRANCH)
        (self.seed / 'a.py').write_text('VALUE = 2  # コメント追加\n')
        git(self.seed, 'commit', '-qam', 'コメントを追加')
        new_sha = git(self.seed, 'rev-parse', 'HEAD').strip()
        git(self.seed, 'push', '-q', 'origin', BRANCH)

        # 新しいSHAには古い合格結果を返さない。短縮SHA照会も拒否。
        self.assertIsNone(self.source.get_verification(new_sha))
        with self.assertRaises(GitHubSourceError):
            self.source.get_verification(new_sha[:12])

        self.fetch_and_create('job-2', sha=new_sha)
        # 未実施（プロファイル未定義）は合格扱いにせず記録する。
        not_run = self.source.run_checks_in_worktree('job-2', 'missing')
        self.assertEqual(not_run['status'], 'not_run')
        self.assertFalse(not_run['passed'])
        self.assertIsNone(not_run['exit_code'])
        self.assertEqual(self.source.get_verification(new_sha)['status'],
                         'not_run')
        # 古いSHAの合格記録自体は監査として残る。
        self.assertEqual(self.source.get_verification(self.work_sha)['status'],
                         'pass')

    def test_check_execution_requires_its_own_opt_in(self):
        self.fetch_and_create('job-1')
        source = GitHubSource(replace(self.config, allow_check_execution=False))
        result = source.run_checks_in_worktree('job-1', 'default')
        self.assertEqual(result['status'], 'not_run')
        self.assertFalse(result['passed'])
        self.assertEqual(source.get_verification(self.work_sha)['status'],
                         'not_run')

    def test_failing_and_timeout_checks_are_not_pass(self):
        self.fetch_and_create('job-1')
        failed = self.source.run_checks_in_worktree('job-1', 'failing')
        self.assertEqual(failed['status'], 'fail')
        self.assertFalse(failed['passed'])
        self.assertEqual(failed['exit_code'], 3)
        self.assertIn('ng', failed['log_tail'])

        timed_out = self.source.run_checks_in_worktree('job-1', 'slow')
        self.assertEqual(timed_out['status'], 'timeout')
        self.assertFalse(timed_out['passed'])
        self.assertIsNone(timed_out['exit_code'])
        # 最新記録がtimeoutであり、過去の結果で合格に見せない。
        self.assertEqual(self.source.get_verification(self.work_sha)['status'],
                         'timeout')

    def test_dirty_or_mismatched_worktree_is_not_verified(self):
        _, created = self.fetch_and_create('job-1')
        worktree = Path(created['worktree'])
        # 期待SHA不一致では実行せず、not_runとして記録する。
        with self.assertRaisesRegex(GitHubSourceError, '一致しません'):
            self.source.run_checks_in_worktree(
                'job-1', 'default', expected_sha=self.base_sha)
        self.assertEqual(self.source.get_verification(self.work_sha)['status'],
                         'not_run')
        # dirtyなworktreeはそのSHAの状態ではないため検証に使わない。
        (worktree / 'a.py').write_text('VALUE = 5\n')
        with self.assertRaisesRegex(GitHubSourceError, '変更があるため'):
            self.source.run_checks_in_worktree('job-1', 'default')
        record = self.source.get_verification(self.work_sha)
        self.assertEqual(record['status'], 'not_run')
        self.assertFalse(record['passed'])

    def test_verification_records_persist_by_exact_sha(self):
        self.fetch_and_create('job-1')
        self.source.run_checks_in_worktree('job-1', 'default')
        # 別インスタンス（再起動相当）でも記録を照会できる。
        reopened = GitHubSource(self.config)
        record = reopened.get_verification(self.work_sha, job_id='job-1',
                                           profile='default')
        self.assertEqual(record['status'], 'pass')
        self.assertIsNone(reopened.get_verification(self.base_sha))
        self.assertEqual(len(reopened.list_verifications(self.work_sha)), 1)

    # --- 対象外パス -------------------------------------------------------
    def test_outside_and_unregistered_paths_refused(self):
        self.fetch_and_create('job-1')
        for job_id in ('../local', 'a/b', '', '.hidden', 'x' * 65):
            with self.assertRaises(GitHubSourceError, msg=job_id):
                self.source.remove_worktree(job_id)
            with self.assertRaises(GitHubSourceError, msg=job_id):
                self.source.collect_diff(job_id)
        # 配置先直下でも、登録されていない手作りディレクトリは消さない。
        manual = self.worktrees / 'manual'
        manual.mkdir(parents=True)
        (manual / 'keep.txt').write_text('消してはいけない\n')
        with self.assertRaisesRegex(GitHubSourceError, '登録されたworktree'):
            self.source.remove_worktree('manual', force=True)
        self.assertTrue((manual / 'keep.txt').exists())
        with self.assertRaises(GitHubSourceError):
            self.source.collect_diff('manual')
        self.assert_local_untouched()

    def test_collect_diff_excludes_secret_files(self):
        _, created = self.fetch_and_create('job-1')
        worktree = Path(created['worktree'])
        (worktree / '.env').write_text('TOKEN=secret-value\n')
        (worktree / 'a.py').write_text('VALUE = 3\n')
        diff = self.source.collect_diff('job-1')
        self.assertEqual(diff['excluded_files'], ['.env'])
        self.assertNotIn('secret-value', diff['diff'])
        self.assertIn('+VALUE = 3', diff['diff'])
        # 対象外パスを明示指定したら明示エラー。
        for paths in (['.env'], ['../local/a.py'], ['/etc/passwd'], ['-p']):
            with self.assertRaises(GitHubSourceError, msg=repr(paths)):
                self.source.collect_diff('job-1', paths=paths)

    # --- コミットメッセージ規約 ---------------------------------------------
    def test_japanese_commit_message_helper(self):
        ok = validate_japanese_commit_message(
            '検証連携の基盤を追加\n\n指定SHAの取得とworktree検証を実装した。\n'
            '確認: unittest全件合格')
        self.assertTrue(ok['valid'], ok)
        for message in ('Add verification support',
                        '日本語の件名\n空行なしの本文',
                        '日本語の件名 ghp_1234567890abcdef',
                        'あ' * 73,
                        ''):
            result = validate_japanese_commit_message(message)
            self.assertFalse(result['valid'], message)
        # クラス経由でも同じヘルパーが使える。
        self.assertTrue(GitHubSource.validate_commit_message(
            '日本語の件名\n\n本文')['valid'])


if __name__ == '__main__':
    unittest.main()
