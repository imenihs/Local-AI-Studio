# -*- coding: utf-8 -*-
"""委任の出力上限を時間予算と実測速度から決める（設計ID T 対策1）。"""
import asyncio
import contextlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from studio.context import plan as context_plan
from studio.engine import install
from studio.generation_budget import (MIN_SAMPLES, MIN_TOKENS,
                                      recent_generation_tps,
                                      time_based_generation)
from studio.ide_protocol import context_cost


def session(model, created, *records):
    return {'model': model, 'created_at': created,
            'attempts': [{'kind': 'generate', 'inference': list(records)}]}


def rec(tps, finish='stop'):
    return {'finish': finish, 'generation_tps': tps}


class SpeedRecordTest(unittest.TestCase):
    def test_uses_only_measured_finished_attempts_of_the_model(self):
        sessions = [
            session('qwen', 1, rec(10.0), rec(12.0, 'length')),
            session('gemma', 2, rec(99.0)),
            # 完了フレームが届かなかった試行には速度が無く、数えない。
            session('qwen', 3, {'finish': 'budget_exceeded'}, rec(20.0)),
        ]
        self.assertEqual(recent_generation_tps(sessions, 'qwen'),
                         [20.0, 12.0, 10.0])

    def test_recent_limit_keeps_newest(self):
        sessions = [session('qwen', i, rec(float(i))) for i in range(1, 15)]
        self.assertEqual(recent_generation_tps(sessions, 'qwen', limit=3),
                         [14.0, 13.0, 12.0])

    def test_falls_back_to_fixed_without_enough_records(self):
        sessions = [session('qwen', 1, rec(28.0))]
        tokens, basis = time_based_generation(sessions, 'qwen', 300, 0.5)
        self.assertIsNone(tokens)
        self.assertEqual(basis['basis'], 'fixed')
        self.assertEqual((basis['samples'], basis['required']),
                         (1, MIN_SAMPLES))

    def test_tokens_from_remaining_time_and_fastest_speed(self):
        sessions = [session('gemma', i, rec(t))
                    for i, t in enumerate((12.0, 20.0, 18.0))]
        tokens, basis = time_based_generation(sessions, 'gemma', 300, 0.5)
        # 300 秒 × 1.5（延長込み）× 最大 20 tok/s。
        self.assertEqual(tokens, 9000)
        self.assertEqual(basis, {'basis': 'time_budget', 'seconds': 450.0,
                                 'tps': 20.0, 'samples': 3, 'tokens': 9000})
        # 延長済みなら延長分を足さない。極端に短い時間でも最低限の枠は残す。
        self.assertEqual(time_based_generation(sessions, 'gemma', 300, 0.0)[0],
                         6000)
        self.assertEqual(time_based_generation(sessions, 'gemma', 1, 0.0)[0],
                         MIN_TOKENS)


