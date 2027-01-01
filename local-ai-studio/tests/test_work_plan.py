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

    def test_written_facts_are_not_cut(self):
        # 前は300字で黙って切り、結論に要る条件だけが消えていた（§107）。
        self.m.CONFIG.update(max_context=32768,
                             model_context_limits={'qwen': 32768})
        self.stub(lambda name, args: {'log': str(args['limit']) + '漢' * 7000}
                  if name == 'git_log' else None)
        fact = 'あ' * 900 + '条件はcanWriteだけ'
        self.written = json.dumps(steps(('履歴を読む', 'done', fact)),
                                  ensure_ascii=False)
        self.plan(*[('git_log', {'limit': n}) for n in range(1, 9)])
        self.assertIn('条件はcanWriteだけ', self.system())

    def test_a_too_long_plan_is_refused_with_the_reason(self):
        self.plan((TOOL, steps(('読む', 'done', '字' * 1200))),
                  (TOOL, steps(('読む', 'done', '字' * 400))))
        self.assertIn('長すぎます', self.results()[0])
        self.assertEqual(json.loads(self.results()[1])['revision'], 1)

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


def read(name, *lines, start=1):
    """読取の結果。本文の各行に番号が付いている。"""
    text = ''.join('%d│%s\n' % (n, t) for n, t in enumerate(lines, start))
    return [{'role': 'assistant', 'tool_calls': [{}]},
            {'role': 'tool', 'content': json.dumps(
                {'file': name, 'text': text}, ensure_ascii=False)}]


