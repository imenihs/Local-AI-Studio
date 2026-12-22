# -*- coding: utf-8 -*-
"""推論試行の記録（設計ID T、AUTONOMOUS_WORK_DESIGN §12）。

engine.checked の上限到達による作り直しを含め、試行ごとの上限・終了理由・
トークン数・速度が phase sink に残り、委任記録の generate 項目へ写ること。
完了フレームが届かなかった試行は、呼び出し側が知る終わり方で閉じること。
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from studio.delegation import (finish_inference_attempt,
                               start_inference_attempt,
                               take_inference_attempts)
from studio.engine import install
from studio.schemas import Policy


def frame(content=None, thinking=None, done=False, reason=None, **metrics):
    message = {}
    if content is not None:
        message['content'] = content
    if thinking is not None:
        message['thinking'] = thinking
    data = {'message': message, 'done': done, **metrics}
    if reason is not None:
        data['done_reason'] = reason
    return data


def make_engine(infer):
    fake_app = SimpleNamespace(get=lambda *a, **k: (lambda f: f))
    S = SimpleNamespace(app=fake_app, CONFIG={
        'thinking_models': ['qwen', 'gemma'],
        'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'}})
    install(S)
    # 試行ごとに上限を倍にする実装（context.plan）と同じ形の計画を返す。
    S.policy_for = lambda model, messages, stage, request, attempt, *a, **k: {
        'options': {'num_predict': 4096 * (2 ** attempt), 'num_ctx': 16384},
        'think': True}
    S.infer = infer
    return S


class EngineInferenceRecordTest(unittest.IsolatedAsyncioTestCase):
    async def test_length_retry_is_recorded_per_attempt(self):
        calls = []

        async def infer(h, model, messages, stream=False, **extra):
            calls.append(1)
            if len(calls) == 1:
                yield frame(thinking='考え')
                yield frame(thinking='続き')
                yield frame(done=True, reason='length', eval_count=4096,
                            eval_duration=2_000_000_000,
                            prompt_eval_count=300,
                            prompt_eval_duration=500_000_000,
                            load_duration=7_400_000_000)
            else:
                yield frame(thinking='考え')
                yield frame(content='答え')
                yield frame(done=True, reason='stop', eval_count=5000,
                            eval_duration=2_500_000_000,
                            prompt_eval_count=300,
                            prompt_eval_duration=500_000_000)
        S = make_engine(infer)
        phase = {}
        answer = await S.complete(None, 'gemma', [], stage='specialist',
                                  request=Policy(auto_retry=True),
                                  phase_sink=phase)
        self.assertEqual(answer, '答え')
        records = take_inference_attempts(phase, 'stop')
        self.assertEqual([r['finish'] for r in records], ['length', 'stop'])
        first, second = records
        self.assertEqual((first['attempt'], first['num_predict'],
                          first['num_ctx'], first['think']),
                         (1, 4096, 16384, True))
        self.assertEqual(second['num_predict'], 8192)
        self.assertEqual(first['generation_tokens'], 4096)
        self.assertEqual(first['prompt_tokens'], 300)
        self.assertEqual(first['generation_tps'], 2048.0)
        self.assertEqual(first['prompt_tps'], 600.0)
        self.assertEqual(first['load_seconds'], 7.4)
        self.assertEqual((first['thinking_frames'], first['content_frames']),
                         (2, 0))
        self.assertEqual((second['thinking_frames'], second['content_frames']),
                         (1, 1))
        self.assertNotIn('load_seconds', second)
        # 内部の単調時計は記録へ出さない。取り出した後の sink は空。
        self.assertTrue(all('_started' not in r for r in records))
        self.assertTrue(all('elapsed_seconds' in r for r in records))
        self.assertNotIn('inference_attempts', phase)

    async def test_upstream_end_without_done_is_recorded(self):
        async def infer(h, model, messages, stream=False, **extra):
            yield frame(content='途中')
        S = make_engine(infer)
        phase = {}
        with self.assertRaises(Exception):
            await S.complete(None, 'qwen', [], stage='specialist',
                             request=Policy(auto_retry=False),
                             phase_sink=phase)
        records = take_inference_attempts(phase, 'error')
        self.assertEqual([r['finish'] for r in records], ['upstream_ended'])

    async def test_without_sink_nothing_is_recorded(self):
        async def infer(h, model, messages, stream=False, **extra):
            yield frame(content='通常回答')
            yield frame(done=True, reason='stop')
        S = make_engine(infer)
        answer = await S.complete(None, 'qwen', [], stage='specialist',
                                  request=Policy(auto_retry=False))
        self.assertEqual(answer, '通常回答')


class TakeInferenceAttemptsTest(unittest.TestCase):
    def test_running_attempt_is_closed_with_terminal(self):
        phase = {}
        start_inference_attempt(phase, 0, {'options': {'num_predict': 4096}})
        finish_inference_attempt(phase, 'length', {'eval_count': 4096})
        start_inference_attempt(phase, 1, {})
        records = take_inference_attempts(phase, 'budget_exceeded')
        self.assertEqual([r['finish'] for r in records],
                         ['length', 'budget_exceeded'])
        self.assertIsNone(records[1]['num_predict'])
        self.assertIn('elapsed_seconds', records[1])

    def test_none_sink_is_ignored(self):
        start_inference_attempt(None, 0, {})
        finish_inference_attempt(None, 'stop')
        self.assertEqual(take_inference_attempts(None, 'stop'), [])


class DelegationRecordTest(unittest.TestCase):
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

    def test_generate_entry_carries_inference_attempts(self):
        async def ask(role, prompt, partial_sink=None, phase_sink=None, **_):
            # エンジン層の記録を模す: 上限到達で作り直し、2回目で完了。
            start_inference_attempt(phase_sink, 0,
                                    {'options': {'num_predict': 4096}})
            finish_inference_attempt(phase_sink, 'length',
                                     {'eval_count': 4096})
            start_inference_attempt(phase_sink, 1,
                                    {'options': {'num_predict': 8192}})
            finish_inference_attempt(phase_sink, 'stop', {'eval_count': 5000})
            return '回答'

        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp, ask)
            result = asyncio.run(service.specialist(
                'review', '答えて', fetch_urls=False, budget_class='quick'))
            self.assertEqual(result['status'], 'complete')
            generate = [a for a in result['attempts']
                        if a.get('kind') == 'generate']
            self.assertEqual(len(generate), 1)
            inference = generate[0]['inference']
            self.assertEqual([(r['finish'], r['num_predict'],
                               r['generation_tokens']) for r in inference],
                             [('length', 4096, 4096), ('stop', 8192, 5000)])
            # 保存された委任記録にも同じ内容が残る。
            saved = service._sessions.get(result['session_id'])
            saved_generate = [a for a in saved['attempts']
                              if a.get('kind') == 'generate']
            self.assertEqual(saved_generate[0]['inference'], inference)

    def test_timed_out_attempt_is_closed_as_budget_exceeded(self):
        async def ask(role, prompt, partial_sink=None, phase_sink=None, **_):
            start_inference_attempt(phase_sink, 0,
                                    {'options': {'num_predict': 4096}})
            await asyncio.sleep(60)
            return '届かない回答'

        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp, ask)
            result = asyncio.run(service.specialist(
                'review', '答えて', fetch_urls=False, budget_seconds=5))
            self.assertEqual(result['status'], 'budget_exceeded')
            generate = [a for a in result['attempts']
                        if a.get('kind') == 'generate']
            self.assertEqual(
                [r['finish'] for r in generate[0]['inference']],
                ['budget_exceeded'])

    def test_fake_ask_without_records_keeps_entry_shape(self):
        async def ask(role, prompt, partial_sink=None, phase_sink=None, **_):
            return '回答'

        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp, ask)
            result = asyncio.run(service.specialist(
                'review', '答えて', fetch_urls=False, budget_class='quick'))
            generate = [a for a in result['attempts']
                        if a.get('kind') == 'generate']
            self.assertNotIn('inference', generate[0])


if __name__ == '__main__':
    unittest.main()
