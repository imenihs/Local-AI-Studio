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

    def test_current_version_is_0_21_0(self):
        self.assertEqual(APP_VERSION, "0.22.0")

    def test_version_is_recorded_in_changelog(self):
        root = Path(__file__).resolve().parents[1]
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## " + APP_VERSION, changelog)


if __name__ == "__main__":
    unittest.main()
