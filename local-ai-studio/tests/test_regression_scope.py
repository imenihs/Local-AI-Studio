# -*- coding: utf-8 -*-
"""候補検証の回帰テスト範囲: 関係箇所のみ / 文書は対象外 / 全件は明示。"""
import asyncio
import tempfile
import unittest
from pathlib import Path

from studio.test_runner import run_regressions, select_related_tests


class RegressionScopeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.candidate = Path(self.tmp.name)
        (self.candidate / 'tests').mkdir()
        (self.candidate / 'tests' / '__init__.py').write_text('', encoding='utf-8')
        (self.candidate / 'tests' / 'test_alpha.py').write_text(
            'import unittest\nfrom studio.alpha import VALUE\n'
            'class T(unittest.TestCase):\n'
            '    def test_value(self): self.assertEqual(VALUE, 1)\n',
            encoding='utf-8')
        (self.candidate / 'tests' / 'test_beta.py').write_text(
            'import unittest\nclass T(unittest.TestCase):\n'
            '    def test_ok(self): self.assertTrue(True)\n', encoding='utf-8')
        (self.candidate / 'studio').mkdir()
        (self.candidate / 'studio' / '__init__.py').write_text('', encoding='utf-8')
        (self.candidate / 'studio' / 'alpha.py').write_text('VALUE = 1\n', encoding='utf-8')
        self.config = {'development': {'allow_host_test_execution': True}}

    def test_document_only_is_not_applicable_not_pass(self):
        sel = select_related_tests(self.candidate, ['CLAUDE.md', 'docs/x.txt'])
        self.assertEqual(sel['test_scope'], 'skipped')
        result = asyncio.run(run_regressions(
            self.candidate, self.config, changed_files=['CLAUDE.md']))
        self.assertEqual(result['status'], 'not_applicable')
        self.assertNotEqual(result['status'], 'pass')
        self.assertEqual(result['test_scope'], 'skipped')

    def test_code_change_selects_related_only(self):
        sel = select_related_tests(self.candidate, ['studio/alpha.py'])
        self.assertEqual(sel['test_scope'], 'related')
        self.assertEqual(sel['selected_tests'], ['test_alpha'])

    def test_unmapped_code_falls_back_to_full(self):
        sel = select_related_tests(self.candidate, ['studio/unknown_xyz.py'])
        self.assertEqual(sel['test_scope'], 'full')
        self.assertIn('全件', sel['selection_reason'])

    def test_mixed_document_and_code_runs_related(self):
        sel = select_related_tests(self.candidate, ['README.md', 'studio/alpha.py'])
        self.assertEqual(sel['test_scope'], 'related')
        self.assertEqual(sel['selected_tests'], ['test_alpha'])

    def test_changed_test_file_selects_itself(self):
        sel = select_related_tests(self.candidate, ['tests/test_beta.py'])
        self.assertEqual(sel['selected_tests'], ['test_beta'])


if __name__ == '__main__':
    unittest.main()
