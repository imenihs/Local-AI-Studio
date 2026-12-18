# 共通作業セッション第一スライスの単体テスト（設計ID B/T）。
import tempfile, unittest
from pathlib import Path

from studio.work_session import (STATUS_MAP, WorkSessionStore,
                                 evidence_from_manifest)


class WorkSessionStoreTest(unittest.TestCase):
    def test_create_parent_link_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkSessionStore(Path(tmp) / 'work.json')
            parent = store.create({'goal': '親作業', 'status': 'completed'})
            child = store.create({
                'goal': '子委任', 'parent_work_session_id': parent['work_session_id'],
                'delegation_ids': ['d1']})
            again = WorkSessionStore(Path(tmp) / 'work.json').get(
                child['work_session_id'])
            self.assertEqual(again['parent_work_session_id'],
                             parent['work_session_id'])
            listed = store.list(limit=10)
            self.assertEqual(listed['total'], 2)
            self.assertEqual(listed['work_sessions'][0]['work_session_id'],
                             child['work_session_id'])
            with self.assertRaises(ValueError):
                store.list(limit=0)

    def test_evidence_refs_exclude_body_text(self):
        refs = evidence_from_manifest([
            {'path': 'a.py', 'sha256': 'x' * 64, 'supplied': True,
             'supplied_range': [1, 10], 'truncated': False, 'text': '秘密本文'},
            {'path': 'b.py', 'supplied': False, 'truncated': True}])
        self.assertEqual(refs[0]['range'], [1, 10])
        self.assertNotIn('text', refs[0])
        self.assertFalse(refs[1]['supplied'])

    def test_status_map(self):
        self.assertEqual(STATUS_MAP['complete'], 'completed')
        self.assertEqual(STATUS_MAP['budget_exceeded'], 'budget_exhausted')


if __name__ == '__main__':
    unittest.main()
