"""壊れた記録と、読めない記録ファイルの扱い（T-23、委任と調査の設計 §32）。"""
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import record_store
from studio.delegation_session import SessionStore
from studio.work_session import WorkSessionStore

BROKEN = '[{"session_id": "a", "answer": "大事な記録"'.encode('utf-8')


class RecordStoreRecoveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'sessions.json'
        # 待ち時間の上限だけを縮める。待ってからエラーにする動きは変えない。
        wait = patch.object(record_store, 'SHARING_WAIT_SECONDS', 0.02)
        wait.start()
        self.addCleanup(wait.stop)

    def open(self, data):
        self.path.write_bytes(data)
        return SessionStore(self.path)

    def busy(self, name, times=None):
        """名前に name を含むファイルへの置換を、times 回（省略時は常に）断る。"""
        real, left = os.replace, [times]

        def replace(source, target):
            if name in Path(target).name and left[0] != 0:
                if left[0] is not None:
                    left[0] -= 1
                raise PermissionError('in use')
            return real(source, target)
        return patch.object(record_store.os, 'replace', replace)

    def test_damaged_record_is_never_overwritten_when_it_cannot_be_moved(self):
        store = self.open(BROKEN)
        with self.busy('.corrupt-'):
            for action in (lambda: store.create({'status': 'running'}),
                           lambda: store.list(limit=5)):
                with self.assertRaisesRegex(OSError, '退避できません'):
                    action()
        self.assertEqual(self.path.read_bytes(), BROKEN)
        # 掴んでいたプログラムが放せば、退避して続けられる。
        store.create({'status': 'complete'})
        moved = store.record_health()['corrupt_quarantined']
        self.assertEqual([(self.path.parent / n).read_bytes() for n in moved],
                         [BROKEN])

    def test_short_sharing_conflict_is_waited_for(self):
        with patch.object(record_store, 'SHARING_WAIT_SECONDS', 1.0):
            store = self.open(BROKEN)
            with self.busy('.corrupt-', times=2):
                self.assertEqual(store.list(limit=5)['total'], 0)
        self.assertEqual(len(store.record_health()['corrupt_quarantined']), 1)

    def test_undecodable_bytes_are_moved_aside(self):
        raw = b'[{"session_id": "a\xff\xfe"}]'
        store = self.open(raw)
        self.assertEqual(store.list(limit=5)['total'], 0)
        health = store.record_health()
        self.assertEqual((self.path.parent / health['corrupt_quarantined'][0])
                         .read_bytes(), raw)

    def test_age_counts_from_the_day_it_was_moved(self):
        self.path.write_bytes(BROKEN)
        old = time.time() - 100 * 86400
        os.utime(self.path, (old, old))
        store = SessionStore(self.path)
        store.list(limit=5)
        detail = store.record_health()['corrupt_quarantined_details'][0]
        self.assertLess(detail['age_days'], 1)
        self.assertFalse(detail['retention_exceeded'])

    def test_hand_edited_file_with_bom_is_read(self):
        text = json.dumps([{'session_id': 'a', 'status': 'complete'}])
        store = self.open(b'\xef\xbb\xbf' + text.encode('utf-8'))
        self.assertEqual(store.list(limit=5)['total'], 1)
        self.assertEqual(store.record_health()['corrupt_quarantined'], [])

    def test_unreadable_file_does_not_stop_startup_and_is_handled_later(self):
        for kind, ident in ((SessionStore, 'session_id'),
                            (WorkSessionStore, 'work_session_id')):
            with self.subTest(kind.__name__):
                rows = [{ident: 'a', 'status': 'running'}]
                self.path.write_text(json.dumps(rows), encoding='utf-8')
                store = kind(self.path)
                with patch.object(Path, 'read_text',
                                  side_effect=PermissionError('in use')), \
                        contextlib.redirect_stdout(io.StringIO()) as log:
                    self.assertEqual(store.mark_interrupted_at_start(), [])
                    with self.assertRaises(PermissionError):
                        store.get('a')
                    self.assertEqual(store.record_health()['start_error'],
                                     'PermissionError: in use')
                self.assertIn('sessions.json', log.getvalue())
                # 読めた時点で、前回から残った実行中を中断へ直してから使う。
                self.assertEqual(store.get('a')['status'], 'interrupted')
                self.assertIsNone(store.record_health()['start_error'])
                fresh = store.create({'status': 'running'})
                self.assertEqual(store.get(fresh[ident])['status'], 'running')

    def test_health_does_not_show_the_folder(self):
        store = self.open(b'[]')
        with patch.object(Path, 'read_text', side_effect=PermissionError(
                13, 'Permission denied', str(self.path))), \
                contextlib.redirect_stdout(io.StringIO()):
            store.mark_interrupted_at_start()
            self.assertEqual(store.record_health()['start_error'],
                             'PermissionError: Permission denied')

    @unittest.skipUnless(os.name == 'nt', 'Windowsの共有違反だけに起きる')
    def test_health_finishes_the_postponed_step_without_waiting(self):
        import ctypes
        rows = [{'session_id': 'a', 'status': 'running'}]
        store = self.open(json.dumps(rows).encode('utf-8'))
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.restype = ctypes.c_void_p
        # 他のプログラムが、共有を許さずに開いている状態（GENERIC_READ、共有0）。
        handle = kernel.CreateFileW(str(self.path), 0x80000000, 0, None, 3,
                                    0x80, None)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                store.mark_interrupted_at_start()
            with patch.object(record_store, 'SHARING_WAIT_SECONDS', 30):
                begin = time.monotonic()
                self.assertIsNotNone(store.record_health()['start_error'])
                self.assertLess(time.monotonic() - begin, 5)
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
        self.assertIsNone(store.record_health()['start_error'])
        saved = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(saved[0]['status'], 'interrupted')

    def test_postponed_step_is_kept_when_saving_fails(self):
        rows = [{'session_id': 'a', 'status': 'running'}]
        store = self.open(json.dumps(rows).encode('utf-8'))
        with self.busy('sessions.json'), \
                contextlib.redirect_stdout(io.StringIO()):
            store.mark_interrupted_at_start()
            with self.assertRaises(PermissionError):
                store.get('a')
            self.assertIsNotNone(store.record_health()['start_error'])
        self.assertEqual(store.get('a')['status'], 'interrupted')


if __name__ == '__main__':
    unittest.main()
