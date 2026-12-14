"""チャット本文Markdown変換（studio.markdown）のテスト。

確認すること:
- 数式区切り（$$..$$、\\[..\\]、\\(..\\ )、$..$）はテキストとして温存され、
  Markdownのエスケープ処理でTeXが壊れない。
- 通貨表記の並び（$5 から $10 等）は数式と誤認せず、間の強調などの
  Markdownが通常どおり効く。
- 生HTMLは無効化されたままである。
実ネットワーク・実ブラウザは使わない。
"""
import unittest

from studio.markdown import render_markdown


def html(text):
    return render_markdown({'text': text})['html']


class MathPreservationTest(unittest.TestCase):
    def test_inline_math_preserved(self):
        self.assertIn('$x_1 + y_2$', html('$x_1 + y_2$'))

    def test_display_math_preserved(self):
        self.assertIn('$$x^2$$', html('$$x^2$$'))

    def test_bracket_math_preserved(self):
        self.assertIn('\\[x^2\\]', html('\\[x^2\\]'))
        self.assertIn('\\(x+1\\)', html('\\(x+1\\)'))

    def test_math_with_underscores_not_emphasised(self):
        # 数式内の _ で強調化されるとTeXが壊れるため温存されること。
        out = html('$a_b$ と $c_d$')
        self.assertIn('$a_b$', out)
        self.assertIn('$c_d$', out)
        self.assertNotIn('<em>', out)


class CurrencyNotMathTest(unittest.TestCase):
    def test_currency_pair_keeps_markdown_between(self):
        out = html('価格は $5 *特価* $10 です')
        self.assertIn('<em>特価</em>', out)
        self.assertIn('$5', out)
        self.assertIn('$10', out)

    def test_currency_pair_then_real_math(self):
        out = html('$5 から $10、式は $x+1$')
        self.assertIn('$x+1$', out)
        self.assertIn('$5', out)
        self.assertIn('$10', out)

    def test_spaced_dollars_are_plain_text(self):
        out = html('a $ *b* $ c')
        self.assertIn('<em>b</em>', out)

    def test_single_dollar_amount_unchanged(self):
        self.assertIn('$5', html('合計 $5 です'))


class SafetyTest(unittest.TestCase):
    def test_raw_html_is_escaped(self):
        out = html('<script>alert(1)</script>')
        self.assertNotIn('<script>', out)

    def test_empty_text(self):
        self.assertEqual(html('').strip(), '')


if __name__ == '__main__':
    unittest.main()
