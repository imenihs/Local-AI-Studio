"""秘密ファイルの判定は1つで、どの入口でも同じ結果になる（実行能力設計 §126）。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from agent.agent_common import OpError, is_secret_name
from agent.fixed_operations import FixedOperations
from agent.shared_text import inline_secret_line, is_secret_path
from studio.git_tools import GitTools
from studio.jobs.paths import (require_no_inline_secret, safe_name,
                               source_path)
from studio.jobs.workspace import JobWorkspaceMixin
from studio.remote_agent import REMOTE_AGENT_SCRIPT
from studio.remote_ops import is_secret_path as remote_refuses
from studio.test_runner import snapshot_workspace

SECRET = ('id_rsa', 'id_rsa.txt', '.ssh/config', '.npmrc', '.env.local',
          'a/token.txt', 'password.txt', 'credentials.json', 'secrets.yaml',
          'src/secret.php', 'include/arduino_secrets.h', 'wifi_credentials.h',
          'data.db', 'my_secret_notes.txt', 'secrets/db.txt', 'api-key.txt',
          'server.key', 'app.local.json')
SOURCE = ('app/tokenizer.py', 'app/password_reset.php', 'src/token.ts',
          'PasswordController.php', 'app/ApiKey.php', 'secret_manager.py',
          'db/2024_create_password_resets.sql', 'src/password/reset.py')
VALUE = 'password = "Ab3dEf9kQ"\n'


class OneRule(unittest.TestCase):
    def allowed(self, check, name):
        try:
            return not check(name)
        except ValueError:
            return False

    def test_every_entry_agrees(self):
        entries = {
            '共通': is_secret_path, 'git': GitTools.denied,
            'SSH': remote_refuses,
            '候補': lambda n: not safe_name(n),
            '常駐': is_secret_name}
        for label, check in entries.items():
            for name in SECRET:
                self.assertFalse(self.allowed(check, name), (label, name))
            for name in SOURCE:
                self.assertTrue(self.allowed(check, name), (label, name))

    def test_names_that_only_contain_the_letters(self):
        for name in ('tokenizer.json', 'keyboard.ts', 'monkey.txt'):
            self.assertFalse(is_secret_path(name), name)

    def test_inline_values(self):
        for line in (VALUE, 'const char* wifi_password = "hq83nfkd";',
                     '#define WIFI_PASS "hq83nfkd22"',
                     "'token' => 'a8f3e99bc0d1',",
                     '-----BEGIN RSA PRIVATE KEY-----'):
            self.assertEqual(inline_secret_line('password.py', 'a\n' + line), 2, line)
            self.assertEqual(inline_secret_line('main.py', line), 0, line)
        for line in ("'password' => 'required|string|min:8|confirmed',",
                     "$password = $request->input('password');",
                     'password = os.environ["DB_PASSWORD"]',
                     "'password' => 'password123'",
                     '<input type="password" name="password">'):
            self.assertEqual(inline_secret_line('password.py', line), 0, line)


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'project'

    def put(self, *names, text='x = 1\n'):
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode('utf-8'))

    def test_snapshot_keeps_source_and_leaves_secrets(self):
        self.put(*SECRET, *SOURCE, 'config.py', 'config.json')
        candidate = self.base / 'candidate'
        candidate.mkdir()
        snapshot_workspace(self.root, candidate)
        copied = {p.relative_to(candidate).as_posix()
                  for p in candidate.rglob('*') if p.is_file()}
        self.assertEqual(copied, {*SOURCE, 'config.py'})

    def test_local_reading_checks_the_content(self):
        self.put('token.py')
        self.put('password.py', text='import os\n' + VALUE)
        jobs = JobWorkspaceMixin()
        jobs.base = self.base
        jobs.config = {'development': {
            'enabled': True, 'allow_source_read': True, 'workspaces': {'p': str(self.root)}}}
        names, _ = jobs._all_workspace_files(self.root)
        self.assertEqual(names, ['token.py'])
        self.assertIn('x = 1', jobs.read_source('p', 'token.py')['text'])
        with self.assertRaisesRegex(ValueError, '2行目') as raised:
            jobs.read_source('p', 'password.py')
        self.assertNotIn('Ab3dEf9kQ', str(raised.exception))
        # 候補の側は、ここを通った後のものなので止めない。
        source_path(self.root, 'password.py')
        require_no_inline_secret(self.root / 'new_token.py', 'new_token.py')

    def test_resident_agent_checks_the_content(self):
        self.put('token.py')
        self.put('password.py', text=VALUE)
        ops = FixedOperations.__new__(FixedOperations)
        ops.exts = {'.py'}
        ops._workspace_root = lambda args: ('p', self.root)
        self.assertEqual(
            ops.read_files({'files': ['token.py']})['files'][0]['content'], 'x = 1\n')
        for call in (lambda: ops.read_files({'files': ['password.py']}),
                     lambda: ops.read_file_page({'path': 'password.py'})):
            with self.assertRaisesRegex(OpError, '1行目'):
                call()

    def test_ssh_agent_checks_the_content(self):
        self.put('token.py')
        self.put('password.py', text='#' * 30000 + '\n' + VALUE)
        for operation, params in (
                ('read_files', {'paths': ['{}']}),
                ('read_file_page', {'path': '{}', 'limit_bytes': 100})):
            for name, ok in (('token.py', True), ('password.py', False)):
                filled = json.loads(json.dumps(params).replace('{}', name))
                script = ('AGENT_CONFIG_JSON = %r\nREQUEST_JSON = %r\n' % (
                    json.dumps({'remote_root': str(self.root),
                                'worktree_root': str(self.base / 'wt')}),
                    json.dumps({'operation': operation, 'params': filled}))
                    + REMOTE_AGENT_SCRIPT)
                done = subprocess.run(
                    [sys.executable, '-X', 'utf8', '-'], input=script,
                    capture_output=True, text=True, encoding='utf-8', timeout=60)
                out = json.loads(done.stdout.strip().splitlines()[-1])
                self.assertEqual(out['status'] == 'succeeded', ok, out)
                self.assertNotIn('Ab3dEf9kQ', done.stdout)


if __name__ == '__main__':
    unittest.main()
