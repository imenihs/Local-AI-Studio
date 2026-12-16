# -*- coding: utf-8 -*-
"""候補検証の回帰テスト範囲: 関係箇所のみ / 文書は対象外 / 全件は明示。"""
import asyncio
import tempfile
import unittest
from pathlib import Path

from studio.test_runner import (regression_timeout, run_regressions,
                                select_related_tests)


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


class VerificationLevelTest(unittest.TestCase):
    def setUp(self):
        RegressionScopeTest.setUp(self)

    def test_none_skips_regressions_not_pass(self):
        result = asyncio.run(run_regressions(
            self.candidate, self.config, changed_files=['studio/alpha.py'],
            verification_level='none'))
        self.assertEqual(result['status'], 'not_applicable')
        self.assertNotEqual(result['status'], 'pass')
        self.assertEqual(result['test_scope'], 'none')
        self.assertEqual(result['verification_level'], 'none')

    def test_related_script_selects_startup_tests(self):
        (self.candidate / 'tests' / 'test_start_scripts.py').write_text(
            'import unittest\n# start.bat / stop.bat の起動確認\n'
            'class T(unittest.TestCase):\n'
            '    def test_ok(self): self.assertTrue(True)\n', encoding='utf-8')
        sel = select_related_tests(self.candidate, ['reboot.bat'], explicit=True)
        self.assertEqual(sel['test_scope'], 'related')
        self.assertIn('test_start_scripts', sel['selected_tests'])

    def test_explicit_related_unmapped_does_not_fall_back_to_full(self):
        result = asyncio.run(run_regressions(
            self.candidate, self.config,
            changed_files=['studio/unknown_xyz.py'],
            verification_level='related'))
        self.assertEqual(result['test_scope'], 'related')
        self.assertEqual(result['status'], 'not_applicable')
        self.assertIn('未検証', result['selection_reason'])

    def test_full_regression_compat_means_full(self):
        sel = select_related_tests(self.candidate, ['studio/alpha.py'])
        self.assertEqual(sel['test_scope'], 'related')
        result = asyncio.run(run_regressions(
            self.candidate, {'development': {}},
            changed_files=['studio/alpha.py'], full_regression=True,
            verification_level='none'))
        self.assertEqual(result['test_scope'], 'full')
        self.assertEqual(result['verification_level'], 'full')

    def test_invalid_level_rejected(self):
        with self.assertRaises(ValueError):
            asyncio.run(run_regressions(
                self.candidate, self.config, verification_level='everything'))

class RegressionTimeoutTest(unittest.TestCase):
    """full は180秒では完走しないため範囲別タイムアウトを固定する。"""

    def test_defaults_related_180_full_1800(self):
        self.assertEqual(regression_timeout({}, 'related'), 180)
        self.assertEqual(regression_timeout({}, 'full'), 1800)

    def test_legacy_timeout_kept_for_related_but_full_has_floor(self):
        # 従来経路は test_timeout_seconds 既定180を渡す。related は現行維持、
        # full は180のままでは全件がtimeout未完になるため1800を下限にする。
        self.assertEqual(regression_timeout({}, 'related', 180), 180)
        self.assertEqual(regression_timeout({}, 'related', 300), 300)
        self.assertEqual(regression_timeout({}, 'full', 180), 1800)

    def test_config_override_wins(self):
        config = {'development': {'regression_timeouts': {'related': 60, 'full': 900}}}
        self.assertEqual(regression_timeout(config, 'related', 180), 60)
        self.assertEqual(regression_timeout(config, 'full', 180), 900)

    def test_invalid_config_rejected_not_silently_defaulted(self):
        for raw in ({'full': 5}, {'full': 1801}, {'full': True},
                    {'full': '1800'}, {'everything': 60}, 'full'):
            with self.assertRaises(ValueError, msg=repr(raw)):
                regression_timeout(
                    {'development': {'regression_timeouts': raw}}, 'full')

    def test_invalid_scope_and_timeout_rejected(self):
        with self.assertRaises(ValueError):
            regression_timeout({}, 'none')
        with self.assertRaises(ValueError):
            regression_timeout({}, 'related', 0)

    def test_full_run_reports_effective_timeout(self):
        RegressionScopeTest.setUp(self)
        result = asyncio.run(run_regressions(
            self.candidate, {'development': {}},
            changed_files=['studio/alpha.py'], verification_level='full',
            timeout=180))
        self.assertEqual(result['test_scope'], 'full')
        self.assertEqual(result['timeout_seconds'], 1800)

