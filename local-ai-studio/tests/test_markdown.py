"""チャット本文Markdown変換（studio.markdown）のテスト。

確認すること:
- 数式区切り（$$..$$、\\[..\\]、\\(..\\ )、$..$）はテキストとして温存され、
  Markdownのエスケープ処理でTeXが壊れない。
- 通貨表記の並び（$5 から $10 等）は数式と誤認せず、間の強調などの
  Markdownが通常どおり効く。
- 生HTMLは無効化されたままである。
- 表示側（MathJax）でも単独 $..$ の通貨判定がサーバ側と整合し、
  通貨ペアを数式描画せず本物のインライン数式は壊さない。
実ネットワーク・実ブラウザは使わない。表示側の変換関数は node があれば実行して検証する。
"""
import json
import pathlib
import re
import shutil
import subprocess
import unittest

from studio.markdown import render_markdown
from tests.static_text import read_static

ROOT = pathlib.Path(__file__).resolve().parents[1]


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



class DisplayMathJaxTest(unittest.TestCase):
    """表示側 MathJax の $..$ 判定がサーバ側と整合すること。

    MathJax の inlineMath に $..$ を入れると通貨ペアまで数式化するため、
    index-core.js の convertInlineMath がサーバ側と同じ基準で判定し、
    本物の数式だけ \\(..\\) へ変換してから typeset する構成を固定する。
    """

    def setUp(self):
        self.html = (ROOT / 'static' / 'index.html').read_text(encoding='utf-8')
        self.core = (ROOT / 'static' / 'index-core.js').read_text(encoding='utf-8')
        self.render = (ROOT / 'static' / 'index-render.js').read_text(encoding='utf-8')
        self.history = (ROOT / 'static' / 'index-history.js').read_text(encoding='utf-8')

    def test_dollar_not_in_inline_math(self):
        # $..$ を MathJax に直接判定させない。$$..$$ の表示数式は残す。
        self.assertIn("inlineMath:[['\\\\(','\\\\)']]", self.html)
        self.assertNotIn("['$','$']", self.html)
        self.assertIn("displayMath:[['\\\\[','\\\\]'],['$$','$$']]", self.html)

    def test_typeset_goes_through_currency_check(self):
        # typeset の入口は変換を挟む typesetMath に一本化する。
        self.assertIn('await typesetMath(el);', self.render)
        self.assertIn("await typesetMath($('messages'));", self.history)
        self.assertNotIn('typesetPromise', self.render)
        self.assertNotIn('typesetPromise', self.history)
        # MathJax 読み込み前でも変換を済ませ、自動 typeset で拾える順序にする。
        self.assertIn('prepareInlineMath(el);\n    if(window.MathJax?.typesetPromise)',
                      self.core)
        # コード内の $ を書き換えないよう pre/code は変換対象外。
        self.assertIn("closest('script,noscript,style,textarea,pre,code,mjx-container')",
                      self.core)

    @unittest.skipUnless(shutil.which('node'), 'node が無い環境では変換関数の実行検証を省略')
    def test_convert_inline_math(self):
        match = re.search(r'function convertInlineMath\(text\)\{.*?\n\}\n',
                          self.core, re.DOTALL)
        self.assertIsNotNone(match, 'convertInlineMath が見つからない')
        cases = {
            # 本物のインライン数式は \(..\) へ変換される。
            '$x^2$': '\\(x^2\\)',
            '$x_1 + y_2$': '\\(x_1 + y_2\\)',
            '$a_b$ と $c_d$': '\\(a_b\\) と \\(c_d\\)',
            # 通貨ペア・金額の並びはそのまま（数式描画しない）。
            '$5から$10': '$5から$10',
            '$5から$10から$20': '$5から$10から$20',
            '価格は $5 から $10 です': '価格は $5 から $10 です',
            '合計 $5 です': '合計 $5 です',
            # 前後空白・改行を含むものは通常文（サーバ側と同じ）。
            'a $ *b* $ c': 'a $ *b* $ c',
            '$x\ny$': '$x\ny$',
            # 通貨ペアの後に本物の数式があれば、そちらだけ変換される。
            '$5から$10、式は $x+1$': '$5から$10、式は \\(x+1\\)',
            # 表示数式・括弧数式・エスケープはそのまま通す。
            '$$x^2$$ と $y$': '$$x^2$$ と \\(y\\)',
            '\\(x+1\\)': '\\(x+1\\)',
            '\\[x^2\\]': '\\[x^2\\]',
            '\\$5 と \\$10': '\\$5 と \\$10',
        }
        script = (match.group(0)
                  + 'const cases=JSON.parse(process.argv[1]);'
                  + 'console.log(JSON.stringify(cases.map(convertInlineMath)));')
        proc = subprocess.run(
            ['node', '-e', script, json.dumps(list(cases))],
            capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), list(cases.values()))


