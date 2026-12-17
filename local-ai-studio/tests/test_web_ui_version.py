"""Web UIのバージョン表示と接続確認(check関数)の回帰テスト。"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class WebUiVersionTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        # 画面の JS は index.html から static/index-*.js へ分離済み
        self.js = "".join(
            (ROOT / "static" / name).read_text(encoding="utf-8")
            for name in ("index-core.js", "index-history.js", "index-run.js",
                         "index-ui.js", "index-render.js",
                         "index-handlers.js"))
        # /api/status は分割先の studio/chats_api.py にある
        self.app = (ROOT / "studio" / "chats_api.py").read_text(encoding="utf-8")

    def test_version_not_hardcoded(self):
        # バージョンのハードコード表示がないこと
        self.assertNotRegex(self.html, r"Local AI Studio <small>v[0-9]")
        self.assertIn('id="appVersion"', self.html)

    def test_check_function_not_commented_out(self):
        # check関数が // コメントの行末に飲み込まれていないこと
        for line in self.js.splitlines():
            if "async function check()" in line:
                self.assertNotIn("//", line.split("async function check()")[0].replace("https://", ""))
                break
        else:
            self.fail("check関数が見つからない")

    def test_dev_version_not_hardcoded(self):
        # 開発管理画面 (dev.html) もハードコードせず health の version を表示すること
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        self.assertNotRegex(dev, r"Local AI Studio <small>v[0-9]")
        self.assertIn('id="appVersion"', dev)
        self.assertIn("text('appVersion','v'+h.version)", dev)

    def test_no_hardcoded_version_in_static(self):
        # static 配下にバージョン文字列のハードコードが残っていないこと
        for path in (ROOT / "static").iterdir():
            if path.suffix in (".html", ".js", ".css"):
                self.assertNotRegex(
                    path.read_text(encoding="utf-8", errors="ignore"),
                    r"\bv[0-9]+\.[0-9]+\.[0-9]+\b", str(path))

    def test_remote_settings_link_gated_by_role(self):
        # /remote への入口はアカウントメニューの「システム設定（他PC設定）」
        # 1つだけ（旧サイドバー「他PC設定」は重複のため削除。分類は
        # docs/UI_LAYOUT.md）。初期状態で非表示で、admin/operator の
        # ユーザーログイン時のみ表示されること（URL直接入力を強いない）。
        self.assertNotIn('remoteSettings', self.html)
        self.assertIn(
            '<button id="accountSystem" type="button" hidden>'
            'システム設定（他PC設定）</button>', self.html)
        self.assertIn("api('/api/auth/me')", self.js)
        self.assertIn("me.kind==='user'||me.kind==='gateway_user'", self.js)
        self.assertIn("me.role==='admin'||me.role==='operator'", self.js)
        self.assertIn("$('accountSystem').hidden=!canRemote", self.js)
        self.assertIn("$('accountSystem').onclick=()=>{if(busy||uploading||$('accountSystem').disabled)return;location.href=appPath('/remote')}",
                      self.js)
        self.assertEqual(self.js.count("appPath('/remote')"), 1)

    def test_remote_wizard_flow_and_edit(self):
        # /remote は方式ごとの手順（登録→有効化→接続確認）で進められ、
        # 登録済み設定を編集でき、エラー時に次の一手が出ること。
        html = (ROOT / "static" / "remote.html").read_text(encoding="utf-8")
        js = (ROOT / "static" / "remote.js").read_text(encoding="utf-8")
        settings = (ROOT / "static" / "remote-settings.js").read_text(
            encoding="utf-8")
        for step in ("ssh-1", "ssh-2", "ssh-3", "agent-1", "agent-2",
                     "agent-3", "gh-1", "gh-2", "gh-3"):
            self.assertIn(f'data-step="{step}"', html)
        self.assertIn('id="ssh-probe"', html)
        self.assertIn('id="agent-probe"', html)
        self.assertIn('id="dirty-banner"', html)
        # 編集入口: SSH/GitHub はフォームへ戻し、エージェントは名前変更API。
        self.assertIn("data-ssh-edit", settings)
        self.assertIn("data-gh-edit", settings)
        self.assertIn("/rename", settings)
        # エラー時の次アクション表示。
        self.assertIn("function nextAction", js)
        self.assertIn("次にやること", js)

    def test_cloud_confirm_and_attachment_errors_are_actionable(self):
        # cloud送信確認は添付ファイルも外部送信されることを明示し、
        # 添付の取得/送信失敗は生JSONではなく responseError の文言で出す。
        self.assertIn("attached.map(x=>x.name)", self.js)
        self.assertNotIn("throw Error(await r.text())", self.js)
        self.assertIn("throw await responseError(r)", self.js)

    def test_status_returns_version(self):
        # /api/status が APP_VERSION を返すこと (成功時・失敗時とも)
        self.assertEqual(self.app.count("'version':APP_VERSION"), 2)
        self.assertIn("$('appVersion').textContent='v'+s.version", self.js)


if __name__ == "__main__":
    unittest.main()
