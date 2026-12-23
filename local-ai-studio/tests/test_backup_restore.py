# -*- coding: utf-8 -*-
"""studio/backup.py の復旧が、異常な状態からでも正しく戻ることの検証（AA-01）。

書き込みの途中で落ちた DB、途中で失敗した復旧、動作中の Studio を扱う。
"""
import contextlib
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from studio import backup

# 閉じずに落ちるプロセス。DB の横に -wal か -journal が残る。
_CRASH = '''
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
if sys.argv[2] == "wal":
    c.execute("PRAGMA journal_mode=wal")
    c.execute("PRAGMA wal_autocheckpoint=0")
    c.execute("UPDATE t SET v='crash'||id||substr(v,1,700)")
else:
    c.execute("PRAGMA cache_size=5")
    c.execute("BEGIN IMMEDIATE")
    c.execute("UPDATE t SET v='crash'||id||substr(v,1,700)")
os._exit(0)
'''


class RestoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / "app"
        self.base.mkdir()
        self.db = self.base / "chats.sqlite3"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
            conn.executemany("INSERT INTO t(v) VALUES(?)",
                             [("old%d" % i + "x" * 900,) for i in range(400)])
            conn.commit()
        for name in ("config.json", "config.local.json"):
            (self.base / name).write_text('{"a": 1}', encoding="utf-8")
        self.dest = self.root / "backups"
        self.folder = Path(
            backup.create_backup(self.base, self.dest)["backup"])

    def _advance(self):
        """バックアップの後に、DB と設定が進んだ状態にする。"""
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("UPDATE t SET v='mid'||id||substr(v,1,800)")
            conn.commit()
        (self.base / "config.json").write_text('{"a": 2}', encoding="utf-8")

    def _crash(self, mode):
        subprocess.run([sys.executable, "-c", _CRASH, str(self.db), mode],
                       check=True)

    def _count(self, prefix, path=None):
        with closing(sqlite3.connect(path or self.db)) as conn:
            return conn.execute("SELECT count(*) FROM t WHERE v LIKE ?",
                                (prefix + "%",)).fetchone()[0]

    def test_leftover_journal_does_not_mix_into_restored_db(self):
        self._advance()
        self._crash("journal")
        self.assertTrue((self.base / "chats.sqlite3-journal").exists())
        plan = backup.restore_backup(self.folder, self.base)
        self.assertEqual(plan["set_aside"], ["chats.sqlite3-journal"])
        done = backup.restore_backup(self.folder, self.base, confirm=True)
        self.assertEqual(self._count("old"), 400)
        # 退避は組のまま残り、落ちる直前の確定済みの内容を読み戻せる。
        self.assertEqual(self._count(
            "mid", Path(done["safety_copy"]) / "chats.sqlite3"), 400)

    def test_leftover_wal_does_not_undo_the_restore(self):
        self._advance()
        self._crash("wal")
        self.assertTrue((self.base / "chats.sqlite3-wal").exists())
        done = backup.restore_backup(self.folder, self.base, confirm=True)
        self.assertEqual(self._count("old"), 400)
        self.assertEqual(self._count(
            "crash", Path(done["safety_copy"]) / "chats.sqlite3"), 400)

    def _add_candidate(self):
        """復旧で増える候補を、検証に通る形でバックアップへ足す。"""
        rel = "candidates/job-x/candidate/x.py"
        path = self.folder / rel
        path.parent.mkdir(parents=True)
        path.write_text("# x\n", encoding="utf-8")
        manifest_path = self.folder / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"].append({"path": rel, "size": path.stat().st_size,
                                  "sha256": backup._sha256(path)})
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_failure_midway_returns_everything(self):
        self._add_candidate()
        self._advance()
        self._crash("journal")
        before = {p.name: p.read_bytes() for p in self.base.iterdir()
                  if p.is_file()}
        real = backup.os.replace

        def fail_on_config(src, dst):
            # DB を置き換えた後、設定の置き換えだけが失敗する。
            if Path(dst).name == "config.json" and not fail_on_config.done:
                fail_on_config.done = True
                raise PermissionError("in use")
            return real(src, dst)
        fail_on_config.done = False
        with patch.object(backup.os, "replace", fail_on_config):
            with self.assertRaisesRegex(ValueError, "復旧前の状態に戻しました"):
                backup.restore_backup(self.folder, self.base, confirm=True)
        self.assertTrue(fail_on_config.done)
        # 作りかけを、秘密の除外が効かない名前で残さない。
        self.assertEqual([p for p in self.base.rglob("*")
                          if "work" in p.relative_to(self.base).parts], [])
        after = {p.name: p.read_bytes() for p in self.base.iterdir()
                 if p.is_file()}
        self.assertEqual(after, before)
        self.assertFalse((self.base / ".localai-work" / "job-x").exists())
        self.assertEqual(self._count("mid"), 400)

    def test_failed_undo_is_named_not_hidden(self):
        self._advance()

        def always_fail(src, dst):
            raise PermissionError("in use")
        with patch.object(backup.os, "replace", always_fail):
            with self.assertRaisesRegex(ValueError, "元に戻せなかったもの.*退避先"):
                backup.restore_backup(self.folder, self.base, confirm=True)
        safety = next(self.base.glob(".pre-restore-*"))
        self.assertEqual(self._count("mid", safety / "chats.sqlite3"), 400)

    def _cli(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = backup.main(["--base", str(self.base), "--dest",
                                str(self.dest), "restore", str(self.folder),
                                *extra])
        return code, out.getvalue() + err.getvalue()

    def test_running_studio_blocks_only_the_real_restore(self):
        self._advance()
        with patch.object(backup, "running_processes",
                          return_value=[{"pid": 12, "name": "Studio"}]) as seen:
            code, text = self._cli("--confirm")
            self.assertEqual(code, 1)
            self.assertIn("動作中のため復旧しません", text)
            self.assertIn("PID 12", text)
            self.assertEqual(self._count("mid"), 400)
            seen.reset_mock()
            self.assertEqual(self._cli()[0], 0)
            seen.assert_not_called()

    def test_unknown_state_blocks_until_told_it_is_stopped(self):
        self._advance()
        with patch.object(backup.subprocess, "run",
                          side_effect=FileNotFoundError("powershell")):
            code, text = self._cli("--confirm")
            self.assertEqual(code, 1)
            self.assertIn("--assume-stopped", text)
            self.assertEqual(self._count("mid"), 400)
            code, text = self._cli("--confirm", "--assume-stopped")
        self.assertEqual(code, 0, text)
        self.assertEqual(self._count("old"), 400)

    def test_process_match_is_limited_to_this_folder(self):
        python = str(self.base / ".venv" / "Scripts" / "python.exe")
        other = str(self.root / "app2" / ".venv" / "Scripts" / "python.exe")
        rows = [
            {"ProcessId": 1, "ExecutablePath": python,
             "CommandLine": "python -m uvicorn app:app --port 8765"},
            {"ProcessId": 2, "ExecutablePath": python,
             "CommandLine": "python mcp_gateway.py --studio-key-file k.txt"},
            {"ProcessId": 3, "ExecutablePath": python,
             "CommandLine": "python -m studio.backup restore"},
            {"ProcessId": 4, "ExecutablePath": other,
             "CommandLine": "python -m uvicorn app:app"},
            {"ProcessId": 5, "ExecutablePath": None, "CommandLine": None},
        ]
        found = backup._match_processes(rows, self.base)
        self.assertEqual(found, [{"pid": 1, "name": "Studio"},
                                 {"pid": 2, "name": "中継"}])

    @unittest.skipUnless(shutil.which("powershell"), "PowerShell がない")
    def test_real_process_list_can_be_read(self):
        # この一時フォルダで動いている Studio は無いので、空で返る。
        self.assertEqual(backup.running_processes(self.base), [])


if __name__ == "__main__":
    unittest.main()
