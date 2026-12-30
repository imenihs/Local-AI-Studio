# -*- coding: utf-8 -*-
"""一時フォルダの消し直し。"""
import os
import threading
import unittest
from pathlib import Path

from tests.temp_dir import TempDir


@unittest.skipUnless(os.name == 'nt', '開いているファイルを消せないのは Windows だけ')
class TempDirTest(unittest.TestCase):
    def test_a_file_held_for_a_moment_is_deleted(self):
        tmp = TempDir()
        held = open(Path(tmp.name) / 'config.json', 'w', encoding='utf-8')
        timer = threading.Timer(0.3, held.close)
        timer.start()
        tmp.cleanup()
        timer.join()
        self.assertFalse(Path(tmp.name).exists())

    def test_a_file_left_open_still_fails(self):
        tmp = TempDir()
        with open(Path(tmp.name) / 'config.json', 'w', encoding='utf-8'):
            with self.assertRaises(PermissionError):
                tmp.cleanup(wait_seconds=0.2)
        tmp.cleanup()
        self.assertFalse(Path(tmp.name).exists())


if __name__ == '__main__':
    unittest.main()
