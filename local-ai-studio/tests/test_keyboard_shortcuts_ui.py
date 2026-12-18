"""ショートカット・キーボード操作（担当AX）の回帰テスト。

全体ショートカット（Ctrl/Cmd+K・Ctrl/Cmd+/・Ctrl/Cmd+Enter・Esc）、
チャット一覧の矢印移動、モーダルの初期フォーカスと復帰、
サイドバートグルの aria-expanded 同期を静的に固定する。
認証後本番画面の通し確認は未実施のため、既存の画面UXテストと
同じ静的確認に留める。
"""
import unittest
from pathlib import Path
from tests.static_text import read_static

ROOT = Path(__file__).resolve().parents[1] / "static"


def read(name):
    return read_static(name)


class KeyboardShortcutsUiTest(unittest.TestCase):
    def setUp(self):
        self.html = read("index.html")
        self.js = read("index-handlers.js")

    def test_shortcuts_are_discoverable_in_html(self):
        # 検索欄にショートカットを aria と title の両方で示し、
        # サイドバー下部にも常時表示して見つけられるようにする。
        self.assertIn('aria-keyshortcuts="Control+K Meta+K"', self.html)
        self.assertIn("Ctrl+K: 検索 / Ctrl+/: ショートカット一覧", self.html)
        self.assertIn('id="toggle" aria-label="チャット一覧を開閉" '
                      'aria-controls="sidebar" aria-expanded="false"',
                      self.html)

    def test_global_shortcuts_guard_ime_and_modal(self):
        # IME変換中・Alt併用では全体ショートカットを発火させない。
        self.assertIn("if(mod&&!e.altKey&&!e.isComposing)", self.js)
        # Ctrl/Cmd+K はモーダル表示中（背面が inert）に検索へ移さない。
        self.assertIn("if(key==='k'&&!e.shiftKey&&!$('modal').open)", self.js)
        self.assertIn("$('chatSearch').focus()", self.js)
        # Ctrl/Cmd+/ は一覧モーダル。表示中は二重に開かない。
        self.assertIn("function showShortcuts()", self.js)
        self.assertIn("if($('modal').open)return;", self.js)
        self.assertIn("キーボードショートカット", self.js)
        # Ctrl/Cmd+Enter は入力欄フォーカス時のみ送信する
        # （タッチ画面でも Enter 改行と両立させる）。
        self.assertIn("e.key==='Enter'&&document.activeElement===$('input')",
                      self.js)
        self.assertIn("$('form').requestSubmit()", self.js)

    def test_escape_clears_search_then_closes_sidebar(self):
        self.assertIn("e.key==='Escape'&&!e.isComposing&&!$('modal').open",
                      self.js)
        self.assertIn("$('chatSearch').value=''", self.js)
        self.assertIn("scheduleChatSearch()", self.js)
        self.assertIn("$('sidebar').classList.remove('open')", self.js)
        self.assertIn("$('toggle').focus()", self.js)

    def test_chat_list_arrow_navigation(self):
        # タイトルボタン間だけを移動し、名前変更・削除は Tab のまま。
        self.assertIn("'.chatitem>button:first-child'", self.js)
        for key in ("ArrowDown", "ArrowUp", "Home", "End"):
            self.assertIn(key, self.js)
        # 検索欄の↓が一覧先頭への入口になる。
        self.assertIn("$('chatSearch').addEventListener('keydown'", self.js)
        self.assertIn("$('list').addEventListener('keydown'", self.js)

    def test_modal_focus_moves_in_and_returns(self):
        # 表示時は最初の入力欄（無ければ閉じる）へ移す。
        self.assertIn("input:not([type=hidden]):not([disabled])", self.js)
        self.assertIn("||$('cancelModal')", self.js)
        # 閉じたら開いた要素へ戻し、消えた・隠れた場合は入力欄へ。
        self.assertIn("$('modal').addEventListener('close'", self.js)
        self.assertIn("back.isConnected&&!back.disabled"
                      "&&!back.closest('[hidden]')", self.js)
        self.assertIn("(usable?back:$('input')).focus({preventScroll:true})",
                      self.js)
        # サイドバー開閉状態をトグルの aria-expanded へ同期する。
        self.assertIn("function syncSidebarToggle()", self.js)
        self.assertIn("setAttribute('aria-expanded'", self.js)


if __name__ == "__main__":
    unittest.main()