class KeptLinesTest(unittest.TestCase):
    """文脈が一杯のとき、モデルの言葉でなく原文の行を残す（§120）。"""

    def keep(self, messages, *ranges):
        return work_plan.excerpts(messages, [
            {'file': name, 'lines': list(range(first, last + 1))}
            for name, first, last in ranges])

    def test_chosen_lines_stay_as_they_were_written(self):
        messages = read('a.php', '@if ($canWrite)', '<a>記録</a>', '@endif',
                        '<p>', start=168)
        self.assertEqual(self.keep(messages, ('a.php', 168, 170)),
                         '■ a.php\n168│@if ($canWrite)\n'
                         '169│<a>記録</a>\n170│@endif')

    def test_lines_that_were_never_read_are_not_made_up(self):
        messages = read('a.php', 'x')
        self.assertEqual(self.keep(messages, ('b.php', 1, 9),
                                   ('a.php', 5, 9)), '')
        for broken in (None, 'x', [None], [{'file': 'a.php'}],
                       [{'file': [], 'lines': [1]}],
                       [{'file': 'a.php', 'lines': [None, '1', True]}]):
            self.assertEqual(work_plan.excerpts(messages, broken), '')

    def test_ssh_reads_can_be_kept_too(self):
        messages = [{'role': 'tool', 'content': json.dumps({'data': data})}
                    for data in (
                        {'path': 'p.md', 'content': '3│page\n'},
                        {'files': [{'path': 'f.md', 'content': '1│file\n'}]},
                        {'matches': [{'path': 'm.md', 'line': 7,
                                      'excerpt': 'hit'}]})]
        kept = self.keep(messages, ('p.md', 1, 9), ('f.md', 1, 9),
                         ('m.md', 1, 9))
        for line in ('3│page', '1│file', '7│hit'):
            self.assertIn(line, kept)

    def test_kept_lines_survive_the_next_cut(self):
        messages = read('a.php', '条件', *['長い本文' * 9] * 40) + read('b', 'y')
        work_plan.drop_written(messages, self.keep(messages, ('a.php', 1, 1)))
        self.assertEqual(messages[1]['content'], OMITTED)
        self.assertIn('1│条件', messages[2]['content'])
        messages += read('c', 'z')
        kept = self.keep(messages, ('b', 1, 1))  # 前の行は挙げなくても残る
        work_plan.drop_written(messages, kept)
        shown = [m['content'] for m in messages if m['role'] == 'user']
        self.assertEqual(len(shown), 1)
        self.assertIn('1│条件', shown[0])
        self.assertIn('1│y', shown[0])

    def test_the_conditions_around_a_line_come_with_it(self):
        messages = read(
            'a.php', '<table>', '  @if ($canWrite)', '    <td>', '',
            '      <a>記録</a>', '    </td>', '  @endif')
        self.assertEqual(self.keep(messages, ('a.php', 5, 5)),
                         '■ a.php\n1│<table>\n2│  @if ($canWrite)\n'
                         '3│    <td>\n5│      <a>記録</a>')
        messages = read('b.py', 'x = 1', 'def f(a):', '    if a:',
                        '        stop()', '    else:', '        return 2')
        self.assertEqual(self.keep(messages, ('b.py', 6, 6)),
                         '■ b.py\n2│def f(a):\n3│    if a:\n5│    else:\n'
                         '6│        return 2')

    def test_the_other_candidates_of_a_chosen_value_come_with_it(self):
        messages = read('a.py', '# 本番で使うのは段 C。', 'STAGE_A = 1',
                        '# A の説明', 'STAGE_B = 25', 'STAGE_C = 31',
                        'OTHER_NAME = 4')
        self.assertEqual(
            self.keep(messages, ('a.py', 1, 2)),
            '■ a.py\n1│# 本番で使うのは段 C。\n2│STAGE_A = 1\n'
            '4│STAGE_B = 25\n5│STAGE_C = 31')
        # 値だけが違う行は、どの環境の値かが分かる見出しごと残す。
        messages = read('b.yml', 'prod:', '  port: 80', 'dev:', '  port: 81',
                        '  host: x')
        self.assertEqual(self.keep(messages, ('b.yml', 2, 2)),
                         '■ b.yml\n1│prod:\n2│  port: 80\n3│dev:\n'
                         '4│  port: 81')

    def test_long_lists_and_brackets_do_not_bring_the_rest(self):
        rows = ['%d番目の説明。' % n for n in range(20)]
        messages = read('a.md', *rows)
        self.assertEqual(self.keep(messages, ('a.md', 3, 3)).count('│'), 1)
        messages = read('a.js', '}', ');', ']', 'call(a)')
        self.assertEqual(self.keep(messages, ('a.js', 1, 1)).count('│'), 1)

    def test_chosen_lines_win_when_the_candidates_do_not_fit(self):
        messages = [m for name in 'abc' for m in read(
            name, *['%s_%s = "%s"' % (name, k, 'x' * 900) for k in 'pqr'])]
        kept = self.keep(messages, *[(name, 1, 1) for name in 'abc'])
        self.assertEqual(kept.count('│'), 3)
        self.assertNotIn('省いた', kept)

    def test_lines_with_the_words_of_the_question_are_never_dropped(self):
        question = {'role': 'user', 'content': '表に問い合わせ先も書いて。無いものは無いと'}
        messages = [question] + read(
            'a.py', 'X = 1', '# 問い合わせ先: 佐藤', '# 書いていないもの',
        ) + read('b.py', *['# 問い合わせ先 %d番' % n for n in range(9)])
        messages.append({'role': 'user', 'content': work_plan.ASK})
        self.assertEqual(self.keep(messages, ('a.py', 1, 1)),
                         '■ a.py\n1│X = 1\n2│# 問い合わせ先: 佐藤')
        self.assertEqual(work_plan.excerpts(messages, None),
                         '■ a.py\n2│# 問い合わせ先: 佐藤')

    def test_search_hits_with_the_words_are_left_to_the_model(self):
        messages = [{'role': 'user', 'content': '問い合わせ先は？'},
                    {'role': 'tool', 'content': json.dumps({'matches': [
                        {'path': 'a.py', 'line': 3,
                         'excerpt': '問い合わせ先'}]})}]
        self.assertEqual(work_plan.excerpts(messages, []), '')
        self.assertIn('3│', self.keep(messages, ('a.py', 3, 3)))

    def test_short_results_stay_after_writing_down(self):
        messages = read('files', 'a.py b.py') + read(
            'a.py', *['長い本文' * 20] * 60) + read('b.py', 'y')
        work_plan.drop_written(messages, '')
        shown = [m['content'] for m in messages if m['role'] == 'tool']
        self.assertIn('a.py b.py', shown[0])
        self.assertEqual(shown[1], OMITTED)

    def test_the_oldest_file_goes_first_when_it_is_too_much(self):
        messages = [m for name in 'abc'
                    for m in read(name, *['x' * 900] * 4)]
        kept = self.keep(messages, ('a', 1, 4), ('b', 1, 4), ('c', 1, 4))
        self.assertNotIn('■ a', kept)
        self.assertEqual(kept.count('│'), 8)
        self.assertIn('省いた分がある: a。', kept)
        kept = self.keep(read('d', *['x' * 900] * 20), ('d', 1, 20))
        self.assertIn('■ d\n1│', kept)
        self.assertIn('省いた分がある: d。', kept)
        self.assertLess(len(kept), work_plan.KEPT_CHARS + 200)

    def test_nothing_is_asked_when_it_would_free_nothing(self):
        listed = read('files', 'a.py b.py')
        self.assertIsNone(work_plan.to_write_down(listed + read('b', 'y')))
        long = read('a', *['長い本文' * 20] * 60)
        self.assertIsNone(work_plan.to_write_down(long))  # まだ読んでいない
        asked = work_plan.to_write_down(long + read('b', 'y'))
        self.assertEqual(asked[:-1], long)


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
