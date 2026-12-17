"""dev/remote 共通アカウント表示（担当AO）の回帰テスト。

メイン画面（担当AL/AK）と同じ主体・role・期限の文言契約を dev 画面と
remote 画面の両方に置く。認証後本番画面の通し確認は未実施のため、
既存の画面UXテストと同じ静的な配線・parity 確認に留める。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'static'

# 両画面で同一でなければならない文言契約（主体・種別・role・期限）。
SHARED_MARKERS = (
    'accountBadge',
    '/api/auth/me',
    '主体を確認中…',
    '中継ユーザー',
    '直接ユーザー',
    '共有キー接続',
    '個別アカウントではありません',
    '認証方式不明',
    '権限を確認できません',
    '未ログイン / 認証が必要',
    '主体表示の取得失敗',
    '管理者',
    '開発者',
    'チャット利用者',
    '相当',
    'セッション期限切れ。再度ログインしてください',
    'まもなくセッション期限切れ',
    '再ログインで延長できます',
    'セッション期限: 表示なし（中継・共有キーのため）',
    'session_expires_in_seconds',
    'session_expires_at',
    '30*60',
    'visibilitychange',
    'loadAccountBadge',
    'setAccountBadge(null)',
)


class AccountBadgeDevRemoteTest(unittest.TestCase):
    def setUp(self):
        self.dev = (ROOT / 'dev.html').read_text(encoding='utf-8')
        self.dev_css = (ROOT / 'dev.css').read_text(encoding='utf-8')
        self.remote_html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        self.remote_js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        self.remote_css = (ROOT / 'remote.css').read_text(encoding='utf-8')

    def test_badge_element_in_both_headers(self):
        # 毎秒のカウントダウン更新を読み上げさせない（担当AKと同じ）。
        for html in (self.dev, self.remote_html):
            self.assertIn('id="accountBadge"', html)
            self.assertIn('role="timer"', html)
            self.assertIn('aria-live="off"', html)
            ids = re.findall(r'\bid="([^"]+)"', html)
            self.assertEqual(ids.count('accountBadge'), 1)
        self.assertIn('.accountBadge', self.dev_css)
        self.assertIn('.account-badge', self.remote_css)
        self.assertIn('.account-badge.warn', self.remote_css)

    def test_shared_wording_parity(self):
        for marker in SHARED_MARKERS:
            self.assertIn(marker, self.dev, f'dev: {marker}')
            self.assertIn(marker, self.remote_js, f'remote: {marker}')

    def test_username_is_text_content_only(self):
        # username を innerHTML へ入れない（XSS防止）。
        for js in (self.dev, self.remote_js):
            self.assertNotIn('accountBadge").innerHTML', js)
            self.assertNotIn("accountBadge').innerHTML", js)
            self.assertIn('el.textContent', js)

    def test_dev_wiring(self):
        # 初期表示・接続成功後・手動更新で取得し、2秒自動更新では
        # /me を叩かない（カウントダウンはローカルタイマー）。
        self.assertIn('loadAccountBadge();if(signedIn)refresh();', self.dev)
        self.assertIn('signedIn=true;await refresh();await loadAccountBadge();',
                      self.dev)
        self.assertIn("$('refresh').onclick=()=>{if(connecting)return;loadAccountBadge();refresh()};",
                      self.dev)
        # refresh 本体の401でも前主体を残さない。
        self.assertIn('if(e.status===401){signedIn=false;setAccountBadge(null)}',
                      self.dev)

    def test_remote_wiring(self):
        # 初期表示と「状態を更新」で取得する。401はキー入力promptを
        # 既存 api() と共有し、失敗しても状態取得を止めない。
        self.assertIn('loadAccountBadge();\nloadStatus()', self.remote_js)
        self.assertIn('await loadAccountBadge(); await loadStatus();',
                      self.remote_js)
        # バッジの401判定用に api() が status を保持する。
        self.assertIn('err.status = res.status;', self.remote_js)


if __name__ == '__main__':
    unittest.main()
