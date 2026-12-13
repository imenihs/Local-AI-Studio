# -*- coding: utf-8 -*-
"""指示ファイル矛盾の機械的検出と、ジョブ／delegate停止への組み込み。

検出できるのは対象が完全一致する明示的肯定・否定、必須・禁止、
数値上限・下限・固定値、形式指定の相違だけ。同義語や文脈依存の
意味的矛盾は未検出として残ることも、ここで明示しておく。
"""
import asyncio
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from studio.instruction_conflicts import detect_instruction_conflicts
from studio.jobs import Jobs
from studio.project_instructions import collect_instructions, require_instructions


def entries(*pairs):
    return [{'path': path, 'text': text} for path, text in pairs]


class DetectConflictsTest(unittest.TestCase):
    def test_polarity_same_and_parent_child(self):
        conflicts = detect_instruction_conflicts(entries(
            ('CLAUDE.md', 'タブ文字を使うこと\n'),
            ('src/AGENTS.md', 'タブ文字は禁止\n')))
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]['kind'], 'polarity')
        self.assertEqual(conflicts[0]['a'],
                         {'path': 'CLAUDE.md', 'line': 1,
                          'polarity': 'required'})
        self.assertEqual(conflicts[0]['b']['path'], 'src/AGENTS.md')
        # 本文は根拠に含まれない。
        self.assertNotIn('使うこと', json.dumps(conflicts, ensure_ascii=False))

    def test_required_vs_forbidden_and_english(self):
        self.assertEqual(len(detect_instruction_conflicts(entries(
            ('CLAUDE.md', '日本語コメントは必須\n'),
            ('AGENTS.md', '日本語コメントは不要\n')))), 1)
        self.assertEqual(len(detect_instruction_conflicts(entries(
            ('CLAUDE.md', 'must use tabs\n'),
            ('AGENTS.md', 'never use tabs\n')))), 1)
        self.assertEqual(len(detect_instruction_conflicts(entries(
            ('CLAUDE.md', '直接コミットすること\n'),
            ('AGENTS.md', '直接コミットしてはいけない\n')))), 1)

    def test_numeric_limits(self):
        conflicts = detect_instruction_conflicts(entries(
            ('CLAUDE.md', 'ファイルは1000行以内\n'),
            ('AGENTS.md', 'ファイルは500行以内\n')))
        self.assertEqual(conflicts[0]['kind'], 'numeric')
        self.assertEqual({conflicts[0]['a']['value'],
                          conflicts[0]['b']['value']}, {1000.0, 500.0})
        # 下限が上限を超える場合も矛盾。
        self.assertTrue(detect_instruction_conflicts(entries(
            ('CLAUDE.md', 'ファイルは100行以上\n'),
            ('AGENTS.md', 'ファイルは50行以内\n'))))
        # 同じ上限の繰り返しは矛盾ではない。
        self.assertEqual(detect_instruction_conflicts(entries(
            ('CLAUDE.md', 'ファイルは1000行以内\n'),
            ('AGENTS.md', 'ファイルは1000行以内\n'))), [])

    def test_format_values(self):
        self.assertEqual(len(detect_instruction_conflicts(entries(
            ('CLAUDE.md', '改行コードはLFにすること\n'),
            ('AGENTS.md', '改行コードはCRLF\n')))), 1)
        self.assertEqual(len(detect_instruction_conflicts(entries(
            ('CLAUDE.md', 'インデントはタブ\n'),
            ('AGENTS.md', 'インデントはスペース4\n')))), 1)

    def test_false_positive_avoidance(self):
        cases = [
            # コードブロック内は例示として扱わない。
            entries(('CLAUDE.md',
                     '```\nタブ文字は禁止\n```\nタブ文字を使うこと\n')),
            # 引用行・例示文は規則として扱わない。
            entries(('CLAUDE.md',
                     '> タブ文字は禁止\nタブ文字を使うこと\n')),
            entries(('CLAUDE.md',
                     '例えばタブ文字は禁止と書く\nタブ文字を使うこと\n')),
            entries(('CLAUDE.md',
                     '「タブ文字は禁止」という記述は例である\n'
                     'タブ文字を使うこと\n')),
            # 否定の否定・「必須ではない」は極性化しない。
            entries(('CLAUDE.md',
                     'タブ文字は必須ではない\nタブ文字は禁止\n')),
            entries(('CLAUDE.md',
                     'タブ文字を使わないことはない\nタブ文字は禁止\n')),
            # 条件付き・例外は判定対象外（未検出として残る）。
            entries(('CLAUDE.md',
                     '生成ファイルの場合はタブ文字は禁止\n'
                     'タブ文字を使うこと\n')),
            # 対象が違う指定同士は矛盾ではない。
            entries(('CLAUDE.md', 'タブ文字を使うこと\n'),
                    ('AGENTS.md', 'スペース文字は禁止\n')),
            # 兄弟ディレクトリ同士は同じファイルへ同時には効かない。
            entries(('a/CLAUDE.md', 'タブ文字を使うこと\n'),
                    ('b/AGENTS.md', 'タブ文字は禁止\n')),
            # 同義語の言い換えは機械検出できない（未検出として残る）。
            entries(('CLAUDE.md', 'タブ文字を使うこと\n'),
                    ('AGENTS.md', 'tab文字は禁止\n')),
        ]
        for case in cases:
            self.assertEqual(detect_instruction_conflicts(case), [], case)


