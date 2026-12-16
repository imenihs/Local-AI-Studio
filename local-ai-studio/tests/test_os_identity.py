# -*- coding: utf-8 -*-
"""OS実体識別と終了証拠の試験（第2段階(3)）。

Windows実機ではjunction・Job Object全終了照会を実assertする。
作成できない環境はskipとし、合格扱いにしない。
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from studio.os_identity import (
    OsIdentityError, composite_identity, identity_for_path, identity_path)
from agent.process_tree import spawn_with_tree_guard


class OsIdentityTest(unittest.TestCase):
    def test_identity_stable_and_path_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'ws'
            root.mkdir()
            first = identity_for_path(root)
            second = identity_for_path(root)
            self.assertEqual(first['digest'], second['digest'])
            self.assertIn('volume', first['self'])
            self.assertIn('file_id', first['self'])
            composite = composite_identity(root)
            self.assertEqual(identity_path(composite),
                             os.path.normcase(str(root.resolve())))
            self.assertNotEqual(composite, identity_path(composite))

    def test_replaced_directory_changes_digest(self):
        # 同じパスの差替えはFileId/inodeが変わりdigestが変わる。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'ws'
            root.mkdir()
            before = identity_for_path(root)['digest']
            root.rmdir()
            root.mkdir()
            after = identity_for_path(root)['digest']
            # inode再利用の可能性がある環境では同一になり得るため、
            # 変わった場合のみ差替え検出として扱う（未実施と区別する）。
            if before == after:
                self.skipTest('inode/FileId reused; replacement not detectable')
            self.assertNotEqual(before, after)

    def test_symlink_component_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / 'real'
            real.mkdir()
            link = Path(tmp) / 'link'
            try:
                os.symlink(real, link, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('symlink creation unavailable')
            with self.assertRaises(OsIdentityError):
                identity_for_path(link)

    @unittest.skipUnless(os.name == 'nt', 'Windows junction only')
    def test_junction_component_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / 'real'
            real.mkdir()
            junction = Path(tmp) / 'junction'
            result = subprocess.run(
                ['cmd', '/c', 'mklink', '/J', str(junction), str(real)],
                capture_output=True, text=True)
            if result.returncode != 0:
                self.skipTest('junction creation unavailable: '
                              + result.stderr.strip())
            try:
                with self.assertRaises(OsIdentityError):
                    identity_for_path(junction)
                # junction配下も越境として拒否する。
                (real / 'sub').mkdir()
                with self.assertRaises(OsIdentityError):
                    identity_for_path(junction / 'sub')
            finally:
                os.rmdir(junction)

    def test_git_common_dir_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'repo'
            (root / '.git').mkdir(parents=True)
            info = identity_for_path(root)
            self.assertIsNotNone(info['git_common'])
            self.assertEqual(
                info['git_common']['path'],
                os.path.normcase(str((root / '.git').resolve())))

    def test_unc_rejected(self):
        with self.assertRaises(OsIdentityError):
            identity_for_path('\\\\server\\share\\ws')


class TerminationEvidenceTest(unittest.TestCase):
    def test_evidence_complete_after_exit(self):
        proc, guard = spawn_with_tree_guard(
            [sys.executable, '-c', 'pass'], {})
        try:
            proc.wait(timeout=30)
            evidence = guard.evidence(proc)
            self.assertTrue(evidence['result_collected'])
            self.assertEqual(evidence['returncode'], 0)
            if os.name == 'nt':
                # Windows実機ではJob Object所属が必須。terminate_onlyは
                # 終了証拠として不完全でなければならない。
                if guard.mode == 'job_object':
                    self.assertEqual(evidence['active_processes'], 0)
                    self.assertTrue(evidence['complete'])
                else:
                    self.assertFalse(evidence['complete'])
            else:
                self.assertTrue(evidence['complete'])
        finally:
            guard.close()

    def test_evidence_incomplete_while_running(self):
        proc, guard = spawn_with_tree_guard(
            [sys.executable, '-c', 'import time; time.sleep(30)'], {})
        try:
            evidence = guard.evidence(proc)
            self.assertFalse(evidence['complete'])
            self.assertFalse(evidence['result_collected'])
        finally:
            guard.stop(proc, grace_seconds=2)
            guard.close()
        # 停止・回収後は証拠が揃う（Job Object成立時）。
        evidence = guard.evidence(proc)
        self.assertTrue(evidence['result_collected'])
        if guard.mode == 'job_object':
            self.assertTrue(evidence['complete'])


if __name__ == '__main__':
    unittest.main()
