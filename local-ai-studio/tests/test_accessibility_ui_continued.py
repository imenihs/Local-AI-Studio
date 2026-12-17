"""チャット・dev・remote画面アクセシビリティ回帰テストの続き。

tests/test_accessibility_ui.py が候補編集のファイル上限
（200,000バイト）へ達したため、タスクDT以降の追加分は
こちらへ分ける。
"""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AccessibilityUiContinuedTest(unittest.TestCase):
    def setUp(self):
        self.css = (ROOT / "static" / "index.css").read_text(
            encoding="utf-8")
        self.dev = (ROOT / "static" / "dev.html").read_text(
            encoding="utf-8")
        self.remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        self.screens = (self.css, self.dev, self.remote_css)

    def test_quote_marks_follow_language(self):
        # 引用符は言語によらず日本語の「」『』へ
        # そろえており、英語・中国語の引用まで
        # 日本語の引用符で出て言語の区別がつか
        # なかったため、言語に合わせた引用符へ
        # 切り替える（タスクDT）。
        for css in self.screens:
            self.assertIn(
                'q:lang(en),q:lang(zh){quotes:"\u201c" "\u201d" '
                '"\u2018" "\u2019"}', css)

    def test_block_math_does_not_widen_page(self):
        # 数式表示（MathJax）の器は横へはみ出さない
        # よう止めていたが、素のMathMLの数式は止めて
        # おらず、長い式が狭い画面で本文を横へ押し
        # 広げ得たため、表示数式だけ内側で横へ送れる
        # ようにする（タスクDT）。
        for css in self.screens:
            self.assertIn("math{max-width:100%}", css)
            self.assertIn(
                "math[display=block]{display:block;"
                "overflow-x:auto;overflow-y:hidden;"
                "padding:.4em 0;overscroll-behavior-x:contain}", css)

    def test_hreflang_link_shows_language(self):
        # リンク先の言語（hreflang）は読み上げへだけ
        # 伝わり見た目では分からず、開いてから読め
        # ない言語だと気づくことがあったため、別タブ・
        # ダウンロード・メール・電話の印が付くリンクを
        # 除き、言語コードを併記する（タスクDT）。
        for css in self.screens:
            self.assertIn(
                'a[hreflang]:not([target=_blank])'
                ':not([download]):not([href^="mailto:"])'
                ':not([href^="tel:"]):not([aria-haspopup])'
                '::after{content:" [" attr(hreflang) "]";'
                'font-size:.85em;color:var(--muted)}', css)


if __name__ == "__main__":
    unittest.main()
