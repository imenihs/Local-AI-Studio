# -*- coding: utf-8 -*-
"""考えが同じ文の繰り返しに入ったら止め、続きを出させる（チャットエージェント設計 §124）。"""
import unittest

from studio.delegation import (classify_delegate_failure,
                               take_inference_attempts)
from studio.runtime import Incomplete
from studio.schemas import Policy
from studio.thinking_loop import KEEP, LoopWatch, repeating
from tests.test_inference_attempt_record import frame, make_engine

CYCLE = ('まず設定ファイルの値を確かめる必要があると考える。\n'
         'しかし、その値がどの環境で使われるのかは分からない。\n'
         'もう一度、設定ファイルの先頭から読み直すことにする。\n')


def feed(text, size=7):
    """小さな断片に分けて渡し、止まった位置を返す。止まらなければ None。"""
    watch = LoopWatch()
    for at in range(0, len(text), size):
        if watch.feed(text[at:at + size]):
            return at + size
    return None


class RepeatingTest(unittest.TestCase):
    def test_exact_cycle_is_found_early(self):
        head = ''.join(f'{n}番目の表示の条件を順に確かめる。\n'
                       for n in range(60))
        stopped = feed(head + CYCLE * 40)
        self.assertIsNotNone(stopped)
        self.assertLess(stopped, len(head) + len(CYCLE) * 10)

    def test_long_thinking_without_repetition_goes_on(self):
        text = ''.join(f'{n}番目のファイルを読み、値が{n * 3}と分かった。\n'
                       for n in range(3000))
        self.assertGreater(len(text), KEEP)
        self.assertIsNone(feed(text, 50))

    def test_similar_lines_with_different_values_go_on(self):
        text = ''.join(CYCLE.replace('設定', f'設定{n}') for n in range(60))
        self.assertIsNone(feed(text))

    def test_short_marks_are_not_a_repetition(self):
        self.assertFalse(repeating('確かめる。\n' + '---\n' * 40))

    def test_saying_the_same_thing_twice_is_not_a_repetition(self):
        self.assertFalse(repeating('調べ始める。\n' + CYCLE * 3 + '次へ。\n'))


class StoppedInferenceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls, self.closed = [], 0
        test = self

        async def infer(h, model, messages, stream=False, **extra):
            test.calls.append(extra)
            try:
                if extra.get('think'):
                    for _ in range(200):
                        yield frame(thinking=CYCLE)
                    yield frame(done=True, reason='length')
                else:
                    yield frame(content='答え')
                    yield frame(done=True, reason='stop')
            finally:
                test.closed += 1
        self.S = make_engine(infer)
        self.S.policy_for = lambda model, messages, stage, request, attempt, \
            *a, **k: {'options': {'num_predict': 6144 * 2 ** attempt,
                                  'num_ctx': 16384},
                      'think': request.thinking is not False}

    async def test_thinking_is_turned_off_and_the_answer_comes(self):
        phase = {}
        answer = await self.S.complete(None, 'qwen', [], stage='specialist',
                                       request=Policy(), phase_sink=phase)
        self.assertEqual(answer, '答え')
        records = take_inference_attempts(phase, 'stop')
        self.assertEqual([r['finish'] for r in records],
                         ['repeating', 'stop'])
        self.assertLess(records[0]['thinking_frames'], 20)
        # 上限に当たったのではないので、生成の予算は増やさない。
        self.assertEqual([r['num_predict'] for r in records], [6144, 6144])
        self.assertEqual([c['think'] for c in self.calls], [True, False])
        self.assertEqual(self.closed, 2)

    async def test_fixed_budget_stops_with_the_reason(self):
        plan = {'options': {'num_predict': 6144, 'num_ctx': 16384},
                'think': True}
        with self.assertRaises(Incomplete) as caught:
            await self.S.complete(None, 'qwen', [], stage='specialist',
                                  request=Policy(), resolved_plan=plan)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.closed, 1)
        self.assertEqual(classify_delegate_failure(caught.exception)[0],
                         'repeating')


if __name__ == '__main__':
    unittest.main()
