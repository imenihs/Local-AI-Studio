# -*- coding: utf-8 -*-
"""担当P 性能経路: 回帰選択の読込1回化 / ジョブ一覧のJSON抽出 / VRAM並行照会。

いずれも「速くする代わりに表示・劣化・順序の意味を変えない」ことを固定する。
"""
import asyncio
import json
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from studio import gpu_fit, vram
from studio.jobs import Jobs
from studio.storage import open_db
from studio.test_runner import select_related_tests


class RegressionSelectionCacheTest(unittest.TestCase):
    def test_each_test_file_read_once_for_many_changed_files(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cand = Path(tmp)
            (cand / 'tests').mkdir()
            for i in range(3):
                (cand / 'tests' / f'test_m{i}.py').write_text(
                    f'from studio.mod{i} import VALUE\n'
                    'import unittest\n'
                    'class T(unittest.TestCase):\n'
                    '    def test_v(self): self.assertEqual(VALUE, 1)\n',
                    encoding='utf-8')
            reads = []
            real_read = Path.read_text

            def counting(self, *args, **kwargs):
                if self.name.startswith('test_'):
                    reads.append(self.name)
                return real_read(self, *args, **kwargs)

            with mock.patch.object(Path, 'read_text', counting):
                sel = select_related_tests(
                    cand, [f'studio/mod{i}.py' for i in range(3)])
            self.assertEqual(sel['selected_tests'],
                             ['test_m0', 'test_m1', 'test_m2'])
            # 変更3件でも各テストの読込は1回だけ (従来は変更件数分)。
            self.assertEqual(sorted(reads),
                             ['test_m0.py', 'test_m1.py', 'test_m2.py'])


class JobListExtractionTest(unittest.TestCase):
    def _jobs(self, tmp):
        base = Path(tmp)

        async def ask(role, text, **kwargs):
            return 'ok'

        return Jobs(lambda: open_db(base), base, {'development': {}}, ask)

    def _insert(self, jobs, job_id, request, created):
        with closing(jobs.db()) as c:
            c.execute(
                'INSERT INTO dev_jobs(id,status,stage,request,result,error,'
                'created,updated) VALUES (?,?,?,?,?,?,?,?)',
                (job_id, 'needs_review', 'code', request, None, None,
                 created, created))
            c.commit()

    def test_list_extracts_goal_mode_and_degrades_corrupt(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            jobs = self._jobs(tmp)
            big = json.dumps({
                'goal': '大きなパッチ', 'mode': 'deterministic_patch',
                'owner_id': 'u1',
                'patches': {'a.py': {'content': 'x' * 60000}}})
            self._insert(jobs, 'big', big, 300)
            self._insert(jobs, 'broken', '{oops', 200)
            self._insert(jobs, 'nonobj', '[1,2]', 100)
            self._insert(jobs, 'oddgoal',
                         json.dumps({'goal': 5, 'mode': None}), 50)

            rows = {r['id']: r for r in jobs.list(limit=10)}
            self.assertEqual(rows['big']['goal'], '大きなパッチ')
            self.assertEqual(rows['big']['mode'], 'deterministic_patch')
            self.assertEqual(rows['big']['data_corrupt'], [])
            self.assertNotIn('request', rows['big'])
            for bad in ('broken', 'nonobj'):
                self.assertEqual(rows[bad]['data_corrupt'], ['request'])
                self.assertEqual(rows[bad]['goal'], '')
                self.assertEqual(rows[bad]['mode'], 'auto')
            self.assertEqual(rows['oddgoal']['goal'], '')
            self.assertEqual(rows['oddgoal']['mode'], 'auto')
            self.assertEqual(rows['oddgoal']['data_corrupt'], [])

            # 壊れた行があっても本人一覧・検索が落ちない。
            self.assertEqual([r['id'] for r in jobs.list(owner_id='u1')],
                             ['big'])
            self.assertEqual([r['id'] for r in jobs.list(q='大きな')],
                             ['big'])

            with closing(jobs.db()) as c:
                indexes = {r[0] for r in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertTrue({'dev_jobs_created', 'dev_jobs_status_created',
                             'agent_steps_job'} <= indexes)


class VramMeasureParallelTest(unittest.TestCase):
    def test_ollama_and_nvidia_smi_run_concurrently(self):
        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {'models': [{'name': 'm', 'digest': 'd',
                                    'size': 10, 'size_vram': 4,
                                    'context_length': 8}]}

        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url):
                await asyncio.sleep(0.25)
                return Resp()

        class Proc:
            returncode = 0

            async def communicate(self):
                await asyncio.sleep(0.25)
                return (b'GPU X, uuid-1, 16000, 4000, 12000, 555.1',
                        b'')

        async def fake_exec(*args, **kwargs):
            return Proc()

        async def run():
            with mock.patch.object(vram.httpx, 'AsyncClient', Client), \
                    mock.patch.object(gpu_fit.shutil, 'which',
                                      return_value='nvidia-smi'), \
                    mock.patch.object(vram, 'ollama_vram_mib', return_value=1), \
                    mock.patch('studio.vram.asyncio.create_subprocess_exec',
                               fake_exec):
                start = time.monotonic()
                out = await vram.measure(
                    ['http://a', 'http://b'], gpu_index=0)
                return out, time.monotonic() - start

        out, elapsed = asyncio.run(run())
        # 直列なら 0.25*3=0.75s 以上。並行なら最長1本分+余裕で終わる。
        self.assertLess(elapsed, 0.55)
        self.assertEqual(out['errors'], [])
        self.assertEqual(len(out['loaded_models']), 2)
        self.assertEqual(out['loaded_models'][0]['non_gpu_bytes_estimate'], 6)
        self.assertEqual(out['gpu']['used_mib'], 4000)

    def test_partial_failure_keeps_other_side(self):
        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url):
                raise RuntimeError('down')

        async def run():
            with mock.patch.object(vram.httpx, 'AsyncClient', Client), \
                    mock.patch.object(gpu_fit.shutil, 'which',
                                      return_value=None):
                return await vram.measure('http://a')

        out = asyncio.run(run())
        self.assertIsNone(out['loaded_models'])
        self.assertIsNone(out['gpu'])
        self.assertEqual(out['errors'],
                         ['Ollama /api/ps: RuntimeError',
                          'nvidia-smi unavailable'])


if __name__ == '__main__':
    unittest.main()
