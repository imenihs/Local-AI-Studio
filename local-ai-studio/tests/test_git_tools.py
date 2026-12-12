"""MCP git tools on the Studio repository: read, commit of listed files only, secret protection."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from studio07.git_tools import GitTools, TRAILER

KEY = 'k' * 20 + '-secret-key-value'


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, check=True).stdout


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
        self.config = {'development': {'git_tools': True, 'allow_git_commit': True}}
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
                      ['data.sqlite3'], ['.env'], ['backup/x.py'], ['unchanged.py'], []):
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


if __name__ == '__main__':
    unittest.main()
