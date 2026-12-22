# -*- coding: utf-8 -*-
"""記録ファイルを他のプログラムが開いているときに、記録を失わないこと。"""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import record_store
from studio.delegation_session import SessionStore


class RecordStoreSharingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'sessions.json'
        self.store = SessionStore(self.path)
        self.first = self.store.create({'role': 'review'})['session_id']

    def test_unreadable_file_is_an_error_and_keeps_records(self):
        # 空と取り違えて保存すると、既存の記録が新しい1件で上書きされる。
        before = self.path.read_bytes()
        with patch.object(record_store, 'SHARING_WAIT_SECONDS', 0.02), \
                patch.object(Path, 'read_text',
                             side_effect=PermissionError(13, 'denied')):
            with self.assertRaises(PermissionError):
                self.store.create({'role': 'code'})
            with self.assertRaises(PermissionError):
                self.store.list()
        self.assertEqual(self.path.read_bytes(), before)
        self.store.create({'role': 'code'})
        self.assertEqual(self.store.list()['total'], 2)

    @unittest.skipUnless(os.name == 'nt', 'Windowsの共有違反だけに起きる')
    def test_save_waits_for_other_program_to_close_the_file(self):
        opened = threading.Event()

        def scanner():
            with open(self.path, 'rb'):
                opened.set()
                time.sleep(0.2)
        thread = threading.Thread(target=scanner)
        thread.start()
        opened.wait(5)
        self.store.update(self.first, status='complete')
        thread.join()
        self.assertEqual(self.store.get(self.first)['status'], 'complete')

    @unittest.skipUnless(os.name == 'nt', 'Windowsの共有違反だけに起きる')
    def test_save_gives_up_with_error_and_leaves_no_partial_file(self):
        with patch.object(record_store, 'SHARING_WAIT_SECONDS', 0.05), \
                open(self.path, 'rb'):
            with self.assertRaises(PermissionError):
                self.store.update(self.first, status='complete')
        self.assertNotEqual(self.store.get(self.first).get('status'),
                            'complete')
        self.assertEqual([p.name for p in self.path.parent.iterdir()],
                         ['sessions.json'])


if __name__ == '__main__':
    unittest.main()
