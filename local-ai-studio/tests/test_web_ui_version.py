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

    def test_status_returns_version(self):
        # /api/status が APP_VERSION を返すこと (成功時・失敗時とも)
        self.assertEqual(self.app.count("'version':APP_VERSION"), 2)
        self.assertIn("$('appVersion').textContent='v'+s.version", self.js)


if __name__ == "__main__":
    unittest.main()
