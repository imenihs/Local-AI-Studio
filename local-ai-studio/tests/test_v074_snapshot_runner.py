"""スナップショット生成時のローカル依存と設定分離を検証する。"""
import json
import tempfile
import unittest
from pathlib import Path

from studio.test_runner import snapshot_self


class TestSnapshotSelf(unittest.TestCase):
    def test_copies_local_module_and_only_shipped_server_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            candidate = Path(temporary) / "candidate"
            root.mkdir()
            candidate.mkdir()

            local_module = 'def load(base):\n    return {"models": {}}\n'
            (root / "local_config.py").write_text(local_module, encoding="utf-8")
            (root / "config.local.json").write_text(
                '{"private_marker": "must-not-be-copied"}', encoding="utf-8"
            )
            servers = [
                {"name": "qwen", "url": "http://127.0.0.1:11434"},
                {"name": "mellum", "url": "http://127.0.0.1:11435"},
            ]
            (root / "config.json").write_text(
                json.dumps({"ollama_servers": servers}, ensure_ascii=False),
                encoding="utf-8-sig",
            )
            models = {"qwen": "qwen:latest", "mellum": "mellum:latest"}

            snapshot_self(root, candidate, {"models": models})

            self.assertEqual(
                (candidate / "local_config.py").read_text(encoding="utf-8"),
                local_module,
            )
            safe = json.loads((candidate / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(safe["ollama_servers"], servers)
            self.assertEqual(safe["models"], models)
            self.assertFalse((candidate / "config.local.json").exists())
            self.assertFalse(safe["development"]["allow_host_test_execution"])
            self.assertFalse(safe["development"]["allow_source_read"])

    def test_copies_studio_subpackage_files(self):
        # studio 配下のサブパッケージ (jobs/ 等) も候補へ写ること。
        # 写し漏らすと候補内テストが import 失敗で全滅する。
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            candidate = Path(temporary) / "candidate"
            (root / "studio" / "jobs").mkdir(parents=True)
            candidate.mkdir()
            (root / "studio" / "__init__.py").write_text("", encoding="utf-8")
            (root / "studio" / "jobs" / "__init__.py").write_text(
                "VALUE = 1\n", encoding="utf-8")
            (root / "config.json").write_text(
                json.dumps({"ollama_servers": []}), encoding="utf-8")
            snapshot_self(root, candidate, {"models": {}})
            self.assertTrue((candidate / "studio" / "jobs" / "__init__.py").is_file())

    def test_rejects_invalid_shipped_server_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            candidate = Path(temporary) / "candidate"
            root.mkdir()
            candidate.mkdir()
            (root / "config.json").write_text(
                json.dumps({"ollama_servers": "invalid"}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                snapshot_self(root, candidate, {"models": {"qwen": "qwen:latest"}})

    def test_candidate_git_checkpoint_messages_are_japanese(self):
        # 候補Gitチェックポイントの文言は jobs パッケージの runner.py にある
        source_file = (Path(__file__).resolve().parents[1] / "studio"
                       / "jobs" / "runner.py")
        source = source_file.read_text(encoding="utf-8")
        expected = (
            "'基準ソース'",
            "'レビュー済み候補を継承 '+req['parent_job_id'][:8]",
            "'監督パッチ: '+name",
            "'実装: '+name",
            "'回帰試験の修復: '+name",
        )
        for message in expected:
            with self.subTest(message=message):
                self.assertIn(message, source)
        old_messages = (
            "'Baseline source'",
            "'Inherit reviewed candidate '",
            "'Supervisor patch: '",
            "'Implement: '",
            "'Repair regression: '",
        )
        for message in old_messages:
            with self.subTest(message=message):
                self.assertNotIn(message, source)


if __name__ == "__main__":
    unittest.main()
