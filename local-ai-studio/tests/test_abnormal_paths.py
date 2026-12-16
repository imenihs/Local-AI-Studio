"""担当K 異常系: 壊れた保存データ・取消競合・不正設定で入口〜出口が落ちないこと。

表示系(状態照会・一覧・イベント)は破損を明示して劣化表示し、実行系
(raw_request・モデル呼出)は明示エラーで止まる、という境界を固定する。
"""
import asyncio
import json
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

import local_config
from studio.jobs import Jobs
from studio.storage import open_db
from studio.telemetry import Events


class AbnormalPathsTest(unittest.TestCase):
    def _jobs(self, tmp, config=None):
        base = Path(tmp)
        calls = []

        async def ask(role, text, **kwargs):
            calls.append((role, text))
            return 'ok'

        jobs = Jobs(lambda: open_db(base), base,
                    config if config is not None else {'development': {}},
                    ask)
        return jobs, base, calls

    def _insert(self, jobs, job_id, status='failed', request='{}',
                result=None, created=None, updated=None):
        now = time.time()
        with closing(jobs.db()) as c:
            c.execute(
                'INSERT INTO dev_jobs(id,status,stage,request,result,error,'
                'created,updated) VALUES (?,?,?,?,?,?,?,?)',
                (job_id, status, 'code', request, result, 'boom',
                 now if created is None else created,
                 now if updated is None else updated))
            c.commit()

    def test_corrupt_job_row_degrades_get_list_and_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs, base, _ = self._jobs(tmp)
            self._insert(jobs, 'bad1', request='{broken', result='[1,2]')
            with closing(jobs.db()) as c:
                c.execute(
                    'INSERT INTO dev_events(job_id,kind,payload,created) '
                    'VALUES (?,?,?,?)',
                    ('bad1', 'model_output', '{broken', time.time()))
                c.execute(
                    'INSERT INTO agent_steps(job_id,role,status,elapsed,'
                    'created) VALUES (?,?,?,?,?)',
                    ('bad1', 'code', 'running', 0, None))
                c.commit()
            journal = base / '.localai-work' / 'bad1'
            journal.mkdir(parents=True)
            (journal / 'promotion.json').write_text('[1]', encoding='utf-8')

            got = jobs.get('bad1')
            self.assertEqual(got['request'], {})
            self.assertIsNone(got['result'])
            self.assertEqual(sorted(got['data_corrupt']),
                             ['event_payload', 'request', 'result'])
            self.assertEqual(got['promotion']['status'], 'unknown')

            rows = jobs.list(q='bad1')
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['data_corrupt'], ['request'])
            self.assertEqual(rows[0]['goal'], '')

            page = jobs.events('bad1')
            self.assertEqual(page['events'][0]['payload'], {'corrupt': True})

    def test_raw_request_refuses_corrupt_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs, _, _ = self._jobs(tmp)
            self._insert(jobs, 'bad2', request='[1]')
            with self.assertRaises(ValueError):
                jobs.raw_request('bad2')

    def test_call_after_cancel_does_not_call_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs, _, calls = self._jobs(tmp)
            self._insert(jobs, 'cancelled1', status='cancelled',
                         request=json.dumps({'goal': 'x'}))
            with self.assertRaises(RuntimeError):
                asyncio.run(jobs.call('cancelled1', 'code', 'hi'))
            self.assertEqual(calls, [])

    def test_call_on_active_job_still_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs, _, calls = self._jobs(tmp)
            self._insert(jobs, 'run1', status='running',
                         request=json.dumps({'goal': 'x'}))
            self.assertEqual(
                asyncio.run(jobs.call('run1', 'code', 'hi')), 'ok')
            self.assertEqual(len(calls), 1)

    def test_invalid_numeric_config_is_explicit_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs, _, _ = self._jobs(
                tmp, {'development': {'step_timeout_seconds': {'code': None}}})
            with self.assertRaises(ValueError):
                jobs.step_deadline('code')
            jobs2, _, _ = self._jobs(
                tmp, {'development': {'step_timeout_seconds': True}})
            with self.assertRaises(ValueError):
                jobs2.step_deadline('code')
            jobs3, _, _ = self._jobs(
                tmp, {'development': {'step_timeout_seconds': 42}})
            self.assertEqual(jobs3.step_deadline('code'), 42)
            jobs_inf, _, _ = self._jobs(
                tmp, {'development': {'step_timeout_seconds': float('inf')}})
            with self.assertRaises(ValueError):
                jobs_inf.step_deadline('code')
            jobs4, _, _ = self._jobs(tmp, {'development': []})
            with self.assertRaises(ValueError):
                jobs4.step_deadline('code')

    def test_local_config_rejects_non_object_and_bad_public_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'config.json').write_text('[1]', encoding='utf-8')
            (base / 'config.local.json').write_text('{}', encoding='utf-8')
            with self.assertRaises(ValueError):
                local_config.load(base)
            with self.assertRaises(ValueError):
                local_config.public_url({'remote': {'public_url': 123}})
            self.assertEqual(
                local_config.public_url({'remote': {'public_url': ' x '}}),
                'x/')

    def test_telemetry_survives_binary_api_key_and_bad_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'api-key.txt').write_bytes(b'\xff\xfe')
            events = Events(lambda: open_db(base),
                            {'development': []}, base)
            self.assertEqual(events.clean('plain'), 'plain')
            self.assertEqual(events.text('abc')['capture'], 'disabled')
            with closing(events.db()) as c:
                c.execute(
                    'INSERT INTO dev_ide_diagnostics(payload,created) '
                    'VALUES (?,?)', ('{broken', time.time()))
                c.commit()
            self.assertTrue(events.ide_history()[0]['corrupt'])


if __name__ == '__main__':
    unittest.main()
