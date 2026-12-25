# -*- coding: utf-8 -*-
"""チャットの作業計画（自律作業設計 §2.1・§107、設計ID B-01）。

実アプリのチャット経路を使い、モデルの応答だけを模擬する。
"""
import json
import unittest

from studio import work_plan
from studio.chat_tool_loop import OMITTED
from tests.test_chat_tool_loop import DONE, RepeatedReadChatTest as _Loop

TOOL = work_plan.NAME


def steps(*rows):
    return {'steps': [dict(zip(('title', 'state', 'result'), r))
                      for r in rows]}


FIRST = steps(('入口を探す', 'doing'), ('数を確かめる', 'todo'))
SECOND = steps(('入口を探す', 'done', '入口は3つ。合言葉はみかん'),
               ('数を確かめる', 'doing'))


class WorkPlanTest(_Loop):
    def answer(self, *frames, chat_id=None):
        """frames を順に返すモデルで、1回だけ送る。"""
        self.calls.clear()
        self.install_infer(lambda n, _m: frames[n - 1])
        if chat_id is None:
            return self.chat()[0]
        reply = self.c.post('/api/chat', json={
            'chat_id': chat_id, 'text': '続けて', 'mode': 'qwen',
            'reasoning_effort': 'none'})
        self.assertEqual(reply.status_code, 200, reply.text)
        return chat_id

    def planned(self, args):
        return self.answer([self.tool_frame(TOOL, args), DONE],
                           self.text_frames('途中です'))

    def shown(self, events):
        return [e['plan'] for e in events if e['type'] == 'plan']

    def system(self):
        """最後の推論に渡した、結果以外の文。"""
        return '\n'.join(m['content'] for m in self.calls[-1][0]
                         if m['role'] in ('system', 'user'))

    def test_every_version_is_shown_and_the_last_one_is_kept(self):
        events = self.plan((TOOL, FIRST), (TOOL, SECOND), (TOOL, SECOND))
        self.assertEqual([p['revision'] for p in self.shown(events)],
                         [1, 2, 2])
        self.assertEqual(json.loads(self.results()[1]),
                         {'revision': 2, 'remaining': 1})
        # モデルの申告なので、実行の記録には入れない。
        self.assertNotIn(TOOL, ''.join(
            e.get('text', '') for e in events if e['type'] == 'token'))

    def test_the_plan_survives_when_old_results_are_dropped(self):
        self.m.CONFIG.update(max_context=32768,
                             model_context_limits={'qwen': 32768})
        self.stub(lambda name, args: {'log': str(args['limit']) + '漢' * 7000}
                  if name == 'git_log' else None)
        self.plan((TOOL, FIRST), (TOOL, SECOND), *[
            ('git_log', {'limit': n}) for n in range(1, 9)])
        self.assertIn('合言葉はみかん', self.system())
        self.assertIn('証拠ではない', self.system())

    def test_what_was_read_is_written_down_before_it_is_dropped(self):
        self.m.CONFIG.update(max_context=32768,
                             model_context_limits={'qwen': 32768})
        self.stub(lambda name, args: {'log': str(args['limit']) + '漢' * 7000}
                  if name == 'git_log' else None)
        # 全部「済み」でも、回答に使う事実なので渡し続ける。
        self.written = json.dumps(steps(
            ('履歴を読む', 'done', '合言葉はみかん')), ensure_ascii=False)
        events = self.plan(*[('git_log', {'limit': n}) for n in range(1, 9)])
        asked = [m for m, extra in self.calls if 'format' in extra]
        self.assertTrue(asked)
        # 計画は1つだけ。書き留めるたびに増やさない。
        self.assertEqual(self.system().count('<<作業計画>>'), 1)
        self.assertIn('この後消える', asked[0][-1]['content'])
        self.assertIn('合言葉はみかん', self.system())
        self.assertTrue(self.shown(events))
        # まだ読ませていない最後の結果は、書き留めの対象にも消す対象にもしない。
        self.assertIn('8漢漢', self.results()[-1])
        # 書き留めは、読んだ結果の代わりではない（T-17）。何をどの条件で読んだか
        # と、同じ操作で読み直せることは、会話に残す。
        self.assertIn(OMITTED, self.results()[0])
        asked_for = [call['function']['arguments']
                     for m in self.calls[-1][0]
                     for call in m.get('tool_calls') or ()]
        self.assertEqual([a['limit'] if isinstance(a, dict)
                          else json.loads(a)['limit'] for a in asked_for],
                         list(range(1, 9)))
        self.assertFalse(any('省略しながら' in e.get('text', '')
                             for e in events))

    def test_an_open_plan_is_given_to_the_next_answer_of_the_same_chat(self):
        chat_id = self.planned(SECOND)
        self.answer(self.text_frames('続きです'), chat_id=chat_id)
        self.assertIn('合言葉はみかん', self.system())
        self.answer(self.text_frames('別の話です'))
        self.assertNotIn('合言葉はみかん', self.system())

    def offered(self):
        """最後の推論に渡した道具の名前。"""
        return [t['function']['name'] for t in self.calls[-1][1]['tools']]

    def test_the_tool_is_offered_only_while_a_plan_is_open(self):
        chat_id = self.answer(self.text_frames('はい'))
        self.assertNotIn(TOOL, self.offered())
        self.m.S.plans.save(chat_id, SECOND, 'qwen')
        self.answer(self.text_frames('続けます'), chat_id=chat_id)
        self.assertIn(TOOL, self.offered())
        self.m.S.plans.save(chat_id, steps(('終わり', 'done')), 'qwen')
        self.answer(self.text_frames('終わり'), chat_id=chat_id)
        self.assertNotIn(TOOL, self.offered())

    def test_bad_plans_come_back_with_the_reason(self):
        self.plan((TOOL, {'steps': []}), (TOOL, steps(('', 'todo'))),
                  (TOOL, steps(('x', 'finished'))),
                  (TOOL, steps(*[('x', 'todo')] * 21)))
        for text in self.results():
            self.assertIn('error', json.loads(text))

    def test_only_the_owner_reads_and_clears_it(self):
        chat_id = self.planned(FIRST)
        url = '/api/chats/%s/plan' % chat_id
        self.assertEqual(len(self.c.get(url).json()['plan']['steps']), 2)
        self.assertEqual(self.c.get('/api/chats/none/plan').status_code,
                         404)
        self.assertEqual(self.c.delete(url).status_code, 200)
        self.assertIsNone(self.c.get(url).json()['plan'])
        self.assertEqual(self.c.delete(url).status_code, 404)

    def test_deleting_the_chat_deletes_the_plan(self):
        chat_id = self.planned(FIRST)
        self.assertEqual(
            self.c.delete('/api/chats/' + chat_id).status_code, 200)
        self.assertIsNone(self.m.S.plans.get(chat_id))


class PinTest(unittest.TestCase):
    def test_the_old_version_is_replaced_not_added(self):
        messages = [{'role': 'system', 'content': 'もと'}]
        work_plan.pin(messages, '一版')
        work_plan.pin(messages, '二版')
        self.assertNotIn('一版', messages[0]['content'])
        work_plan.place(messages, '三版')
        work_plan.place(messages, '四版')
        text = json.dumps(messages, ensure_ascii=False)
        self.assertIn('四版', text)
        self.assertEqual(text.count('版'), 1)
        work_plan.pin(messages, '')
        self.assertEqual(messages, [{'role': 'system', 'content': 'もと'}])

    def test_a_finished_plan_is_not_given_again(self):
        self.assertEqual(work_plan.describe({
            'revision': 1, 'open': False, 'steps': []}), '')


# 親クラスの試験は test_chat_tool_loop で実行済み。二重に走らせない。
for _name in dir(_Loop):
    if _name.startswith('test_') and _name not in vars(WorkPlanTest):
        setattr(WorkPlanTest, _name, None)
del _Loop

if __name__ == '__main__':
    unittest.main()
