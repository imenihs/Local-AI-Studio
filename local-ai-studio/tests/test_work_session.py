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

    def test_aggregated_evidence_dedupes_descendants(self):
        # 親の取得で子孫の実取得証拠が重複なく統合されること。
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkSessionStore(Path(tmp) / 'work.json')
            ref = {'kind': 'file_read', 'path': 'a.py', 'sha256': 'x' * 64,
                   'range': [1, 10], 'supplied': True, 'truncated': False,
                   'via': 'initial'}
            parent = store.create({'goal': '親', 'evidence_refs': [ref]})
            child = store.create({
                'goal': '子',
                'parent_work_session_id': parent['work_session_id'],
                'evidence_refs': [dict(ref),
                                  {**ref, 'path': 'b.py', 'range': [1, 5]}]})
            store.create({
                'goal': '孫',
                'parent_work_session_id': child['work_session_id'],
                'evidence_refs': [{**ref, 'path': 'c.py', 'range': [2, 3]}]})
            got = store.get_aggregated(parent['work_session_id'])
            self.assertEqual(got['aggregated_evidence_count'], 3)
            self.assertEqual(len(got['descendant_work_session_ids']), 2)
            self.assertIsNone(store.get_aggregated('unknown'))

    def test_child_summaries_and_status_counts(self):
        # 親が子の状態・到達点・証拠件数を一覧できること（§26）。
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkSessionStore(Path(tmp) / 'work.json')
            parent = store.create({'goal': '親', 'status': 'running'})
            store.create({
                'goal': '子1', 'status': 'completed', 'role': 'review',
                'model': 'gemma',
                'parent_work_session_id': parent['work_session_id'],
                'delegation_ids': ['d1'],
                'evidence_refs': [{'kind': 'file_read', 'path': 'a.py'}],
                'checkpoint': {'unconfirmed': []},
                'delegation_link': {'state': 'completed',
                                    'budget_class': 'quick'}})
            store.create({
                'goal': '子2', 'status': 'partial',
                'parent_work_session_id': parent['work_session_id'],
                'checkpoint': {'unconfirmed': ['b.py']}})
            got = store.get_aggregated(parent['work_session_id'])
            self.assertEqual(got['child_status_counts'],
                             {'completed': 1, 'partial': 1})
            self.assertEqual(len(got['child_summaries']), 2)
            first = got['child_summaries'][0]
            self.assertEqual(first['model'], 'gemma')
            self.assertEqual(first['evidence_count'], 1)
            self.assertEqual(first['delegation_link']['budget_class'],
                             'quick')
            self.assertEqual(got['child_summaries'][1]['unconfirmed_count'],
                             1)

    def test_status_map(self):
        self.assertEqual(STATUS_MAP['complete'], 'completed')
        self.assertEqual(STATUS_MAP['budget_exceeded'], 'budget_exhausted')


if __name__ == '__main__':
    unittest.main()
