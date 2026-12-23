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
from types import SimpleNamespace
from unittest.mock import patch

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

    def _add_jobs(self):
        """反映済み（記録あり・段階だけ）・却下済み・古い候補を足す。"""
        rows = [("done-file", "awaiting local review"),
                ("done-stage", "auto-promoted"),
                ("denied", "awaiting local review"),
                ("waiting", "awaiting local review")]
        with closing(sqlite3.connect(self.base / "chats.sqlite3")) as conn:
            conn.execute("ALTER TABLE dev_jobs ADD COLUMN stage TEXT")
            conn.execute("CREATE TABLE dev_job_rejections(job_id TEXT)")
            conn.execute("INSERT INTO dev_job_rejections VALUES('denied')")
            conn.executemany(
                "INSERT INTO dev_jobs(id,stage,status) "
                "VALUES(?,?,'needs_review')", rows)
            conn.commit()
        for job, _ in rows:
            folder = self.base / ".localai-work" / job / "candidate"
            folder.mkdir(parents=True)
            (folder / "x.py").write_text("x", encoding="utf-8")
        (self.base / ".localai-work/done-file/promotion.json").write_text(
            '{"status": "promoted"}', encoding="utf-8")

    def test_only_undecided_candidates_are_copied(self):
        # 反映・却下の後も DB の status は needs_review のまま残る。
        self._add_jobs()
        folder = Path(backup.create_backup(self.base, self.dest)["backup"])
        manifest = backup.verify_backup(folder)
        self.assertEqual(manifest["needs_review_candidates"],
                         ["job-review", "waiting"])
        copied = [e["path"] for e in manifest["files"]
                  if e["path"].startswith("candidates/")
                  and "job-review" not in e["path"]]
        # 反映の記録だけは写す。無いと復旧後に承認待ちへ戻って見える。
        self.assertEqual(copied, ["candidates/done-file/promotion.json",
                                  "candidates/waiting/candidate/x.py"])

    def _fake(self, name, size=0):
        folder = self.dest / name
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps(
            {"files": [{"path": "x", "size": size}]}), encoding="utf-8")
        return folder

    def test_quota_removes_oldest_first_and_keeps_the_newest(self):
        for day in range(1, 5):
            self._fake(f"localai-backup-2026120{day}-000000",
                       400_000_000)
        self.assertEqual(backup.prune_to_quota(self.dest, 1), [
            "localai-backup-20261202-000000",
            "localai-backup-20261201-000000"])
        # 1件だけで上限を超えていても、最後の1件は消さない。
        self._fake("localai-backup-20261205-000000", 9_000_000_000)
        backup.prune_to_quota(self.dest, 1)
        self.assertEqual([p.name for p in backup.list_backups(self.dest)],
                         ["localai-backup-20261205-000000"])
        for value in (0, -1, True, 1.5, None):
            with self.assertRaises(ValueError):
                backup.prune_to_quota(self.dest, value)

    def test_quota_applies_when_a_backup_is_created(self):
        now = datetime(2026, 12, 10)
        self._fake("localai-backup-20261209-000000", 2_000_000_000)
        result = backup.create_backup(self.base, self.dest, now=now,
                                      max_total_gb=1)
        self.assertEqual(result["pruned"], [])
        self.assertEqual(result["pruned_by_quota"],
                         ["localai-backup-20261209-000000"])
        self.assertTrue(Path(result["backup"]).is_dir())

    def test_interrupted_leftovers_are_removed_but_not_a_running_one(self):
        now = datetime(2026, 12, 10, 12)
        old = self._fake("localai-backup-20261210-050000.tmp")
        running = self._fake("localai-backup-20261210-110000.tmp")
        other = self._fake("something.tmp")
        result = backup.create_backup(self.base, self.dest, now=now)
        self.assertEqual(result["removed_incomplete"], [old.name])
        self.assertFalse(old.exists())
        self.assertTrue(running.exists() and other.exists())
        self.assertEqual([p.name for _, p in
                          backup.list_incomplete(self.dest)], [running.name])

    def test_full_disk_is_refused_before_writing(self):
        usage = SimpleNamespace(free=10)
        with patch.object(backup.shutil, "disk_usage", return_value=usage):
            with self.assertRaisesRegex(ValueError, "空き容量が足りません"):
                backup.create_backup(self.base, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])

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
