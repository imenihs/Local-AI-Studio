# -*- coding: utf-8 -*-
"""ファイル上限エラーの切り分け（存在しない／上限超過）の回帰テスト。

2026-12-17タスクJ: workspace=selfの存在しないdocs/VERIFICATION.mdを
読んだ際、存在しない場合と上限超過で同一文言だったため「MAX_FILE超過で
編集不可」と誤認し、代替文書が作られた。再発防止として文言分離を固定する。
"""
import tempfile
import unittest
from pathlib import Path

from studio.jobs.paths import MAX_FILE, require_editable_file


class TestRequireEditableFile(unittest.TestCase):
    def test_missing_file_says_not_found_and_hints_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                require_editable_file(Path(tmp) / "docs" / "VERIFICATION.md",
                                      "docs/VERIFICATION.md")
        message = str(ctx.exception)
        self.assertIn("not found", message)
        self.assertIn("workspace", message)
        self.assertNotIn("too large", message)

    def test_oversized_file_reports_size_and_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "big.md"
            target.write_bytes(b"x" * (MAX_FILE + 1))
            with self.assertRaises(ValueError) as ctx:
                require_editable_file(target, "big.md")
        message = str(ctx.exception)
        self.assertIn("too large", message)
        self.assertIn(str(MAX_FILE + 1), message)
        self.assertIn(str(MAX_FILE), message)

    def test_oversized_file_is_accepted_only_when_shrinking(self):
        # 上限超過ファイルのアーカイブ移動（上限以下への
        # 縮小編集）は、現行サイズで拒否されると実行
        # できないため、明示許可がある場合だけ受け付ける
        # （タスクDZ）。際限なく大きなファイルは許可が
        # あっても拒否する。
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "big.md"
            target.write_bytes(b"x" * (MAX_FILE + 1))
            self.assertEqual(
                require_editable_file(
                    target, "big.md", allow_oversized=True),
                MAX_FILE + 1)
            target.write_bytes(b"x" * (MAX_FILE * 5 + 1))
            with self.assertRaises(ValueError) as ctx:
                require_editable_file(
                    target, "big.md", allow_oversized=True)
            self.assertIn("too large", str(ctx.exception))

    def test_file_at_limit_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ok.md"
            target.write_bytes(b"x" * MAX_FILE)
            self.assertEqual(require_editable_file(target, "ok.md"), MAX_FILE)


if __name__ == "__main__":
    unittest.main()
