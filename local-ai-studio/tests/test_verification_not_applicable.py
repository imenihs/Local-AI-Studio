# -*- coding: utf-8 -*-
"""構文チェック不要な文書系拡張子の扱い (not_applicable) の回帰テスト。"""
import tempfile
import unittest
from pathlib import Path

from studio.verification import verify_candidate, verify_text


class NotApplicableTest(unittest.TestCase):
    def test_document_extensions_are_not_applicable(self):
        # 文書・プレーンテキストは構文チェック不要。合格 (pass) とは区別する
        for name in ("CLAUDE.md", "docs/x.rst", "notes.txt", "data.csv"):
            result = verify_text(name, "# 見出し\n本文")
            self.assertEqual(result["status"], "not_applicable", name)
            self.assertNotEqual(result["status"], "pass", name)

    def test_script_extensions_stay_unavailable(self):
        # スクリプトは実行可能コード。パーサが無い間は未検証 (unavailable) のまま
        for name in ("start.bat", "tools/x.ps1", "run.sh", "x.php", "Makefile"):
            self.assertEqual(verify_text(name, "echo hi")["status"],
                             "unavailable", name)

    def test_markdown_only_candidate_is_not_fail(self):
        # Markdown だけの候補は検証失敗にならない (partial = 機能テスト未実施)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CLAUDE.md").write_text("# ルール\n", encoding="utf-8")
            result = verify_candidate(root, ["CLAUDE.md"])
            self.assertNotEqual(result["status"], "fail")
            self.assertEqual(result["checks"][0]["status"], "not_applicable")

    def test_syntax_error_still_fails_mixed_with_markdown(self):
        # 文書が混ざっても、コードの構文エラーは従来どおり fail
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CLAUDE.md").write_text("# ルール\n", encoding="utf-8")
            (root / "x.py").write_text("return (\n", encoding="utf-8")
            result = verify_candidate(root, ["CLAUDE.md", "x.py"])
            self.assertEqual(result["status"], "fail")


if __name__ == "__main__":
    unittest.main()
