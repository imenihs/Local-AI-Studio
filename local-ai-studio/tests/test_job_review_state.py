# -*- coding: utf-8 -*-
"""承認待ち候補の行き先（§77）: 却下の記録と理由の引き渡し、古い候補の判定。"""
import json
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import release_guard
from studio.jobs import Jobs
from tests import test_v073 as v073


class ReviewStateTest(unittest.TestCase):
    # 実DB・実候補フォルダ・HTTPで動かす土台だけを借りる（試験は引き継がない）。
    setUp = v073.TestIntegrated.setUp
    tearDown = v073.TestIntegrated.tearDown
    post = v073.TestIntegrated.post
    get = v073.TestIntegrated.get
    wait = v073.TestIntegrated.wait
    direct = v073.TestIntegrated.direct
    patch_request = v073.TestIntegrated.patch_request

    def candidate(self, **kw):
        row = self.wait('jobs/' + self.post('jobs', self.patch_request(**kw))['id'])
        self.assertEqual(row['status'], 'needs_review', row)
        return row

    def reject(self, job_id, reason='戻り値の型が違う'):
        return self.c.post(f'/api/v1/dev/jobs/{job_id}/reject',
                           json={'reason': reason})

    def ids(self, status):
        return [r['id'] for r in self.get('jobs?status=' + status)]

    def approve(self, job_id):
        with patch('builtins.print'), \
                patch.object(release_guard, 'stopped'):
            release_guard.approve(self.base, job_id, confirmed=True)

    def test_rejected_candidate_leaves_queue_and_cannot_be_promoted(self):
        row = self.candidate()
        self.assertEqual(self.ids('awaiting_review'), [row['id']])
        res = self.reject(row['id'])
        self.assertEqual(res.status_code, 200, res.text)
        row = self.get('jobs/' + row['id'])
        self.assertEqual((row['category'], row['disposable']),
                         ('rejected', True))
        self.assertIn('戻り値の型が違う', row['next_action'])
        self.assertEqual(self.ids('awaiting_review'), [])
        self.assertEqual(self.ids('rejected'), [row['id']])
        self.assertEqual([r['id'] for r in self.m.dev_jobs.list(q='却下済み')],
                         [row['id']])
        with self.assertRaisesRegex(RuntimeError, '却下済み'):
            self.approve(row['id'])
        res = self.c.post(
            f'/api/v1/dev/jobs/{row["id"]}/promote',
            json={'confirm': True, 'diff_hash': row['result']['diff_hash']})
        self.assertNotEqual(res.status_code, 200, res.text)
        self.assertIn('return 1', (self.base / 'sample.py').read_text())

    def test_rejection_outlives_event_pruning(self):
        # イベント履歴は件数上限で消える。消えても却下は効き続ける。
        row = self.candidate()
        self.reject(row['id'])
        with closing(self.m.db()) as c:
            c.execute('DELETE FROM dev_events')
            c.commit()
        self.assertEqual(self.get('jobs/' + row['id'])['category'], 'rejected')

    def test_old_rejection_events_are_carried_over(self):
        row = self.candidate()
        jobs = self.m.dev_jobs
        jobs.events_store.add(row['id'], 'candidate_rejected',
                              diff_hash=row['result']['diff_hash'],
                              reason='以前の却下')
        reopened = Jobs(self.m.db, self.base, self.m.CONFIG, None)
        self.assertEqual(reopened.rejection(row['id'])['reason'], '以前の却下')

    def test_reason_is_required_and_first_decision_stays(self):
        row = self.candidate()
        for bad in (None, '', '  ', 'x' * 501, 3):
            self.assertEqual(self.reject(row['id'], bad).status_code, 400, bad)
        self.reject(row['id'], '最初の理由')
        again = self.reject(row['id'], '別の理由').json()
        self.assertTrue(again['already_rejected'])
        self.assertEqual(again['reason'], '最初の理由')
        self.assertEqual(self.reject('f' * 32).status_code, 404)

    def test_promoted_candidate_cannot_be_rejected(self):
        row = self.candidate()
        self.approve(row['id'])
        with patch('builtins.print'), patch.object(release_guard, 'stopped'):
            release_guard.promote(self.base, row['id'])
        self.assertEqual(self.reject(row['id']).status_code, 400)
        self.assertEqual(self.get('jobs/' + row['id'])['category'],
                         'integrated')

    def test_reasons_of_all_ancestors_reach_the_model(self):
        first = self.candidate()
        self.reject(first['id'], '境界値を見ていない')
        second = self.candidate(old='return 2', new='return 3',
                                parent_job_id=first['id'])
        self.reject(second['id'], '名前が規約と違う')
        prompts = []

        async def ask(role, prompt, **kw):
            prompts.append(prompt)
            return json.dumps(
                {'edits': [{'old': 'return 3', 'new': 'return 4'}]})
        self.m.dev_jobs.ask = ask
        child = self.wait('jobs/' + self.post('jobs', self.direct(
            parent_job_id=second['id']))['id'])
        self.assertEqual(child['status'], 'needs_review', child)
        self.assertTrue(prompts)
        for prompt in prompts:
            self.assertLess(prompt.index('名前が規約と違う'),
                            prompt.index('境界値を見ていない'))
        # 画面に出す目標は、利用者が書いたまま変えない。
        self.assertEqual(child['request']['goal'], 'Change value')

    def test_changed_source_marks_candidate_outdated(self):
        row = self.candidate()
        source = self.base / 'sample.py'
        original = source.read_bytes()
        source.write_bytes(original + b'# newer\n')
        row = self.get('jobs/' + row['id'])
        self.assertEqual((row['category'], row['outdated']),
                         ('outdated', True))
        # 未反映の変更が残っているため、破棄可とは表示しない。
        self.assertFalse(row['disposable'])
        self.assertEqual(self.ids('outdated'), [row['id']])
        self.assertEqual(self.ids('awaiting_review'), [])
        # 判定は、正式反映が断る条件と同じである。
        self.approve(row['id'])
        with patch('builtins.print'), \
                patch.object(release_guard, 'stopped'), \
                self.assertRaisesRegex(RuntimeError, 'Source changed'):
            release_guard.promote(self.base, row['id'])
        source.write_bytes(original)
        self.assertEqual(self.get('jobs/' + row['id'])['category'],
                         'awaiting_review')

    def test_inherited_candidate_is_compared_with_live_source(self):
        # 子の base_hashes は親候補の内容を指すので、照合に使うと誤判定する。
        first = self.candidate()
        second = self.candidate(old='return 2', new='return 3',
                                parent_job_id=first['id'])
        self.assertEqual(second['category'], 'awaiting_review')

    def test_undecidable_candidate_stays_awaiting(self):
        row = self.candidate()
        (self.base / 'sample.py').write_text('changed\n', encoding='utf-8')
        manifest = self.base / '.localai-work' / row['id'] / 'manifest.json'
        manifest.write_text('{broken', encoding='utf-8')
        self.assertEqual(self.get('jobs/' + row['id'])['category'],
                         'awaiting_review')


if __name__ == '__main__':
    unittest.main()
