# -*- coding: utf-8 -*-
"""自動適用出口条件v2（DESIGN_RECORD §52）の弱体化検出テスト。"""
import unittest

from studio.promotion import _is_product_file, _test_weakening_reasons

OLD = """
import unittest


class SampleTest(unittest.TestCase):
    def test_value(self):
        self.assertEqual(compute(), 8)
        self.assertIn('x', text())

    def test_other(self):
        assert compute() > 0
"""


class WeakeningDetectionTest(unittest.TestCase):
    def test_invariant_replacement_is_not_weakening(self):
        # 固定件数→全件性の不変条件化は弱体化でない。
        new = OLD.replace(
            "self.assertEqual(compute(), 8)",
            "self.assertEqual(count_all(), count_ok())\n"
            "        self.assertGreater(count_all(), 0)")
        self.assertEqual(_test_weakening_reasons(OLD, new), [])

    def test_expected_literal_update_is_not_weakening(self):
        # 期待値リテラル更新は混在停止側で扱い、ここでは止めない。
        new = OLD.replace("compute(), 8", "compute(), 9")
        self.assertEqual(_test_weakening_reasons(OLD, new), [])

    def test_assertion_removal_is_weakening(self):
        new = OLD.replace("        self.assertIn('x', text())\n", "")
        self.assertTrue(_test_weakening_reasons(OLD, new))

    def test_test_function_removal_is_weakening(self):
        new = OLD.split("    def test_other")[0]
        self.assertTrue(_test_weakening_reasons(OLD, new))

    def test_skip_addition_is_weakening(self):
        new = OLD.replace("    def test_value",
                          "    @unittest.skip('x')\n    def test_value")
        self.assertTrue(_test_weakening_reasons(OLD, new))

    def test_trivial_assertion_is_weakening(self):
        new = OLD.replace("self.assertEqual(compute(), 8)",
                          "self.assertTrue(True)")
        self.assertTrue(_test_weakening_reasons(OLD, new))

    def test_assert_statement_constant_change_is_weakening(self):
        # 既存§50テスト（assert True→assert False）と同じ形。
        self.assertTrue(_test_weakening_reasons(
            "assert True\n", "assert False\n"))

    def test_syntax_error_is_weakening(self):
        self.assertTrue(_test_weakening_reasons(OLD, "def broken(:\n"))

    def test_product_file_classification(self):
        self.assertTrue(_is_product_file("studio/promotion.py"))
        self.assertTrue(_is_product_file("static/remote.html"))
        self.assertFalse(_is_product_file("tests/test_sample.py"))
        self.assertFalse(_is_product_file("tests/static_text.py"))
        self.assertFalse(_is_product_file("CHANGELOG.md"))


if __name__ == "__main__":
    unittest.main()