class CollectAndRequireTest(unittest.TestCase):
    def test_collect_reports_conflicts_and_check_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'CLAUDE.md').write_text(
                'タブ文字を使うこと\n', encoding='utf-8')
            (root / 'src').mkdir()
            (root / 'src' / 'AGENTS.md').write_text(
                'タブ文字は禁止\n', encoding='utf-8')
            result = collect_instructions(root, ['src/a.py'])
            self.assertEqual(result['conflict_check'], 'detected')
            self.assertEqual(len(result['conflicts']), 1)
            with self.assertRaisesRegex(ValueError, '矛盾を検出'):
                require_instructions(result, 'project')

    def test_missing_and_none_detected_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = collect_instructions(root, ['a.py'])
            self.assertTrue(result['missing'])
            self.assertEqual(result['conflict_check'], 'missing')
            (root / 'CLAUDE.md').write_text('規約\n', encoding='utf-8')
            result = collect_instructions(root, ['a.py'])
            self.assertEqual(result['conflict_check'], 'none_detected')
            self.assertEqual(result['conflicts'], [])
            require_instructions(result, 'project')


class JobInstructionConflictTest(unittest.TestCase):
    """ジョブ経路: 矛盾があればモデルを呼ばずに停止する。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base = root / 'studio'
        self.base.mkdir()
        self.project = root / 'project'
        (self.project / 'src').mkdir(parents=True)
        (self.project / 'CLAUDE.md').write_text(
            'タブ文字を使うこと\n', encoding='utf-8')
        (self.project / 'src' / 'AGENTS.md').write_text(
            'タブ文字は禁止\n', encoding='utf-8')
        (self.project / 'src' / 'a.py').write_text(
            'value = 1\n', encoding='utf-8')
        self.config = {'models': {}, 'development': {
            'enabled': True,
            'workspaces': {'self': str(self.base),
                           'project': str(self.project)}}}
        self.prompts = []

        async def ask(role, prompt):
            self.prompts.append((role, prompt))
            return 'plan'

        def db():
            conn = sqlite3.connect(self.base / 'chats.sqlite3')
            conn.row_factory = sqlite3.Row
            return conn

        self.jobs = Jobs(db, self.base, self.config, ask)

    def test_job_stops_before_model_on_conflict(self):
        async def scenario():
            job = self.jobs.submit({'goal': 'valueを2に',
                                    'files': ['src/a.py'],
                                    'workspace': 'project'})
            for _ in range(500):
                row = self.jobs.get(job['id'])
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('job timed out')

        row = asyncio.run(scenario())
        self.assertEqual(row['status'], 'failed', row)
        self.assertIn('矛盾', row['error'])
        self.assertIn('CLAUDE.md:1', row['error'])
        self.assertIn('src/AGENTS.md:1', row['error'])
        self.assertEqual(self.prompts, [])
        # 実ソースは無傷。
        self.assertEqual((self.project / 'src' / 'a.py').read_text(),
                         'value = 1\n')
        # イベントにも本文なしで根拠が残る。
        events = self.jobs.events(row['id'])['events']
        kinds = [e['kind'] for e in events]
        self.assertIn('project_instructions', kinds)


if __name__ == '__main__':
    unittest.main()
