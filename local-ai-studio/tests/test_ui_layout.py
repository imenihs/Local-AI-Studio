"""ボタン配置の分類（docs/設計/確定設計/画面の配置.md）の回帰テスト。

重複入口の再発防止が目的。/remote への入口はアカウントメニューの
「システム設定（他PC設定）」1つだけとし、低頻度の設定・計測は
サイドバー常時表示へ戻さない。認証後画面の目視確認の代替ではない。
"""
import unittest
from pathlib import Path

from studio.user_auth import ROLE_CATEGORIES

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'static'


def read(name):
    return (STATIC / name).read_text(encoding='utf-8')


class UiLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read('index.html')
        cls.ui_js = read('index-ui.js')
        cls.all_js = '\n'.join(read(n) for n in (
            'index-core.js', 'index-history.js', 'index-run.js',
            'index-ui.js', 'index-render.js', 'index-handlers.js'))

    def test_remote_entry_is_single_account_menu_button(self):
        # サイドバーの重複入口は置かない。
        self.assertNotIn('remoteSettings', self.html)
        self.assertNotIn('remoteSettings', self.all_js)
        # /remote への遷移はアカウントメニューの1か所だけ。
        self.assertEqual(self.all_js.count("appPath('/remote')"), 1)
        self.assertIn("$('accountSystem').onclick=()=>{if(busy||uploading||$('accountSystem').disabled)return;location.href=appPath('/remote')}",
                      self.ui_js)
        self.assertIn('システム設定（他PC設定）', self.html)
        # 入口はアカウントメニュー内にある。
        self.assertGreater(self.html.index('id="accountSystem"'),
                           self.html.index('id="accountArea"'))

    def test_operator_keeps_remote_entry(self):
        # 旧サイドバー入口は管理者・開発者の両方に出ていた。統合後も
        # 開発者が入口を失わないよう、他PC操作の権限があるかで決める。
        # 4つのロールでの実際の表示は test_role_matrix.py で確かめる。
        self.assertIn("individual&&categories.includes('remote')", self.ui_js)
        for role in ('admin', 'operator'):
            self.assertIn('remote', ROLE_CATEGORIES[role])
        self.assertNotIn('remote', ROLE_CATEGORIES['chat'])
        self.assertIn("$('accountSystem').hidden=!canRemote", self.ui_js)

    def test_low_frequency_settings_live_in_account_menu(self):
        # グローバルルール・GPU計測は低頻度の設定／診断のため
        # サイドバー常時表示ではなくアカウント・設定内に置く。
        account_at = self.html.index('id="accountArea"')
        for button_id in ('rules', 'gpuInfo', 'accountSettings',
                          'accountUsers', 'login', 'accountLogout'):
            self.assertGreater(self.html.index(f'id="{button_id}"'), account_at,
                               button_id)

    def test_frequent_and_context_buttons_stay(self):
        # 高頻度・文脈依存のボタンは常時表示／画面内文脈表示のまま。
        account_at = self.html.index('id="accountArea"')
        for button_id in ('addProject', 'editProject', 'deleteProject',
                          'new', 'importChat', 'devJobs', 'chatSearch'):
            self.assertLess(self.html.index(f'id="{button_id}"'), account_at,
                            button_id)
        for button_id in ('toggle', 'mode', 'effort', 'editChat',
                          'exportChat', 'links', 'summary', 'ide', 'files',
                          'older', 'newer', 'latest',
                          'attach', 'stop', 'send'):
            self.assertIn(f'id="{button_id}"', self.html, button_id)

    def test_back_navigation_from_sub_screens(self):
        # 入口を寄せても、遷移先からチャットへ戻る導線は維持する。
        self.assertIn('← チャット', read('dev.html'))
        remote = read('remote.html')
        self.assertIn('← Local AI Studio', remote)
        self.assertIn('← 概要へ戻る', remote)

    def test_modal_submit_label_matches_action(self):
        # 保存でない画面に「保存」と出さない: GPU計測は送信ボタン非表示、
        # ログインは「ログイン」、資料選択は「選択を反映」。
        handlers = read('index-handlers.js')
        self.assertIn('submitHidden:true', handlers)
        self.assertIn("submitLabel:'選択を反映'", handlers)
        self.assertIn("submitLabel:'ログイン'", self.ui_js)
        self.assertIn('modalSubmitLabel', self.ui_js)


if __name__ == '__main__':
    unittest.main()
