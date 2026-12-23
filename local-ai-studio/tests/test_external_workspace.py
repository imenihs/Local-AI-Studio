"""External-project development: instructions, extensions, test profiles, git.

Local AI Studio is not only for self-modification. These tests pin the
generic behaviour for a registered workspace that is not the app itself.
"""
import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.git_tools import GitTools
from studio.jobs import Jobs, safe_name
from studio.jobs.paths import TEST_EDIT_RULE
from studio.project_instructions import collect_instructions
from studio.test_runner import (resolve_test_profile, run_test_profile,
                                  snapshot_workspace)
from studio.verification import verify_text

# Windowsにはpython3コマンドが無い場合があるため、現在のインタプリタ名を使う。
PYTHON_EXE = Path(sys.executable).name


class ExternalWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / 'studio'
        self.base.mkdir()
        self.project = Path(self.tmp.name) / 'project'
        (self.project / 'src').mkdir(parents=True)
        (self.project / 'CLAUDE.md').write_text(
            '# Rules\nPHPはdeclare(strict_types=1)を付ける。\n', encoding='utf-8')
        (self.project / 'src' / 'AGENTS.md').write_text(
            'src配下は日本語コメント。\n', encoding='utf-8')
        (self.project / 'src' / 'Foo.php').write_text(
            "<?php\nfunction value() { return 1; }\n", encoding='utf-8')
        self.config = {'models': {}, 'development': {
            'enabled': True,
            'workspaces': {'self': str(self.base), 'project': str(self.project)},
            'test_profiles': {},
        }}
        self.prompts = []

        async def fake_ask(role, prompt):
            self.prompts.append((role, prompt))
            if role == 'code':
                return json.dumps({'edits': [{'old': 'return 1', 'new': 'return 2'}]})
            return 'plan/review'

        def db():
            conn = sqlite3.connect(self.base / 'chats.sqlite3')
            conn.row_factory = sqlite3.Row
            return conn

        self.jobs = Jobs(db, self.base, self.config, fake_ask)

    def run_job(self, request):
        async def scenario():
            job = self.jobs.submit(request)
            for _ in range(500):
                row = self.jobs.get(job['id'])
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('job timed out')
        return asyncio.run(scenario())

    def test_extensions_for_other_projects(self):
        for name in ('src/Foo.php', 'app/page.tsx', 'style.scss', 'db/schema.sql',
                     'Makefile', 'Dockerfile', 'main.go', 'lib.rs'):
            self.assertEqual(safe_name(name), name)
        for name in ('.env.php', 'src/secret.php', 'config.json', 'key.pem'):
            with self.assertRaises(ValueError):
                safe_name(name)
        self.assertEqual(verify_text('x.toml', 'a=1')['status'], 'pass')
        self.assertEqual(verify_text('x.toml', 'a=[')['status'], 'fail')
        self.assertEqual(verify_text('x.xml', '<a/>')['status'], 'pass')
        self.assertEqual(verify_text('x.php', '<?php')['status'], 'unavailable')

    def test_collect_instructions_root_and_parent(self):
        result = collect_instructions(self.project, ['src/Foo.php'])
        self.assertFalse(result['missing'])
        paths = [f['path'] for f in result['files']]
        self.assertEqual(paths, ['CLAUDE.md', 'src/AGENTS.md'])
        expected = hashlib.sha256(
            (self.project / 'CLAUDE.md').read_bytes()).hexdigest()
        self.assertEqual(result['files'][0]['sha256'], expected)
        self.assertIn('strict_types', result['text'])
        self.assertIn('日本語コメント', result['text'])

    def test_collect_instructions_missing_is_explicit(self):
        empty = Path(self.tmp.name) / 'empty'
        empty.mkdir()
        result = collect_instructions(empty, ['a.py'])
        self.assertTrue(result['missing'])
        self.assertIn('見つからなかった', result['text'])

    def test_external_job_uses_project_rules_and_skips_without_profile(self):
        row = self.run_job({'goal': 'valueを2に', 'files': ['src/Foo.php'],
                            'workspace': 'project'})
        self.assertEqual(row['status'], 'needs_review', row)
        # Live source untouched; candidate carries the edit.
        self.assertIn('return 1', (self.project / 'src/Foo.php').read_text())
        candidate = Path(row['result']['candidate'])
        self.assertIn('return 2', (candidate / 'src/Foo.php').read_text())
        # Every model prompt saw the project rules.
        self.assertTrue(self.prompts)
        for role, prompt in self.prompts:
            self.assertIn('strict_types', prompt, role)
        self.assertFalse(row['result']['project_instructions_missing'])
        self.assertEqual([f['path'] for f in row['result']['project_instructions']],
                         ['CLAUDE.md', 'src/AGENTS.md'])
        regressions = row['result']['verification']['regressions']
        self.assertEqual(regressions['status'], 'skipped')
        self.assertIn('no test profile configured', regressions['detail'])

    def test_test_edit_purpose_reaches_every_prompt(self):
        """テストを対象に含むジョブでは、編集の目的を全工程へ渡す。"""
        (self.project / 'tests').mkdir()
        (self.project / 'tests' / 'test_foo.py').write_text(
            'def value():\n    return 1\n', encoding='utf-8')
        row = self.run_job({'goal': 'valueを2に', 'workspace': 'project',
                            'files': ['tests/test_foo.py']})
        self.assertEqual(row['status'], 'needs_review', row)
        self.assertEqual({'planning', 'test_design', 'code', 'review'},
                         {role for role, _ in self.prompts})
        for role, prompt in self.prompts:
            self.assertIn(TEST_EDIT_RULE, prompt, role)
        # テストを含まないジョブには足さない。
        self.prompts.clear()
        self.run_job({'goal': 'valueを2に', 'files': ['src/Foo.php'],
                      'workspace': 'project'})
        self.assertTrue(self.prompts)
        for role, prompt in self.prompts:
            self.assertNotIn(TEST_EDIT_RULE, prompt, role)

    def test_unknown_test_profile_rejected_at_submit(self):
        with self.assertRaisesRegex(ValueError, 'not configured'):
            self.jobs.submit({'goal': 'x', 'files': ['src/Foo.php'],
                              'workspace': 'project', 'test_profile': 'nope'})

    def test_test_profile_validation(self):
        config = {'development': {'test_profiles': {
            'project': {'default': {'commands': [['php', '-l', 'src/Foo.php']]}}}}}
        profile = resolve_test_profile(config, 'project')
        self.assertEqual(profile['name'], 'default')
        self.assertIsNone(resolve_test_profile(config, 'other'))
        shell = {'development': {'test_profiles': {
            'project': {'default': {'commands': [['bash', '-c', 'php -l x']]}}}}}
        with self.assertRaisesRegex(ValueError, 'Shell'):
            resolve_test_profile(shell, 'project')
        string_cmd = {'development': {'test_profiles': {
            'project': {'default': {'commands': ['php -l x']}}}}}
        with self.assertRaises(ValueError):
            resolve_test_profile(string_cmd, 'project')

    def test_external_job_runs_fixed_test_profile(self):
        self.config['development']['allow_host_test_execution'] = True
        self.config['development']['test_profiles'] = {'project': {'default': {
            'commands': [[PYTHON_EXE, '-c',
                          "assert 'return 2' in open('src/Foo.php').read()"]],
            'timeout_seconds': 60}}}
        (self.project / '.env').write_text('SECRET=1\n')
        (self.project / 'helper.txt').write_text('helper\n')
        with patch.dict(os.environ, {'LOCALAI_ENABLE_UNSANDBOXED_TESTS': '1'}):
            row = self.run_job({'goal': 'valueを2に', 'files': ['src/Foo.php'],
                                'workspace': 'project'})
        self.assertEqual(row['status'], 'needs_review', row)
        regressions = row['result']['verification']['regressions']
        self.assertEqual(regressions['status'], 'pass', regressions)
        self.assertEqual(row['result']['test_profile'], 'default')
        candidate = Path(row['result']['candidate'])
        # Snapshot carried the project, but never secret-looking files.
        self.assertTrue((candidate / 'helper.txt').is_file())
        self.assertFalse((candidate / '.env').exists())

    def test_run_test_profile_requires_opt_in(self):
        profile = resolve_test_profile(
            {'development': {'test_profiles': {'p': {'default': {
                'commands': [[PYTHON_EXE, '-c', 'pass']]}}}}}, 'p')
        result = asyncio.run(run_test_profile(self.project, {}, profile))
        self.assertEqual(result['status'], 'skipped')
        self.assertIn('opt-in', result['detail'])

    def test_snapshot_workspace_excludes_secrets(self):
        (self.project / '.env').write_text('SECRET=1\n')
        (self.project / 'config.json').write_text('{}\n')
        (self.project / 'vendor').mkdir()
        (self.project / 'vendor' / 'autoload.php').write_text('<?php\n')
        candidate = Path(self.tmp.name) / 'candidate'
        candidate.mkdir()
        stats = snapshot_workspace(self.project, candidate)
        self.assertTrue((candidate / 'src/Foo.php').is_file())
        self.assertTrue((candidate / 'vendor/autoload.php').is_file())
        self.assertFalse((candidate / '.env').exists())
        self.assertFalse((candidate / 'config.json').exists())
        self.assertGreaterEqual(stats['skipped'], 2)

    @unittest.skipUnless(shutil.which('git'), 'git not installed')
    def test_git_tools_workspace_label(self):
        subprocess.run(['git', '-C', str(self.project), 'init', '-q'], check=True)
        config = {'development': {'git_tools': True, 'allow_git_commit': False}}
        tools = GitTools(self.project, config, lambda: [], workspace='project')
        status = tools.status()
        self.assertEqual(status['workspace'], 'project')
        self.assertEqual(status['repository'], str(self.project.resolve()))


if __name__ == '__main__':
    unittest.main()