class AskSpecialistTest(unittest.IsolatedAsyncioTestCase):
    def make_engine(self, ceiling):
        fake_app = SimpleNamespace(get=lambda *a, **k: (lambda f: f))
        config = {'thinking_models': ['qwen', 'gemma'],
                  'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'},
                  'max_context': ceiling, 'num_ctx': 4096}
        S = SimpleNamespace(app=fake_app, CONFIG=config)
        install(S)
        S.policy_for = (lambda model, messages, stage='answer', request=None,
                        attempt=0, *a, **k: context_plan(
                            config, model, messages, stage, request,
                            context_cost, attempt))
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE settings(key TEXT, value TEXT)')
        S.db = lambda: _NoClose(db)
        S.lock = asyncio.Lock()

        @contextlib.asynccontextmanager
        async def ide_client():
            yield None
        S.ide_client = ide_client
        seen = {}

        async def complete(h, alias, messages, stage='answer', request=None,
                           **kw):
            seen['plan'] = S.policy_for(alias, messages, stage, request, 0)
            seen['request'] = request
            return '回答'
        S.complete = complete
        return S, seen

    async def test_time_based_cap_disables_retry_and_fits_context(self):
        S, seen = self.make_engine(ceiling=8192)
        answer = await S.ask_specialist('review', '確認して', model='qwen',
                                        thinking=True,
                                        generation_tokens=50000)
        self.assertEqual(answer, '回答')
        request, plan = seen['request'], seen['plan']
        self.assertFalse(request.auto_retry)
        # コンテキスト上限 8192 から入力と余白を除いた量に切り詰める。
        self.assertEqual(plan['options']['num_ctx'], 8192)
        self.assertEqual(plan['options']['num_predict'],
                         8192 - plan['input_estimate'] - plan['margin'])
        self.assertTrue(plan['think'])

    async def test_without_cap_keeps_fixed_budget_and_retry(self):
        S, seen = self.make_engine(ceiling=32768)
        await S.ask_specialist('review', '確認して', model='qwen', thinking=True)
        self.assertTrue(seen['request'].auto_retry)
        self.assertEqual(seen['plan']['options']['num_predict'], 4096)

    async def test_small_cap_is_used_as_is(self):
        S, seen = self.make_engine(ceiling=32768)
        await S.ask_specialist('review', '確認して', model='qwen', thinking=False,
                               generation_tokens=3000)
        self.assertEqual(seen['plan']['options']['num_predict'], 3000)
        self.assertFalse(seen['plan']['think'])

    async def test_default_thinking_follows_role_and_model(self):
        # 既定は役割だけでなくモデルとの組で決まる（§75 の実測）。
        for role, model, expected in (
                ('review', None, False), ('design', None, False),
                ('test_design', None, False), ('design', 'qwen', True),
                ('test_design', 'qwen', True), ('review', 'qwen', False),
                ('design', 'mellum', False)):
            S, seen = self.make_engine(ceiling=32768)
            await S.ask_specialist(role, '確認して', model=model)
            with self.subTest((role, model)):
                self.assertEqual(bool(seen['plan']['think']), expected)
        S, seen = self.make_engine(ceiling=32768)
        await S.ask_specialist('review', '確認して', thinking=True)
        self.assertTrue(seen['plan']['think'])  # 明示の指定が優先


class _NoClose:
    """closing() で閉じられても中身を保つ sqlite 接続の包み。"""
    def __init__(self, db):
        self._db = db

    def execute(self, *a):
        return self._db.execute(*a)

    def close(self):
        pass


class DelegationBasisTest(unittest.TestCase):
    def _service(self, tmp, ask):
        from studio.delegate_service import DelegateService
        base = Path(tmp) / 'local-ai-studio'
        base.mkdir()

        class _Clean:
            def clean(self, text):
                return text or ''

        class _Jobs:
            events_store = _Clean()

        config = {'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'}}
        return DelegateService(config, base, ask=ask, jobs=_Jobs())

    def test_cap_and_basis_reach_ask_and_record(self):
        seen = []

        async def ask(role, prompt, model=None, thinking=None,
                      partial_sink=None, phase_sink=None,
                      generation_tokens=None):
            seen.append(generation_tokens)
            return '回答'

        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp, ask)
            # 実測が無い最初は固定値に戻り、その理由が残る。
            first = asyncio.run(service.specialist(
                'review', '答えて', fetch_urls=False, model='qwen',
                budget_class='quick'))
            gen = [a for a in first['attempts'] if a['kind'] == 'generate'][0]
            self.assertEqual(gen['generation_basis']['basis'], 'fixed')
            self.assertEqual(seen, [None])
            # 実測が3件そろうと、残り時間 × 最大速度の上限が渡る。
            for i, tps in enumerate((10.0, 25.0, 15.0)):
                service._sessions.create({
                    'model': 'qwen', 'created_at': 100 + i, 'status': 'complete',
                    'attempts': [{'kind': 'generate', 'inference': [
                        {'finish': 'stop', 'generation_tps': tps}]}]})
            second = asyncio.run(service.specialist(
                'review', '答えて', fetch_urls=False, model='qwen',
                budget_class='quick'))
            gen = [a for a in second['attempts'] if a['kind'] == 'generate'][0]
            basis = gen['generation_basis']
            self.assertEqual(basis['basis'], 'time_budget')
            self.assertEqual(basis['tps'], 25.0)
            self.assertEqual(seen[-1], basis['tokens'])
            # quick 120 秒 × 延長込み 1.5 × 25 tok/s（計測誤差で数トークン減る）。
            self.assertLessEqual(basis['tokens'], 4500)
            self.assertGreater(basis['tokens'], 4400)


if __name__ == '__main__':
    unittest.main()
