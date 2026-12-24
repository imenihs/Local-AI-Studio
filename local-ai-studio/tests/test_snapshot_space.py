# -*- coding: utf-8 -*-
"""対象プロジェクトの写しは、数ではなくディスクの空きで断る（自律作業設計 §5.1）。"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from studio import disk_space
from studio.job_work import job_work
from studio.test_runner import snapshot_workspace


class SnapshotSpaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'project'
        self.candidate = Path(tmp.name) / 'candidate'
        self.root.mkdir()
        self.candidate.mkdir()

    def test_many_files_are_copied(self):
        # 前の上限（5000ファイル）を超える数。
        for n in range(5050):
            folder = self.root / str(n // 500)
            folder.mkdir(exist_ok=True)
            (folder / ('%d.txt' % n)).write_bytes(b'x')
        stats = snapshot_workspace(self.root, self.candidate)
        self.assertEqual(stats['files'], 5050)
        self.assertTrue((self.candidate / '10/5049.txt').is_file())

    def test_full_disk_is_refused_before_writing(self):
        (self.root / 'a.txt').write_bytes(b'x' * 100)
        usage = SimpleNamespace(free=disk_space.FREE_MARGIN_BYTES + 99)
        with mock.patch.object(disk_space.shutil, 'disk_usage',
                               return_value=usage):
            with self.assertRaisesRegex(ValueError, '空き容量が足りません'):
                snapshot_workspace(self.root, self.candidate)
        self.assertEqual(list(self.candidate.iterdir()), [])

    def test_large_files_left_out_are_named(self):
        (self.root / 'a.txt').write_bytes(b'x')
        (self.root / 'big.bin').write_bytes(b'x' * 20)
        stats = snapshot_workspace(self.root, self.candidate,
                                   max_file_bytes=10)
        self.assertEqual((stats['too_large'], stats['too_large_count']),
                         (['big.bin'], 1))
        self.assertFalse((self.candidate / 'big.bin').exists())

    def test_copy_stops_when_the_job_has_ended(self):
        for n in range(3):
            (self.root / ('%d.txt' % n)).write_bytes(b'x')
        real, copied = disk_space.shutil.copy2, []
        with job_work('job', lambda *_: None, lambda *_: None) as work:
            def copy(src, dst):
                copied.append(src)
                work.close()
                return real(src, dst)
            with mock.patch('studio.test_runner.shutil.copy2', copy):
                with self.assertRaisesRegex(RuntimeError, '途中でやめました'):
                    snapshot_workspace(self.root, self.candidate)
        self.assertEqual(len(copied), 1)


if __name__ == '__main__':
    unittest.main()
