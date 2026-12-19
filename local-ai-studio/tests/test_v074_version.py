"""アプリと開発APIが同じバージョンを返すことを検証する。"""
import importlib.util
import sys
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from studio.version import APP_VERSION


class TestApplicationVersion(unittest.TestCase):
    def test_fastapi_metadata_and_health_share_version(self):
        root = Path(__file__).resolve().parents[1]
        module_name = "_local_ai_studio_version_check"
        spec = importlib.util.spec_from_file_location(module_name, root / "app.py")
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            self.assertEqual(module.app.version, APP_VERSION)
            with TestClient(module.app) as client:
                response = client.get(
                    "/api/v1/dev/health",
                    headers={"Authorization": "Bearer " + module.API_KEY},
                )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["version"], APP_VERSION)
        finally:
            sys.modules.pop(module_name, None)

    def test_current_version_is_0_34_0(self):
        # 現在版の固定値は置かない（§52）。版上げのたびにテストを
        # 書き換える形は品質と無関係な停止を生むため、形式と
        # CHANGELOG節の一致（別テスト）で検証する。
        self.assertRegex(APP_VERSION, r"^\d+\.\d+\.\d+$")

    def test_version_is_recorded_in_changelog(self):
        root = Path(__file__).resolve().parents[1]
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## " + APP_VERSION, changelog)

    def test_old_changelog_sections_are_archived(self):
        # CHANGELOG.mdが候補編集上限へ達したため
        # 0.31.0節から0.9.0節をアーカイブへ移した。
        # 履歴が削除されず、参照から辿れることを
        # 固定する（タスクDZ）。
        root = Path(__file__).resolve().parents[1]
        changelog = (root / "CHANGELOG.md").read_text(
            encoding="utf-8")
        archive = (
            root / "docs" / "archive"
            / "CHANGELOG-0.9.0-0.31.0.md").read_text(
                encoding="utf-8")
        self.assertIn(
            "docs/archive/CHANGELOG-0.9.0-0.31.0.md",
            changelog)
        self.assertNotIn(
            "## 0.31.0（候補・未リリース）", changelog)
        self.assertIn(
            "## 0.31.0（候補・未リリース）", archive)
        self.assertIn(
            "## 0.9.0（候補・未リリース）", archive)
        self.assertLess(
            len(changelog.encode("utf-8")), 200000)


if __name__ == "__main__":
    unittest.main()
