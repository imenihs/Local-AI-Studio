"""セッション期限カウントダウン画面表示（担当AK）の回帰テスト。

API（担当AI）が返す session_expires_at / 残り秒数を画面側が表示する
経路を固定する。実ブラウザでの認証後通し確認は未実施のため、静的な
配線確認に留める（既存の画面UXテストと同じ方式）。
"""
import pathlib
import unittest
from tests.static_text import read_static

ROOT = pathlib.Path(__file__).resolve().parents[1]


class SessionExpiryUiTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.css = read_static("index.css")
        self.ui = (ROOT / "static" / "index-ui.js").read_text(encoding="utf-8")

    def test_header_has_countdown_element_without_live_announcements(self):
        # 毎分の更新を読み上げさせないため role=timer / aria-live=off。
        self.assertIn('<span id="sessionExpiry" role="timer" '
                      'aria-live="off" hidden></span>', self.html)
        self.assertIn("#sessionExpiry{", self.css)
        self.assertIn("#sessionExpiry.warn{", self.css)

    def test_expiry_comes_from_me_and_password_response(self):
        # 初期化・ログイン後は再読込で /api/auth/me から取る（renderAccount連携）。
        self.assertIn("updateSessionExpiry(me);", self.ui)
        # パスワード変更で更新されたセッション期限へ追随する。
        self.assertIn("updateSessionExpiry(await api('/api/auth/password'",
                      self.ui)
        # 時計ずれ対策に残り秒数を epoch より優先する。
        self.assertIn("session_expires_in_seconds??source?.session_ttl_seconds",
                      self.ui)
        self.assertIn("sessionExpiresAt=at*1000", self.ui)

    def test_null_expiry_hides(self):
        # APIキー・中継セッション（期限null）と未ログイン（me=null）では
        # 表示しない。前ユーザの期限表示を残さない。
        self.assertIn("else sessionExpiresAt=null;", self.ui)
        self.assertIn("if(!sessionExpiresAt){el.hidden=true;", self.ui)

    def test_warning_and_expired_guidance(self):
        # 期限30分前から警告＋再ログイン案内、期限切れ後も案内を残す。
        self.assertIn("const warn=seconds<=30*60;", self.ui)
        self.assertIn("まもなくセッション期限切れ", self.ui)
        self.assertIn("再ログインで延長できます", self.ui)
        self.assertIn("セッション期限切れ。再度ログインしてください",
                      self.ui)
        # 期限切れでタイマーを止め、背景タブ復帰時は即時再描画する。
        self.assertIn("clearInterval(sessionExpiryTimer)", self.ui)
        self.assertIn("visibilitychange", self.ui)
        self.assertIn("function formatSessionRemaining(seconds)", self.ui)


if __name__ == "__main__":
    unittest.main()
