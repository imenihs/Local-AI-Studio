# -*- coding: utf-8 -*-
"""担当O 候補・ジョブUX: needs_review の内訳(承認待ち真/統合済み)分類。

統合済み(auto_promote/手動承認)を承認待ちと誤表示しないこと、壊れた
promotion.json や処理中 stage を統合済みにしないこと、分類・検索での
絞り込みと破棄可表示(削除機能は作らない)を固定する。
"""
import json
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from studio.jobs import Jobs
from studio.storage import open_db
from tests.static_text import read_static

ROOT = Path(__file__).resolve().parent.parent


class JobListUxTest(unittest.TestCase):
    def _jobs(self, tmp):
        base = Path(tmp)

        async def ask(role, text, **kwargs):
            return 'ok'

        return Jobs(lambda: open_db(base), base, {'development': {}}, ask), base

    def _insert(self, jobs, job_id, status, stage, created, goal='目標'):
        with closing(jobs.db()) as c:
            c.execute(
                'INSERT INTO dev_jobs(id,status,stage,request,result,error,'
                'created,updated) VALUES (?,?,?,?,?,?,?,?)',
                (job_id, status, stage,
                 json.dumps({'goal': goal, 'mode': 'deterministic_patch'}),
                 None, None, created, created))
            c.commit()

    def _promotion(self, base, job_id, text):
        folder = base / '.localai-work' / job_id
        folder.mkdir(parents=True)
        (folder / 'promotion.json').write_text(text, encoding='utf-8')

    def _seed(self, jobs, base):
        now = time.time()
        self._insert(jobs, 'a' * 32, 'needs_review', 'candidate ready', now)
        self._insert(jobs, 'b' * 32, 'needs_review',
                     'auto-promoted and committed', now - 1)
        self._insert(jobs, 'c' * 32, 'needs_review', 'candidate ready', now - 2)
        self._promotion(base, 'c' * 32,
                        json.dumps({'status': 'promoted', 'changed': ['x.py']}))
        # 処理中 stage と壊れた journal は統合済みにしない。
        self._insert(jobs, 'd' * 32, 'needs_review', 'auto-promoting', now - 3)
        self._insert(jobs, 'e' * 32, 'needs_review', 'candidate ready', now - 4)
        self._promotion(base, 'e' * 32, '{broken')
        self._insert(jobs, 'f' * 32, 'failed', 'verification failed', now - 5)
        self._insert(jobs, 'g' * 32, 'running', 'code', now - 6)
        self._insert(jobs, 'h' * 32, 'cancelled', 'cancelled', now - 7)

    def test_list_categories_and_disposable(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs, base = self._jobs(tmp)
            self._seed(jobs, base)
            rows = {row['id'][0]: row for row in jobs.list(limit=100)}
            self.assertEqual(rows['a']['category'], 'awaiting_review')
            self.assertEqual(rows['a']['category_label'], '承認待ち（真）')
            self.assertFalse(rows['a']['disposable'])
            self.assertEqual(rows['b']['category'], 'integrated')
            self.assertEqual(rows['c']['category'], 'integrated')
            self.assertTrue(rows['b']['disposable'])
            self.assertEqual(rows['d']['category'], 'awaiting_review')
            self.assertEqual(rows['e']['category'], 'awaiting_review')
            self.assertEqual(rows['f']['category'], 'failed')
            self.assertTrue(rows['f']['disposable'])
            self.assertEqual(rows['g']['category'], 'active')
            self.assertFalse(rows['g']['disposable'])
            self.assertEqual(rows['h']['category'], 'closed')
            self.assertTrue(rows['h']['disposable'])

    def test_pseudo_status_and_category_search_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs, base = self._jobs(tmp)
            self._seed(jobs, base)
            awaiting = jobs.list(limit=100, status='awaiting_review')
            self.assertEqual({row['id'][0] for row in awaiting},
                             {'a', 'd', 'e'})
            integrated = jobs.list(limit=100, status='integrated')
            self.assertEqual({row['id'][0] for row in integrated}, {'b', 'c'})
            self.assertEqual(
                {row['id'][0] for row in jobs.list(limit=100, q='統合済み')},
                {'b', 'c'})
            self.assertEqual(
                {row['id'][0] for row in jobs.list(limit=100, q='破棄可')},
                {'b', 'c', 'f', 'h'})
            # 分類絞り込みでもページングが効く。
            page = jobs.list(limit=2, offset=2, status='awaiting_review')
            self.assertEqual([row['id'][0] for row in page], ['e'])
            with self.assertRaises(ValueError):
                jobs.list(status='bogus')

    def test_detail_category_and_next_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs, base = self._jobs(tmp)
            self._seed(jobs, base)
            integrated = jobs.get('b' * 32)
            self.assertEqual(integrated['category'], 'integrated')
            self.assertIn('対応不要', integrated['next_action'])
            awaiting = jobs.get('a' * 32)
            self.assertEqual(awaiting['category'], 'awaiting_review')
            self.assertIn('正式反映', awaiting['next_action'])

    def test_dev_html_filter_and_badge_labels(self):
        html = read_static("dev.html")
        self.assertIn('value="awaiting_review">承認待ち（真）', html)
        self.assertIn('value="integrated">統合済み（対応不要）', html)
        self.assertIn('対応不要・破棄可', html)
        self.assertIn('category_label', html)
        # 工程の状態記録が欠けても工程表全体を落とさず、その工程
        # だけ状態未確認・未実行と出す（タスクBM）。
        self.assertIn("||s||'状態未確認'", html)
        self.assertIn('(Array.isArray(w.state?.stages)?w.state.stages:[])[i]||{}', html)
        self.assertIn('子ジョブIDが記録されていないため開けません', html)


if __name__ == '__main__':
    unittest.main()
