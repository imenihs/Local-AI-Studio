"""印刷・表示テーマ（ライト配色・印刷・強制カラー）の回帰テスト（担当AY）。

既定は従来どおりダーク固定の見た目を保ち、OS がライト設定のときだけ
ライト配色へ切り替える。印刷では操作 UI を除いて本文を全展開する。
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
              for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(fg, bg):
    hi, lo = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _media_block(css, query):
    # 対象メディアクエリの開始から、次に現れる同階層の @media / 末尾まで。
    start = css.index(query)
    rest = css[start + len(query):]
    nxt = rest.find("\n@media")
    return rest if nxt < 0 else rest[:nxt]


class PrintThemeUiTest(unittest.TestCase):
    def setUp(self):
        self.index = (ROOT / "static" / "index.css").read_text(encoding="utf-8")
        self.remote = (ROOT / "static" / "remote.css").read_text(encoding="utf-8")
        self.dev_css = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        self.dev_html = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        self.index_html = (ROOT / "static" / "index.html").read_text(
            encoding="utf-8")
        self.remote_html = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")

    def test_dark_remains_the_default(self):
        # ライト化は OS 設定追随のみで、既定のダーク配色は変えない。
        for css in (self.index, self.remote):
            self.assertIn(":root{color-scheme:dark;", css)
            self.assertLess(css.index("color-scheme:dark"),
                            css.index("@media(prefers-color-scheme:light)"))

    def test_light_theme_contrast_meets_wcag_aa(self):
        for css in (self.index, self.remote):
            light = _media_block(css, "@media(prefers-color-scheme:light)")
            self.assertIn("color-scheme:light", light)
            variables = dict(re.findall(
                r"--(bg|side|surface|muted|accent|text|good|warn|bad):"
                r"(#[0-9a-fA-F]{6})", light))
            backgrounds = [variables[k] for k in ("bg", "side", "surface")
                           if k in variables]
            for fg in ("muted", "accent", "text", "good", "warn", "bad"):
                if fg not in variables:
                    continue
                for bg in backgrounds:
                    self.assertGreaterEqual(
                        _contrast(variables[fg], bg), 4.5,
                        f"ライト配色 --{fg} on {bg} が WCAG AA 未満")

    def test_print_expands_chat_without_operation_ui(self):
        printed = _media_block(self.index, "@media print")
        # サイドバー・ヘッダー・入力欄・履歴ナビ・ダイアログは印刷しない。
        self.assertIn("aside,header,.composer,#historyNav,dialog,.codeTools,"
                      ".skipLink{display:none!important}", printed)
        # 画面用の高さ・スクロール制限を外し本文を全展開する。
        self.assertIn("height:auto", printed)
        self.assertIn("#scroll{overflow:visible}", printed)
        self.assertIn("max-width:none", printed)
        # 白地黒文字。ハイライトのトークン色も黒へそろえる。
        self.assertIn("background:#ffffff;color:#000000", printed)
        self.assertIn(".rendered pre *{color:#000000!important", printed)
        self.assertIn("white-space:pre-wrap", printed)

    def test_print_expands_remote_settings_without_navigation(self):
        printed = _media_block(self.remote, "@media print")
        self.assertIn(".remote-sidebar,button,.skipLink"
                      "{display:none!important}", printed)
        self.assertIn(".workspace{display:block;min-height:auto}", printed)
        self.assertIn(".result{max-height:none;overflow:visible}", printed)

    def test_forced_colors_keep_boundaries_visible(self):
        for css in (self.index, self.remote):
            forced = _media_block(css, "@media(forced-colors:active)")
            self.assertIn("border:1px solid CanvasText", forced)
            self.assertIn("outline-color:Highlight", forced)


    def test_dev_light_theme_matches_other_screens(self):
        # dev画面だけライト配色が無く、OSがライト設定でもダーク固定
        # だった（タスクCG）。既定ダークは残し、ライト時の文字色は
        # 背景・パネル両方で WCAG AA を満たすこと。
        self.assertIn(":root{color-scheme:dark;", self.dev_css)
        self.assertLess(self.dev_css.index("color-scheme:dark"),
                        self.dev_css.index("@media(prefers-color-scheme:light)"))
        light = _media_block(self.dev_css, "@media(prefers-color-scheme:light)")
        self.assertIn("color-scheme:light", light)
        variables = dict(re.findall(
            r"--(bg|panel|muted|accent|text|bad|ok):(#[0-9a-fA-F]{6})",
            light))
        for fg in ("text", "muted", "accent", "bad", "ok"):
            for bg in ("bg", "panel"):
                self.assertGreaterEqual(
                    _contrast(variables[fg], variables[bg]), 4.5,
                    f"devライト配色 --{fg} on --{bg} が WCAG AA 未満")
        # 変数でない固定色（入力欄・差分・選択中ジョブ）も上書きする。
        self.assertIn("button,input,select,textarea{background:#ffffff",
                      light)
        self.assertIn("#diffText .diff-add{color:#166534}", light)
        self.assertIn(".job.selected{background:#d7e3fb}", light)

    def test_print_expands_dev_without_operation_ui(self):
        # dev画面だけ印刷用スタイルが無く、ダーク配色のまま操作UI
        # ごと印刷され、差分・検証結果が切れていた（タスクCF）。
        printed = _media_block(self.dev_css, "@media print")
        self.assertIn("header,.sidebar,button,.skipLink,#globalError,"
                      "#jobNotify{display:none!important}", printed)
        self.assertIn(".layout{display:block;max-width:none;padding:0}",
                      printed)
        self.assertIn("pre{max-height:none;overflow:visible", printed)
        self.assertIn("background:#ffffff;color:#000000", printed)
        # 差分の色分けは白地では読めないため黒へそろえる。
        self.assertIn("#diffText .diff-add,#diffText .diff-del,"
                      "#diffText .diff-hunk,#diffText .diff-meta"
                      "{color:#000000}", printed)

    def test_theme_color_and_favicon_match_screen_background(self):
        # ブラウザの枠色が画面背景と食い違うと、ライト設定でも
        # ダークの帯が残る。theme-color は各画面の --bg とそろえ、
        # favicon は外部取得なしのデータURIでタブを識別できるようにする。
        for page, dark, light in (
                (self.index_html, "#212224", "#ffffff"),
                (self.remote_html, "#212224", "#ffffff"),
                (self.dev_html, "#181818", "#eef0f3")):
            self.assertIn(
                f'<meta name="theme-color" '
                f'media="(prefers-color-scheme: dark)" content="{dark}">',
                page)
            self.assertIn(
                f'<meta name="theme-color" '
                f'media="(prefers-color-scheme: light)" content="{light}">',
                page)
            self.assertIn('<link rel="icon" href="data:image/svg+xml,',
                          page)

    def test_prefers_contrast_strengthens_all_screens(self):
        # コントラストを強めるOS設定（強制カラーモードとは別）では、
        # 補助文字・境界を濃くし、リンクは下線でも示し、無効ボタン
        # の薄さを緩める。ライト配色では明るい地向けへ上書きする。
        for css in (self.index, self.remote, self.dev_css):
            block = _media_block(css, "@media(prefers-contrast:more)")
            self.assertIn("--muted:#d6d8dc;--border:#9aa0a8", block)
            self.assertIn("a{text-decoration:underline}", block)
            self.assertIn("button:disabled{opacity:.75}", block)
            light = _media_block(
                css,
                "@media(prefers-color-scheme:light) and "
                "(prefers-contrast:more)")
            self.assertIn("--muted:#1f2937;--border:#4b5563", light)
            # ライト上書きはダーク向けブロックより後に置く。
            self.assertLess(css.index("@media(prefers-contrast:more)"),
                            css.index("and (prefers-contrast:more)"))


if __name__ == "__main__":
    unittest.main()
