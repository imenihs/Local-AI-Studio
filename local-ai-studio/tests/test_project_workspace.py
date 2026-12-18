# -*- coding: utf-8 -*-
"""プロジェクトルート用 project ワークスペースと差分生成のテスト。

self は本体ディレクトリ (local-ai-studio/) 固定のまま、ルート直下の
start.bat / reboot.bat / CLAUDE.md / docs を候補に入れるための経路。
本体配下を project 経由で編集して回帰保護を迂回できないことも確認する。
"""
import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from studio.jobs import Jobs
from studio.jobs.runner import make_diff
from tests.static_text import read_static

APP = Path(__file__).resolve().parent.parent


class MakeDiffTest(unittest.TestCase):
    def test_new_file_indented_lines_keep_prefix_at_column_zero(self):
        diff = make_diff('', '@echo off\nif errorlevel 1 (\n  echo NG\n)\n',
                         'reboot.bat', is_new=True)
        self.assertIn('--- /dev/null\n', diff)
        self.assertIn('+++ b/reboot.bat\n', diff)
        self.assertIn('@@ -0,0 +1,4 @@\n', diff)
        self.assertIn('+  echo NG\n', diff)
        for line in diff.splitlines():
            self.assertFalse(line.startswith(' +'), line)

    def test_missing_trailing_newline_does_not_merge_diff_lines(self):
        diff = make_diff('VALUE = 1', 'VALUE = 2', 'a.py')
        self.assertIn('-VALUE = 1\n', diff)
        self.assertIn('+VALUE = 2\n', diff)
        self.assertNotIn('-VALUE = 1+VALUE', diff)


class ProjectWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'Local AI Studio'
        self.base = self.root / 'local-ai-studio'
        self.base.mkdir(parents=True)
        (self.base / 'config.json').write_text(
            json.dumps({'ollama_servers': []}), encoding='utf-8')
        (self.base / 'app.py').write_text('VALUE = 1\n', encoding='utf-8')
        (self.root / 'start.bat').write_text('@echo off\n', encoding='utf-8')
        self.config = {'models': {}, 'development': {
            'enabled': True,
            'allow_deterministic_patch': True,
            'allow_source_read': True,
            # 配布 config.json と同じ相対指定で解決できること。
            'workspaces': {'self': '.', 'project': '..'},
            'test_profiles': {},
        }}

        async def forbidden_ask(role, prompt):
            raise AssertionError('local model must not be used: ' + role)

        def db():
            conn = sqlite3.connect(self.base / 'chats.sqlite3')
            conn.row_factory = sqlite3.Row
            return conn

        self.jobs = Jobs(db, self.base, self.config, forbidden_ask)

    def run_job(self, request):
        async def scenario():
            job = self.jobs.submit(request)
            for _ in range(1000):
                row = self.jobs.get(job['id'])
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('job timed out')
        return asyncio.run(scenario())

    def test_shipped_config_registers_project_workspace(self):
        config = json.loads((APP / 'config.json').read_text(encoding='utf-8-sig'))
        self.assertEqual(config['development']['workspaces'],
                         {'self': '.', 'project': '..'})

    def test_root_new_file_candidate_lands_at_project_root(self):
        row = self.run_job({
            'goal': 'reboot.bat追加', 'mode': 'deterministic_patch',
            'workspace': 'project', 'files': [], 'new_files': ['reboot.bat'],
            'verification_level': 'none',
            'patches': {'reboot.bat': {'content':
                        '@echo off\nif errorlevel 1 (\n  echo NG\n)\n'}},
        })
        self.assertEqual(row['status'], 'needs_review', row)
        candidate = Path(row['result']['candidate'])
        self.assertTrue((candidate / 'reboot.bat').is_file())
        self.assertFalse((candidate / 'local-ai-studio' / 'reboot.bat').exists())
        # 実ソースにはまだ反映されない。
        self.assertFalse((self.root / 'reboot.bat').exists())
        manifest = json.loads(
            (self.base / '.localai-work' / row['id'] / 'manifest.json')
            .read_text(encoding='utf-8'))
        self.assertEqual(Path(manifest['root']), self.root.resolve())
        self.assertEqual(manifest['workspace'], 'project')
        diff = self.jobs.diff(row['id'])['text']
        self.assertIn('+++ b/reboot.bat\n', diff)
        self.assertIn('+  echo NG\n', diff)

    def test_root_claude_md_and_docs_are_editable(self):
        (self.root / 'CLAUDE.md').write_text('# rules\n', encoding='utf-8')
        row = self.run_job({
            'goal': 'CLAUDE.md更新', 'mode': 'deterministic_patch',
            'workspace': 'project', 'files': ['CLAUDE.md'],
            'verification_level': 'none',
            'patches': {'CLAUDE.md': {'edits': [
                {'old': '# rules', 'new': '# rules v2'}]}},
        })
        self.assertEqual(row['status'], 'needs_review', row)
        candidate = Path(row['result']['candidate'])
        self.assertIn('rules v2', (candidate / 'CLAUDE.md').read_text())

    def test_app_files_via_project_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'self workspace'):
            self.jobs.submit({
                'goal': '迂回', 'mode': 'deterministic_patch',
                'workspace': 'project', 'files': ['local-ai-studio/app.py'],
                'patches': {'local-ai-studio/app.py': {'edits': [
                    {'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}},
            })

    def test_project_listing_excludes_app_directory(self):
        listing = self.jobs.workspace_files('project')
        self.assertIn('start.bat', listing['files'])
        self.assertFalse(any(n.startswith('local-ai-studio/')
                             for n in listing['files']))

    def test_dev_html_renders_colored_diff(self):
        html = read_static("dev.html")
        self.assertIn('function renderDiff', html)
        self.assertIn('diff-add', html)
        self.assertIn('diff-hunk', html)


if __name__ == '__main__':
    unittest.main()
