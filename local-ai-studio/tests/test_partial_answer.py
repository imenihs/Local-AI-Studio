# -*- coding: utf-8 -*-
"""delegate 部分結果保持: engine.checked/complete が生成途中の content を
上限付き sink へ残し、取消・失敗・再試行でも二重化や消失が起きないこと。
thinking は partial_answer に含めない。
"""
import asyncio
import unittest
from types import SimpleNamespace

from studio.delegation import (PARTIAL_ANSWER_MAX_CHARS, new_partial_sink,
                               partial_answer_of, record_partial_answer,
                               reset_partial_answer)
from studio.engine import install
from studio.schemas import Policy


def frame(content=None, thinking=None, done=False, reason=None):
    message = {}
    if content is not None:
        message['content'] = content
    if thinking is not None:
        message['thinking'] = thinking
    data = {'message': message, 'done': done}
    if reason is not None:
        data['done_reason'] = reason
    return data


class PartialSinkTest(unittest.TestCase):
    def test_cap_truncates_and_reset_clears(self):
        sink = new_partial_sink()
        record_partial_answer(sink, 'x' * (PARTIAL_ANSWER_MAX_CHARS + 10))
        text, truncated = partial_answer_of(sink)
        self.assertEqual(len(text), PARTIAL_ANSWER_MAX_CHARS)
        self.assertTrue(truncated)
        # 上限到達後の追記も切捨てとして記録され、本文は増えない。
        record_partial_answer(sink, 'y')
        self.assertEqual(partial_answer_of(sink), (text, True))
        reset_partial_answer(sink)
        self.assertEqual(partial_answer_of(sink), ('', False))
        # sink 無し・空文字・非文字列は黙って無視する（通常経路を壊さない）。
        record_partial_answer(None, 'x')
        record_partial_answer(sink, '')
        record_partial_answer(sink, None)
        self.assertEqual(partial_answer_of(sink), ('', False))
        self.assertEqual(partial_answer_of(None), ('', False))


class EnginePartialAnswerTest(unittest.IsolatedAsyncioTestCase):
    def make_engine(self, infer):
        # install は /api/inference/config を S.app へ登録するため、
        # デコレータだけ受ける最小の偽 app を渡す。
        fake_app = SimpleNamespace(
            get=lambda *a, **k: (lambda f: f))
        S = SimpleNamespace(app=fake_app, CONFIG={
            'thinking_models': ['qwen', 'gemma'],
            'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'}})
        install(S)
        S.policy_for = lambda *a, **k: {}
        S.infer = infer
        return S

    async def test_cancel_keeps_partial_without_thinking(self):
        async def infer(h, model, messages, stream=False, **extra):
            yield frame(thinking='考え中')
            yield frame(content='途中')
            yield frame(content='までの回答')
            await asyncio.sleep(30)
            yield frame(done=True, reason='stop')
        S = self.make_engine(infer)
        sink = new_partial_sink()
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(
                S.complete(None, 'qwen', [], stage='specialist',
                           request=Policy(auto_retry=False),
                           partial_sink=sink), 0.5)
        self.assertEqual(partial_answer_of(sink), ('途中までの回答', False))

    async def test_upstream_failure_keeps_partial(self):
        async def infer(h, model, messages, stream=False, **extra):
            yield frame(content='前半')
            raise RuntimeError('Ollama stream idle timeout')
            yield  # pragma: no cover - async generator 化のため
        S = self.make_engine(infer)
        sink = new_partial_sink()
        with self.assertRaises(RuntimeError):
            await S.complete(None, 'qwen', [], stage='specialist',
                             request=Policy(auto_retry=False),
                             partial_sink=sink)
        self.assertEqual(partial_answer_of(sink), ('前半', False))

    async def test_retry_resets_partial_to_avoid_duplication(self):
        attempts = []

        async def infer(h, model, messages, stream=False, **extra):
            attempts.append(1)
            if len(attempts) == 1:
                yield frame(content='旧試行')
                yield frame(done=True, reason='length')
            else:
                yield frame(content='新試行の回答')
                yield frame(done=True, reason='stop')
        S = self.make_engine(infer)
        sink = new_partial_sink()
        answer = await S.complete(None, 'qwen', [], stage='specialist',
                                  request=Policy(auto_retry=True),
                                  partial_sink=sink)
        self.assertEqual(answer, '新試行の回答')
        self.assertEqual(partial_answer_of(sink), ('新試行の回答', False))

    async def test_no_sink_keeps_legacy_behaviour(self):
        async def infer(h, model, messages, stream=False, **extra):
            yield frame(content='通常回答')
            yield frame(done=True, reason='stop')
        S = self.make_engine(infer)
        answer = await S.complete(None, 'qwen', [], stage='specialist',
                                  request=Policy(auto_retry=False))
        self.assertEqual(answer, '通常回答')