class SafetyTest(unittest.TestCase):
    def test_raw_html_is_escaped(self):
        out = html('<script>alert(1)</script>')
        self.assertNotIn('<script>', out)

    def test_empty_text(self):
        self.assertEqual(html('').strip(), '')



class MarkdownDisplayTest(unittest.TestCase):
    """打ち消し・表・コード・\$ 温存と、表示側CSS/JSの契約。"""

    def test_strikethrough_rendered(self):
        out = html('~~旧案~~ と **新案**')
        self.assertIn('<s>旧案</s>', out)
        self.assertIn('<strong>新案</strong>', out)

    def test_strikethrough_not_in_code_or_math(self):
        self.assertNotIn('<s>', html('`~~x~~`'))
        out = html('$a~~b$')
        self.assertIn('$a~~b$', out)
        self.assertNotIn('<s>', out)

    def test_escaped_dollar_preserved_for_display_side(self):
        # \$ のバックスラッシュを落とすと表示側が $..$ を数式と誤認する。
        self.assertIn(r'\$x_1\$', html(r'\$x_1\$'))
        self.assertIn(r'\$5', html(r'価格は \$5 です'))

    def test_table_rendered_with_alignment(self):
        out = html('| 名前 | 値 |\n| --- | ---: |\n| a | 1 |')
        self.assertIn('<table>', out)
        self.assertIn('<th scope="col">名前</th>', out)
        # 整列指定のある見出しセルも列見出しとして示す。
        self.assertEqual(out.count('scope="col"'), 2)
        self.assertIn('text-align:right', out)
        self.assertIn('>1</td>', out)

    def test_code_block_highlight_and_language_class(self):
        out = html('```python\nx = 1\n```')
        self.assertIn('language-python', out)
        self.assertIn('<span class=', out)  # pygments のハイライトspan
        self.assertIn('<code>x</code>', html('`x`'))

    def test_unknown_language_falls_back_to_plain_code(self):
        out = html('```no-such-lang\nhello\n```')
        self.assertIn('hello', out)

    def test_headings_are_demoted_below_screen_headings(self):
        # 回答内の # が画面の h1（画面名）と同格に並ぶと見出し階層が
        # 壊れるため、本文見出しは2段下げる（h4以降は h6 で止める）。
        out = html('# 大見出し\n\n## 中見出し\n\n#### 小見出し')
        self.assertIn('<h3>大見出し</h3>', out)
        self.assertIn('<h4>中見出し</h4>', out)
        self.assertIn('<h6>小見出し</h6>', out)
        self.assertNotIn('<h1>', out)
        self.assertNotIn('<h2>', out)
        # コードブロック内の見出し記号は変換対象にしない。
        self.assertIn('# 見出しではない', html('```\n# 見出しではない\n```'))

    def test_links_and_images_stay_disabled(self):
        self.assertNotIn('<a ', html('[x](https://example.com)'))
        self.assertNotIn('<img', html('![x](https://example.com/a.png)'))

    def test_display_css_and_code_label_contract(self):
        css = read_static("index.css")
        render = (ROOT / 'static' / 'index-render.js').read_text(encoding='utf-8')
        # インラインコードの地色・表見出し・見出しスケール（画面のみ）。
        self.assertIn('.rendered :not(pre)>code', css)
        self.assertIn('.rendered th{background:', css)
        # 本文見出しは h3 以降へ格下げされるため、最大サイズは h3。
        self.assertIn('.rendered h3{font-size:1.5em}', css)
        self.assertNotIn('.rendered h1{font-size', css)
        self.assertIn('.codeLang{', css)
        # コードブロックの言語ラベルと、コピー後ラベルの復帰。
        # 復帰時は読み上げ名（言語・行数入り）も元へ戻す（タスクP）。
        self.assertIn("label.className='codeLang'", render)
        self.assertIn("copyTimer=setTimeout(()=>{b.textContent='コードをコピー';"
                      "b.ariaLabel=codeDesc+'をコピー';b.title=b.ariaLabel},2000)",
                      render)


if __name__ == '__main__':
    unittest.main()
