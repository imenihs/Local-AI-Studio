# -*- coding: utf-8 -*-
"""引用の区切りの揺れと、渡していないファイルの取り方（委任と調査の設計 §47.1）。

実際に読んだファイルと行を正しく書いた引用を、「path, 1-5行」のカンマの
せいで差し戻し、直すたびに20〜30秒の生成をくり返していた。
"""
import unittest

from studio.delegation_evidence import (parse_evidence_ref_ranges,
                                        validate_answer)

PATHS = {'shop/total.py', 'a.py', 'b.py', 'docs/x.md'}


class EvidenceSeparatorTest(unittest.TestCase):
    def test_separated_ranges_are_the_same_citation(self):
        for text, ranges in (
                ('shop/total.py, 1-5行', [(1, 5)]),
                ('shop/total.py、12行目', [(12, 12)]),
                ('shop/total.py, 行 3', [(3, 3)]),
                ('shop/total.py 行3', [(3, 3)]),
                ('shop/total.py, 行 3-5', [(3, 5)]),
                ('shop/total.py, L3-L5', [(3, 5)]),
                ('`shop/total.py`, 1-5', [(1, 5)]),
                ('shop/total.py, 1-2行, 4-5行', [(1, 2), (4, 5)])):
            with self.subTest(text):
                self.assertEqual(parse_evidence_ref_ranges(text, PATHS),
                                 ('shop/total.py', ranges))
        self.assertEqual(parse_evidence_ref_ranges('docs/x.md, 第3章', PATHS),
                         ('docs/x.md', []))

    def test_a_second_file_is_not_passed_unchecked(self):
        for text in ('a.py, b.py', 'a.py, b.py, 1-5行', 'a.py, 無い.py',
                     'c.py, 1-5行', 'a.pyx, 3行', '追加取得結果', 'path'):
            with self.subTest(text):
                self.assertIsNone(parse_evidence_ref_ranges(text, PATHS))

    def test_ranges_outside_what_was_given_are_still_refused(self):
        given = {'a.py': [(1, 5)]}
        self.assertIsNone(validate_answer(
            '値は2 [根拠: a.py, 1-5行]', 'prose', {'a.py'},
            supplied_ranges=given))
        for text in ('a.py, 4-9行', 'a.py, 行 9'):
            with self.subTest(text):
                error, _ = validate_answer('値は2 [根拠: %s]' % text, 'prose',
                                           {'a.py'}, supplied_ranges=given)
                self.assertIn('供給範囲外', error)

    def test_the_refusal_has_no_form_to_copy(self):
        # 直し方の例の [根拠: path] を、そのまま写して返すことがあった。
        _, how = validate_answer('無い [根拠: 追加取得結果]', 'prose', {'a.py'})
        self.assertNotIn('[根拠', how)
        self.assertIn('a.py', how)
        self.assertIn('見つからなかった', how)


if __name__ == '__main__':
    unittest.main()
