# -*- coding: utf-8 -*-
"""studio/backup.py の回帰テスト（担当V）。

DB online backup・候補保全・鍵除外・検証・保持期限・復旧
（dry-run／退避／既存候補非上書き）を一時ディレクトリで確認する。
"""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from studio import backup


def _make_base(root):
    base = root / "app"
    base.mkdir()
    with closing(sqlite3.connect(base / "chats.sqlite3")) as conn:
        conn.execute("CREATE TABLE chats(id TEXT PRIMARY KEY, title TEXT)")
        conn.execute("INSERT INTO chats VALUES('c1','hello')")
        conn.execute("CREATE TABLE dev_jobs(id TEXT PRIMARY KEY, status TEXT)")
        conn.executemany("INSERT INTO dev_jobs VALUES(?,?)",
                         [("job-review", "needs_review"),
                          ("job-done", "failed")])
        conn.commit()
    (base / "config.json").write_text('{"a": 1}', encoding="utf-8")
    (base / "config.local.json").write_text('{"b": 2}', encoding="utf-8")
    (base / "api-key.txt").write_text("SECRET", encoding="utf-8")
    for job in ("job-review", "job-done"):
        folder = base / ".localai-work" / job
        (folder / "candidate").mkdir(parents=True)
        (folder / "manifest.json").write_text('{"files": {}}', encoding="utf-8")
        (folder / "candidate" / "x.py").write_text(f"# {job}\n", encoding="utf-8")
    return base


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base = _make_base(self.root)
        self.dest = self.root / "backups"

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_verify_and_secrets_excluded(self):
        result = backup.create_backup(self.base, self.dest)
        folder = Path(result["backup"])
        manifest = backup.verify_backup(folder)
        paths = [e["path"] for e in manifest["files"]]
        self.assertIn("chats.sqlite3", paths)
        self.assertIn("config.local.json", paths)
        self.assertIn("candidates/job-review/candidate/x.py", paths)
        # 統合済み・失敗候補と秘密鍵は含めない。
        self.assertFalse(any("job-done" in p for p in paths))
        self.assertFalse(any("api-key" in p for p in paths))
        self.assertFalse(manifest["secrets_included"])
        self.assertTrue(manifest["contains_local_config"])

    def test_verify_detects_tampering(self):
        folder = Path(backup.create_backup(self.base, self.dest)["backup"])
        (folder / "config.json").write_text('{"a": 999}', encoding="utf-8")
        with self.assertRaises(ValueError):
            backup.verify_backup(folder)

    def test_dest_inside_app_rejected(self):
        with self.assertRaises(ValueError):
            backup.create_backup(self.base, self.base / "backups")

    def test_prune_keeps_newest_and_foreign_dirs(self):
        now = datetime(2026, 12, 16, 12, 0, 0)
        for days_ago in (40, 30, 20, 1):
            stamp = now - timedelta(days=days_ago)
            folder = self.dest / ("localai-backup-" +
                                  stamp.strftime("%Y%m%d-%H%M%S"))
            folder.mkdir(parents=True)
        foreign = self.dest / "keep-me"
        foreign.mkdir()
        removed = backup.prune_backups(self.dest, retention_days=14,
                                       keep_min=2, now=now)
        # 最新2件（1日前・20日前）は期限切れでも残り、古い2件だけ消える。
        self.assertEqual(len(removed), 2)
        self.assertTrue(foreign.is_dir())
        self.assertEqual(len(backup.list_backups(self.dest)), 2)

    def test_restore_dry_run_then_execute_with_safety_copy(self):
        folder = Path(backup.create_backup(self.base, self.dest)["backup"])
        # 現行を壊してから復旧する。
        (self.base / "config.json").write_text('{"a": 42}', encoding="utf-8")
        plan = backup.restore_backup(folder, self.base)
        self.assertFalse(plan["executed"])
        self.assertEqual(json.loads((self.base / "config.json")
                                    .read_text(encoding="utf-8")), {"a": 42})
        # 既存候補は上書き対象から外れる。
        self.assertTrue(any(s["candidate"] == "job-review"
                            for s in plan["skipped"]))
        done = backup.restore_backup(folder, self.base, confirm=True)
        self.assertTrue(done["executed"])
        self.assertEqual(json.loads((self.base / "config.json")
                                    .read_text(encoding="utf-8")), {"a": 1})
        safety = Path(done["safety_copy"]) / "config.json"
        self.assertEqual(json.loads(safety.read_text(encoding="utf-8")),
                         {"a": 42})
        with closing(sqlite3.connect(self.base / "chats.sqlite3")) as conn:
            self.assertEqual(conn.execute(
                "SELECT title FROM chats WHERE id='c1'").fetchone()[0],
                "hello")

    def test_restore_missing_candidate_dir(self):
        folder = Path(backup.create_backup(self.base, self.dest)["backup"])
        import shutil
        shutil.rmtree(self.base / ".localai-work" / "job-review")
        backup.restore_backup(folder, self.base, confirm=True)
        restored = (self.base / ".localai-work" / "job-review"
                    / "candidate" / "x.py")
        self.assertEqual(restored.read_text(encoding="utf-8"),
                         "# job-review\n")

    def test_broken_config_aborts_without_leaving_backup(self):
        (self.base / "config.local.json").write_text("{broken",
                                                    encoding="utf-8")
        with self.assertRaises(ValueError):
            backup.create_backup(self.base, self.dest)
        self.assertEqual(backup.list_backups(self.dest), [])


if __name__ == "__main__":
    unittest.main()
