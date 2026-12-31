# -*- coding: utf-8 -*-
"""会話の長さを実際の値で数え、載っている大きさを使い続ける（§122）。"""
import asyncio
import unittest
from types import SimpleNamespace

from studio.ollama_servers import OllamaServers
from studio.token_count import KEEP, TokenCounts
from tests.test_chat_tool_loop import DONE, RepeatedReadChatTest as _Loop


def estimate(messages, tools):
    return {'messages': sum(len(m['content']) for m in messages),
            'tools': 50 if tools else 0, 'schema': 0, 'images': 0}


def talk(*texts):
    return [{'role': 'user', 'content': t} for t in texts]


class TokenCountTest(unittest.TestCase):
    def setUp(self):
        self.counts = TokenCounts()
        self.tools = [{'name': 'a'}]
        self.first = talk('x' * 1000)

    def cost(self, messages, tools=None, model='qwen'):
        return sum(self.counts.cost(
            model, messages, tools or self.tools, estimate).values())

    def test_only_the_added_part_is_estimated(self):
        self.assertEqual(self.cost(self.first), 1050)
        self.counts.remember('qwen', self.first, self.tools, 700, 1050)
        self.assertEqual(self.cost(self.first), 700)
        self.assertEqual(self.cost(self.first + talk('y' * 30)), 730)

    def test_other_conversations_are_fully_estimated(self):
        self.counts.remember('qwen', self.first, self.tools, 700, 1050)
        # 途中を書き換えた会話と、違うモデルに、数えた値を使わない。
        self.assertEqual(self.cost(talk('z' * 1000)), 1050)
        self.assertEqual(self.cost(self.first, model='gemma'), 1050)

    def test_changed_tools_are_never_underestimated(self):
        # 最後の回答では道具を外す。数えた値は使い、道具の分は引かない。
        self.counts.remember('qwen', self.first, self.tools, 700, 1050)
        self.assertEqual(sum(self.counts.cost(
            'qwen', self.first, None, estimate).values()), 700)
        self.assertEqual(self.cost(self.first, [{'name': 'b'}]), 750)

    def test_the_longest_known_part_is_used(self):
        self.counts.remember('qwen', self.first, self.tools, 700, 1050)
        second = self.first + talk('y' * 100)
        self.counts.remember('qwen', second, self.tools, 760, 1150)
        self.assertEqual(self.cost(second + talk('w' * 10)), 770)

    def test_partial_counts_are_not_used(self):
        # 新しく読んだ分だけの値を入力全体と取り違えると、文脈をあふれさせる。
        for wrong in (25, None, True, 0):
            self.counts.remember('qwen', self.first, self.tools, wrong, 1050)
        self.assertEqual(self.cost(self.first), 1050)
        self.counts.remember('qwen', self.first, self.tools, 700, 1050)
        longer = self.first + talk('y' * 100)
        self.counts.remember('qwen', longer, self.tools, 650, 1150)
        self.assertEqual(self.cost(longer), 800)

    def test_old_ones_are_forgotten(self):
        for n in range(KEEP + 1):
            self.counts.remember('qwen', talk('x' * 99 + str(n)), self.tools,
                                 90, 100)
        self.assertEqual(self.counts.find(
            'qwen', talk('x' * 99 + '0'), self.tools), (0, 0, True))


class LoadedContextTest(unittest.TestCase):
    def ask(self, reply):
        async def get(_url, timeout=None):
            if isinstance(reply, Exception):
                raise reply
            return SimpleNamespace(json=lambda: reply)
        return asyncio.run(OllamaServers({}).loaded_context(
            SimpleNamespace(get=get), 'qwen', 'q:1'))

    def test_size_of_the_loaded_model(self):
        self.assertEqual(self.ask({'models': [
            {'name': 'q:1', 'context_length': 24576}]}), 24576)

    def test_unknown_is_none(self):
        for reply in ({'models': []}, {}, {'models': [{'name': 'q:1'}]},
                      {'models': [{'name': 'other', 'context_length': 1}]},
                      ValueError('no json')):
            self.assertIsNone(self.ask(reply))



class CountedChatTest(_Loop):
    """実アプリのチャット経路。モデルの応答だけを模擬する。"""

    def read_a_lot(self, count_of=None, loaded=None):
        self.m.CONFIG.update(max_context=32768,
                             model_context_limits={'qwen': 32768})
        self.stub(lambda name, args: {'log': str(args['limit']) + '漢' * 5000}
                  if name == 'git_log' else None)

        async def size(*_args):
            return loaded
        self.m.S.SERVERS.loaded_context = size

        def script(n, messages):
            done = dict(DONE)
            if count_of:
                done['prompt_eval_count'] = count_of(messages)
            if 'format' in self.calls[-1][1]:
                return self.text_frames('まとめられません')
            if n <= 5:
                return [self.tool_frame('git_log', {'limit': n}), done]
            return [{'message': {'content': '終わり'}}, done]
        self.install_infer(script)
        return self.chat(effort='none')[1]

    def written_down(self):
        return any('format' in extra for _, extra in self.calls)

    def test_nothing_is_dropped_while_it_still_fits(self):
        # 実際の数は見積もりの約7割。入るのに捨てると、読んだ事実が消える。
        self.read_a_lot()
        self.assertTrue(self.written_down())
        self.calls.clear()
        self.read_a_lot(lambda messages: int(0.7 * sum(
            len(m.get('content') or '') for m in messages)) + 3000)
        self.assertFalse(self.written_down())
        self.assertEqual(sum('漢' * 5000 in r for r in self.results()), 5)

    def sizes(self):
        return [extra['options']['num_ctx'] for _, extra in self.calls]

    def test_the_loaded_size_is_kept(self):
        self.read_a_lot(loaded=32768)
        self.assertEqual(set(self.sizes()), {32768})

    def test_a_loaded_size_that_is_too_small_or_too_big_is_not_kept(self):
        self.read_a_lot(loaded=1024)
        self.assertGreater(min(self.sizes()), 1024)
        self.calls.clear()
        self.read_a_lot(loaded=131072)  # 上限を超える大きさ
        self.assertLessEqual(max(self.sizes()), 32768)


# 取り込んだ基底クラスを、このファイルのテストとして数えない。
del _Loop

if __name__ == '__main__':
    unittest.main()
