"""MCP git tools on the Studio repository: read, commit of listed files only, secret protection."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from studio.git_tools import GitTools, TRAILER, make_git_tools, repo_toplevel

KEY = 'k' * 20 + '-secret-key-value'


def git(root, *args):
    # Windowsの既定cp932復号では日本語ファイル名のUTF-8出力で落ちて
    # stdoutがNoneになるため、encodingを明示する。
    return subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, encoding='utf-8', errors='replace', check=True).stdout


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class GitToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'repo'
        self.root.mkdir()
        git(self.root, 'init', '-q')
        git(self.root, 'config', 'user.name', 'Tester')
        git(self.root, 'config', 'user.email', 'tester@example.invalid')
        git(self.root, 'config', 'commit.gpgsign', 'false')
        (self.root / '.gitignore').write_text('runtime/\napi-key.txt\n')
        (self.root / 'a.py').write_text('print(1)\n')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-qm', 'init')
        key_file = Path(tmp.name) / 'key.txt'
        key_file.write_text(KEY + '\n')
        self.config = {'development': {'git_tools': True, 'allow_git_commit': True, 'allow_git_pull': True, 'allow_git_push': True}}
        self.g = GitTools(self.root, self.config, lambda: [key_file])

    def test_disabled_by_default(self):
        g = GitTools(self.root, {}, lambda: [])
        with self.assertRaisesRegex(ValueError, 'disabled'):
            g.status()
        self.config['development']['allow_git_commit'] = False
        self.g.status()
        with self.assertRaisesRegex(ValueError, 'commit is disabled'):
            self.g.commit(['a.py'], 'x')

    def test_read_tools(self):
        (self.root / 'a.py').write_text('print(2)\n')
        (self.root / 'new.txt').write_text('hello\n')
        status = self.g.status()['status']
        self.assertIn(' M a.py', status)
        self.assertIn('?? new.txt', status)
        self.assertIn('init', self.g.log()['log'])
        diff = self.g.diff()
        self.assertIn('+print(2)', diff['text'])
        head = git(self.root, 'rev-parse', '--short', 'HEAD').strip()
        self.assertIn('init', self.g.diff(commit=head)['text'])
        with self.assertRaises(ValueError):
            self.g.diff(commit='HEAD;rm')

    def test_commit_only_listed_files_with_trailer(self):
        (self.root / 'a.py').write_text('print(2)\n')
        (self.root / 'new.txt').write_text('hello\n')
        (self.root / 'other.txt').write_text('staged by someone else\n')
        git(self.root, 'add', 'other.txt')
        result = self.g.commit(['a.py', 'new.txt'], 'Update a and add new')
        self.assertTrue(result['committed'])
        files = git(self.root, 'show', '--name-only', '--format=', 'HEAD').split()
        self.assertEqual(sorted(files), ['a.py', 'new.txt'])
        self.assertIn(TRAILER, git(self.root, 'log', '-1', '--format=%B'))
        self.assertIn('A  other.txt', git(self.root, 'status', '--short'))  # left staged, not committed

    def test_deleted_file_commit(self):
        (self.root / 'a.py').unlink()
        self.g.commit(['a.py'], 'Remove a')
        self.assertEqual(git(self.root, 'show', '--name-status', '--format=', 'HEAD').split(), ['D', 'a.py'])

    def test_refusals(self):
        (self.root / 'a.py').write_text('print(3)\n')
        for paths in (['../x'], ['/etc/passwd'], ['C:/x'], ['-p'], ['runtime/keys/k.txt'], ['api-key.txt'],
                      ['data.sqlite3'], ['.env'], ['backup/x.py'], ['unchanged.py'], [],
                      ['config.local.json'], ['sub/app.local.json'], ['.ssh/id_rsa'],
                      ['id_ed25519'], ['credentials.json'], ['chats.db']):
            with self.assertRaises(ValueError, msg=paths):
                self.g.commit(paths, 'x')
        with self.assertRaises(ValueError):
            self.g.commit(['a.py'], '  ')
        (self.root / 'leak.py').write_text(f'TOKEN = "{KEY}"\n')
        with self.assertRaisesRegex(ValueError, 'key value'):
            self.g.commit(['leak.py'], 'oops')
        self.assertEqual(git(self.root, 'rev-list', '--count', 'HEAD').strip(), '1')
        self.assertNotIn(KEY, self.g.diff()['text'] + self.g.status()['status'])
        git(self.root, 'add', 'leak.py')
        self.assertIn('<redacted>', self.g.diff(staged=True)['text'])

    def test_diff_paging(self):
        (self.root / 'a.py').write_text(''.join(f'line {i}\n' for i in range(3000)))
        first = self.g.diff(limit=1000)
        self.assertEqual(len(first['text']), 1000)
        second = self.g.diff(offset=first['next_offset'], limit=1000)
        self.assertNotEqual(first['text'], second['text'])

    def test_diff_hides_denied_files_in_commit_and_worktree(self):
        # 過去に誤混入した拒否対象ファイルは、commit指定・paths省略でも
        # 内容(と統計行のパス)を表示しない。通常ファイルは従来どおり見える。
        (self.root / '.env').write_text('TOKEN=unknown-secret-value-xyz\n')
        (self.root / 'config.local.json').write_text('{"ssh": "hidden-setting"}\n')
        (self.root / 'ok.py').write_text('print(9)\n')
        git(self.root, 'add', '-f', '.env', 'config.local.json', 'ok.py')
        git(self.root, 'commit', '-qm', 'add files')
        head = git(self.root, 'rev-parse', '--short', 'HEAD').strip()
        text = self.g.diff(commit=head)['text']
        self.assertNotIn('unknown-secret-value-xyz', text)
        self.assertNotIn('hidden-setting', text)
        self.assertNotIn('.env', text)
        self.assertNotIn('config.local.json', text)
        self.assertIn('<refused file>', text)
        self.assertIn('+print(9)', text)
        # 作業ツリー差分(paths省略)でも同じく伏せる。
        (self.root / '.env').write_text('TOKEN=changed-secret-value-xyz\n')
        (self.root / 'a.py').write_text('print(7)\n')
        text = self.g.diff()['text']
        self.assertNotIn('changed-secret-value-xyz', text)
        self.assertIn('+print(7)', text)

    def make_remote(self):
        """Bare remote plus a second clone that can push new commits."""
        tmp = Path(self.root).parent
        bare = tmp / 'remote.git'
        git(tmp, 'init', '-q', '--bare', str(bare))
        git(self.root, 'remote', 'add', 'origin', str(bare))
        branch = git(self.root, 'branch', '--show-current').strip()
        git(self.root, 'push', '-q', '-u', 'origin', branch)
        other = tmp / 'other'
        git(tmp, 'clone', '-q', str(bare), str(other))
        git(other, 'config', 'user.name', 'Tester')
        git(other, 'config', 'user.email', 'tester@example.invalid')
        git(other, 'config', 'commit.gpgsign', 'false')
        return other

    def push_from_other(self, other, text):
        (other / 'a.py').write_text(text)
        git(other, 'commit', '-qam', 'remote change')
        git(other, 'push', '-q')

    def test_fetch_and_pull_fast_forward(self):
        other = self.make_remote()
        self.push_from_other(other, 'print(2)\n')
        fetched = self.g.fetch()
        self.assertEqual((self.root / 'a.py').read_text(), 'print(1)\n')  # fetch alone changes nothing
        self.assertIn('behind 1', fetched['status'])
        result = self.g.pull()
        self.assertTrue(result['updated'])
        self.assertNotEqual(result['before'], result['after'])
        self.assertEqual((self.root / 'a.py').read_text(), 'print(2)\n')
        again = self.g.pull()
        self.assertFalse(again['updated'])

    def test_pull_refuses_dirty_tree(self):
        other = self.make_remote()
        self.push_from_other(other, 'print(2)\n')
        (self.root / 'a.py').write_text('local edit\n')
        with self.assertRaisesRegex(ValueError, 'not clean'):
            self.g.pull()
        self.assertEqual((self.root / 'a.py').read_text(), 'local edit\n')
        git(self.root, 'checkout', '--', 'a.py')
        (self.root / 'untracked.txt').write_text('x\n')
        with self.assertRaisesRegex(ValueError, 'not clean'):
            self.g.pull()

    def test_pull_refuses_non_fast_forward(self):
        other = self.make_remote()
        self.push_from_other(other, 'print(2)\n')
        (self.root / 'b.py').write_text('local\n')
        git(self.root, 'add', 'b.py')
        git(self.root, 'commit', '-qm', 'local commit')
        with self.assertRaisesRegex(ValueError, 'git pull failed'):
            self.g.pull()

    def make_subdir_workspace(self):
        """Repository root with a local-ai-studio/ subdirectory workspace."""
        sub = self.root / 'local-ai-studio'
        sub.mkdir()
        (sub / 'a.py').write_text('print(1)\n')
        (self.root / 'top.txt').write_text('top\n')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-qm', 'add subdir')
        key_file = Path(self.root).parent / 'key.txt'
        tools = GitTools(sub, self.config, lambda: [key_file], workspace='self')
        return sub, tools

    def test_subdir_workspace_commit_uses_workspace_relative_paths(self):
        sub, tools = self.make_subdir_workspace()
        (sub / 'a.py').write_text('print(2)\n')
        (sub / 'new.txt').write_text('hello\n')
        (self.root / 'top.txt').write_text('top changed outside\n')
        # 表示系はワークスペース配下だけをワークスペース相対で返す。
        self.assertEqual(tools.changed(), {'a.py', 'new.txt'})
        status = tools.status()['status']
        self.assertIn(' M a.py', status)
        self.assertNotIn('top.txt', status)
        self.assertNotIn('top changed outside', tools.diff()['text'])
        ui = tools.ui_status()
        self.assertEqual(sorted(c['path'] for c in ui['changed']),
                         ['a.py', 'new.txt'])
        result = tools.commit(['a.py', 'new.txt'], 'subdir commit')
        self.assertTrue(result['committed'])
        self.assertEqual(result['paths'], ['a.py', 'new.txt'])
        files = git(self.root, 'show', '--name-only', '--format=', 'HEAD').split()
        self.assertEqual(sorted(files),
                         ['local-ai-studio/a.py', 'local-ai-studio/new.txt'])
        # ワークスペース外の変更は未コミットのまま残る。
        self.assertIn(' M top.txt', git(self.root, 'status', '--short'))

    def test_subdir_workspace_secret_scan_and_repo_relative_refusal(self):
        sub, tools = self.make_subdir_workspace()
        (sub / 'leak.py').write_text(f'TOKEN = "{KEY}"\n')
        # ワークスペース相対指定では実ファイルが走査され鍵混入で拒否される。
        with self.assertRaisesRegex(ValueError, 'key value'):
            tools.commit(['leak.py'], 'oops')
        # リポジトリ相対指定はワークスペース相対として実在しないため拒否
        # （従来はこの形で変更検証を通り、走査対象が無く検査をすり抜けた）。
        with self.assertRaisesRegex(ValueError, 'Not a changed'):
            tools.commit(['local-ai-studio/leak.py'], 'oops')
        self.assertEqual(git(self.root, 'rev-list', '--count', 'HEAD').strip(), '2')

    def test_subdir_workspace_rename_and_outside_dirty_revert(self):
        sub, tools = self.make_subdir_workspace()
        git(self.root, 'mv', 'local-ai-studio/a.py', 'local-ai-studio/b.py')
        tools.commit(['a.py', 'b.py'], 'rename in subdir')
        files = git(self.root, 'show', '--name-status', '--format=', 'HEAD')
        self.assertIn('local-ai-studio/b.py', files)
        # revert のクリーン判定はリポジトリ全体。外の変更でも止まる。
        (self.root / 'top.txt').write_text('dirty outside\n')
        head = git(self.root, 'rev-parse', 'HEAD').strip()
        with self.assertRaisesRegex(ValueError, 'not clean'):
            tools.revert(head)

    def test_subdir_workspace_under_denied_directory_refused(self):
        denied = self.root / 'secrets'
        denied.mkdir()
        (denied / 'notes.txt').write_text('x\n')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-qm', 'add secrets dir')
        (denied / 'notes.txt').write_text('y\n')
        tools = GitTools(denied, self.config, lambda: [], workspace='secrets')
        with self.assertRaisesRegex(ValueError, 'Refusing'):
            tools.commit(['notes.txt'], 'x')

    def test_make_git_tools_normalizes_subdir_to_toplevel(self):
        # integration の構築経路: サブディレクトリ型ワークスペースは
        # トップレベルへ正規化され、commit はワークスペース相対で通る。
        sub, _tools = self.make_subdir_workspace()
        self.assertEqual(repo_toplevel(sub), self.root.resolve())
        tools = make_git_tools(sub, self.config, lambda: [],
                               workspace='self')
        self.assertEqual(tools.root, self.root.resolve())
        self.assertEqual(tools.workspace_root, sub.resolve())
        (sub / 'a.py').write_text('print(2)\n')
        (sub / '新規.txt').write_text('hello\n')
        self.assertEqual(tools.changed(), {'a.py', '新規.txt'})
        status = tools.status()['status']
        self.assertIn(' M a.py', status)
        self.assertNotIn('local-ai-studio/a.py', status)
        result = tools.commit(['a.py', '新規.txt'], 'normalized commit')
        self.assertTrue(result['committed'])
        files = git(self.root, '-c', 'core.quotepath=false', 'show',
                    '--name-only', '--format=', 'HEAD').split()
        self.assertEqual(sorted(files),
                         ['local-ai-studio/a.py', 'local-ai-studio/新規.txt'])

    def test_fetch_pull_disabled_without_opt_in(self):
        self.make_remote()
        self.config['development']['allow_git_pull'] = False
        with self.assertRaisesRegex(ValueError, 'allow_git_pull'):
            self.g.fetch()
        with self.assertRaisesRegex(ValueError, 'allow_git_pull'):
            self.g.pull()

    def test_push_normal_and_nothing_to_push(self):
        # 正常系: bareリポジトリへ現在ブランチをupstreamへ送る。
        self.make_remote()
        (self.root / 'a.py').write_text('print(2)\n')
        git(self.root, 'commit', '-qam', 'local change')
        head = git(self.root, 'rev-parse', 'HEAD').strip()
        branch = git(self.root, 'branch', '--show-current').strip()
        result = self.g.push(confirm=True)
        self.assertTrue(result['pushed'])
        self.assertEqual(result['commits'], 1)
        self.assertEqual(result['branch'], branch)
        self.assertEqual(result['after'], head)
        self.assertNotEqual(result['before'], result['after'])
        bare = Path(self.root).parent / 'remote.git'
        self.assertEqual(git(bare, 'rev-parse', branch).strip(), head)
        # ahead 0 は正常系として区別して返す。
        again = self.g.push(confirm=True)
        self.assertFalse(again['pushed'])
        self.assertTrue(again['nothing_to_push'])
        self.assertEqual(again['commits'], 0)

    def test_push_requires_confirm_and_gate(self):
        self.make_remote()
        (self.root / 'a.py').write_text('print(2)\n')
        git(self.root, 'commit', '-qam', 'local change')
        with self.assertRaisesRegex(ValueError, 'confirm=true'):
            self.g.push()
        self.config['development']['allow_git_push'] = False
        with self.assertRaisesRegex(ValueError, 'allow_git_push'):
            self.g.push(confirm=True)

    def test_push_refuses_detached_and_no_upstream(self):
        self.make_remote()
        git(self.root, 'checkout', '-q', '--detach', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'Detached'):
            self.g.push(confirm=True)
        git(self.root, 'checkout', '-q', '-b', 'feature-no-upstream')
        with self.assertRaisesRegex(ValueError, 'no upstream'):
            self.g.push(confirm=True)

    def test_push_refuses_behind_or_diverged(self):
        other = self.make_remote()
        self.push_from_other(other, 'print(2)\n')
        # ローカルにも別コミットを積んでdivergedにする。
        (self.root / 'b.py').write_text('print(3)\n')
        git(self.root, 'add', 'b.py')
        git(self.root, 'commit', '-qm', 'local divergent change')
        with self.assertRaisesRegex(ValueError, 'refusing to push'):
            self.g.push(confirm=True)


if __name__ == '__main__':
    unittest.main()
