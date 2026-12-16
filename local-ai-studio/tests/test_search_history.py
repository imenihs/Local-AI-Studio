# -*- coding: utf-8 -*-
"""担当AM 検索・履歴管理: チャット本文検索/ジョブ複数語検索/監査ログ検索。"""
import importlib.util
import json
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from studio.jobs import Jobs
from studio.remote_ops import AuditLog
from studio.storage import open_db

ROOT = Path(__file__).resolve().parent.parent


class ChatSearchTest(unittest.TestCase):
    def test_body_and_title_multi_token_search_with_snippet(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ('app.py', 'config.json'):
                shutil.copy(ROOT / name, base / name)
            with closing(sqlite3.connect(base / 'chats.sqlite3')) as c:
                c.executescript(
                    "CREATE TABLE chats(id TEXT PRIMARY KEY,title TEXT,"
                    "updated TEXT DEFAULT CURRENT_TIMESTAMP);"
                    "CREATE TABLE messages(id INTEGER PRIMARY KEY,"
                    "chat_id TEXT,role TEXT,content TEXT);"
                    "INSERT INTO chats(id,title,updated) VALUES"
                    " ('a','会議メモ','2026-01-02'),('b','買い物','2026-01-01');"
                    "INSERT INTO messages(chat_id,role,content) VALUES"
                    " ('a','user','来週の 予算   会議で\n見積を確認する'),"
                    " ('b','user','予算だけの話');")
                c.commit()
            spec = importlib.util.spec_from_file_location(
                'studio_search_test', base / 'app.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            with TestClient(module.app) as client:
                client.headers.update(
                    {'Authorization': 'Bearer ' + module.API_KEY})
                # qなしは従来どおり追加項目なし。
                plain = client.get('/api/chats').json()
                self.assertEqual({x['id'] for x in plain}, {'a', 'b'})
                self.assertNotIn('match_snippet', plain[0])
                # 本文の複数語AND（全角空白区切り）: bは「会議」が無い。
                rows = client.get('/api/chats', params={'q': '予算　会議'}).json()
                self.assertEqual([x['id'] for x in rows], ['a'])
                self.assertEqual(rows[0]['matched_in'], 'message')
                self.assertIn('予算 会議', rows[0]['match_snippet'])
                # タイトル一致。
                rows = client.get('/api/chats', params={'q': '買い物'}).json()
                self.assertEqual(rows[0]['matched_in'], 'title')
                self.assertIsNone(rows[0]['match_snippet'])
                # 上限超過は明示400。
                self.assertEqual(client.get(
                    '/api/chats', params={'q': 'x' * 201}).status_code, 400)
                self.assertEqual(client.get(
                    '/api/chats',
                    params={'q': ' '.join(['語'] * 9)}).status_code, 400)


class JobSearchTest(unittest.TestCase):
    def _seed(self, tmp):
        base = Path(tmp)

        async def ask(role, text, **kwargs):
            return 'ok'

        jobs = Jobs(lambda: open_db(base), base, {'development': {}}, ask)
        now = time.time()
        rows = [
            ('a' * 32, 'needs_review', 'auto-promoted and committed',
             '認証UX改善', 'deterministic_patch', now),
            ('b' * 32, 'needs_review', 'candidate ready',
             '認証テスト', 'deterministic_patch', now - 1),
            ('c' * 32, 'failed', 'verification failed',
             '認証UX改善', 'patch', now - 2),
        ]
        with closing(jobs.db()) as c:
            for job_id, status, stage, goal, mode, created in rows:
                c.execute(
                    'INSERT INTO dev_jobs(id,status,stage,request,result,'
                    'error,created,updated) VALUES (?,?,?,?,?,?,?,?)',
                    (job_id, status, stage,
                     json.dumps({'goal': goal, 'mode': mode}),
                     None, None, created, created))
            c.commit()
        return jobs

    def test_multi_token_status_mode_and_category_combination(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs = self._seed(tmp)
            ids = lambda rows: {r['id'][0] for r in rows}
            # 複数語AND＋status/modeも検索対象。
            self.assertEqual(ids(jobs.list(q='認証 failed')), {'c'})
            self.assertEqual(
                ids(jobs.list(q='認証 deterministic_patch')), {'a', 'b'})
            # 分類名を他語と併用できる（従来は全体一致時のみ）。
            self.assertEqual(ids(jobs.list(q='統合済み 認証')), {'a'})
            self.assertEqual(ids(jobs.list(q='破棄可　認証')), {'a', 'c'})
            # 明示statusと分類語はAND（矛盾すれば空）。
            self.assertEqual(
                ids(jobs.list(status='failed', q='統合済み')), set())
            self.assertEqual(
                ids(jobs.list(status='awaiting_review', q='認証')), {'b'})
            with self.assertRaises(ValueError):
                jobs.list(q=' '.join(['語'] * 9))


class AuditSearchTest(unittest.TestCase):
    def test_memory_search_filters_and_pagination(self):
        log = AuditLog()
        log.record('started', 'read_file', job_id='job1', target='pc-a')
        log.record('finished', 'read_file', job_id='job1', status='ok',
                   target='pc-a', detail='done')
        log.record('refused', 'write_file', job_id='job2', status='refused',
                   target='pc-b', detail='not allowed')
        result = log.search(q='read_file pc-a')
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['entries'][0]['event'], 'finished')
        self.assertEqual(log.search(event='refused')['total'], 1)
        self.assertEqual(log.search(status='ok')['total'], 1)
        page = log.search(limit=1, offset=1)
        self.assertEqual(page['total'], 3)
        self.assertEqual(len(page['entries']), 1)
        self.assertFalse(page['truncated'])
        with self.assertRaises(ValueError):
            log.search(limit=0)
        with self.assertRaises(ValueError):
            log.search(q='x' * 201)

    def test_file_search_across_days_corrupt_and_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'remote-audit.jsonl').write_text(
                json.dumps({'ts': '2026-01-01T00:00:00+0900',
                            'event': 'started', 'operation': 'legacy_op'})
                + '\n', encoding='utf-8')
            (base / 'remote-audit-2026-01-02.jsonl').write_text(
                '{broken\n'
                + json.dumps({'ts': '2026-01-02T00:00:00+0900',
                              'event': 'finished', 'operation': 'read_file',
                              'status': 'ok'}) + '\n'
                + json.dumps({'ts': '2026-01-02T01:00:00+0900',
                              'event': 'refused', 'operation': 'write_file',
                              'status': 'refused'}) + '\n',
                encoding='utf-8')
            log = AuditLog(base / 'remote-audit.jsonl')
            result = log.search()
            # 旧形式も含め新しい順、壊れ行は数えて飛ばす。
            self.assertEqual(
                [e['operation'] for e in result['entries']],
                ['write_file', 'read_file', 'legacy_op'])
            self.assertEqual(result['skipped_corrupt'], 1)
            self.assertEqual(log.search(q='WRITE_FILE refused')['total'], 1)
            # 走査上限を超えたら新しい側を残し truncated を明示する。
            log.MAX_SEARCH_SCAN = 2
            capped = log.search()
            self.assertTrue(capped['truncated'])
            self.assertEqual(capped['entries'][0]['operation'], 'write_file')


if __name__ == '__main__':
    unittest.main()
