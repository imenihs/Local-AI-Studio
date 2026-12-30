# -*- coding: utf-8 -*-
"""ツール実行記録を、モデルの発言と分けて渡す（§117）。"""
import unittest

from studio import chat_card_claim as card_claim
from studio.chat_records import MARK, NOT_DONE, RecordGuard, for_model
from studio.chat_tool_loop import make_room

ID = '0123456789abcdef' * 2


def said(text, record=''):
    return {'role': 'assistant',
            'content': text + ('\n\n%s\n%s' % (MARK, record) if record else '')}


def user(text):
    return {'role': 'user', 'content': text}


class RecordGuardTest(unittest.TestCase):
    def run_guard(self, chunks):
        guard = RecordGuard()
        return ''.join(guard.feed(c) for c in chunks) + guard.rest(), guard

    def test_only_the_record_is_dropped_however_it_is_split(self):
        text = 'できました。\n\n' + MARK + '\n- git_commit: ok'
        for size in (1, 2, 3, 7, len(text)):
            chunks = [text[i:i + size] for i in range(0, len(text), size)]
            shown, guard = self.run_guard(chunks)
            self.assertEqual(shown.strip(), 'できました。')
            self.assertTrue(guard.forged)

    def test_other_brackets_pass_through(self):
        text = '【注意】【ツールの説明】を読む。【ツール実行'
        shown, guard = self.run_guard(list(text))
        self.assertEqual(shown, text)
        self.assertFalse(guard.forged)


class HistoryTest(unittest.TestCase):
    def view(self, messages, **record):
        found = {'id': ID, 'tool': 'git_commit', 'status': 'executed',
                 'status_label': '実行した', 'summary': {
                     'workspace': 'self', 'operation': 'git_commit',
                     'paths': ['a.md'], 'message': 'メモ'}, **record}
        return for_model(messages, lambda i: found if i == ID else None)

    def test_an_approved_operation_comes_back_as_a_call(self):
        start = [{'role': 'system', 'content': 's'}, user('コミットして'),
                 said('カードで決めてください。',
                      '- git_commit: confirmation_required'
                      '（承認要求ID: %s）' % ID), user('次')]
        shown, note = self.view(start)
        self.assertEqual([m['role'] for m in shown], [
            'system', 'user', 'assistant', 'tool', 'assistant', 'user'])
        self.assertEqual(shown[2]['tool_calls'][0]['function'], {
            'name': 'git_commit', 'arguments': {
                'workspace': 'self', 'paths': ['a.md'], 'message': 'メモ'}})
        self.assertIn('executed', shown[3]['content'])
        self.assertEqual(shown[4]['content'], 'カードで決めてください。')
        self.assertNotIn(MARK, str(shown))
        self.assertIn(ID, note)
        # 保存してある会話は変えない。
        self.assertIn(MARK, start[2]['content'])

    def test_a_call_that_cannot_be_rebuilt_is_left_out(self):
        history = [said('x', '- git_commit: ok（承認要求ID: %s）' % ID)]
        for record in ({'summary': {'workspace': 'self'}},
                       {'tool': 'unknown'}, {'summary': None}):
            shown, note = self.view(history, **record)
            self.assertEqual([m['content'] for m in shown], ['x'])
            self.assertIn(ID, note)
        other = [said('x', '- git_commit: ok（承認要求ID: %s）' % ('f' * 32))]
        self.assertEqual(len(self.view(other)[0]), 1)

    def test_false_words_are_not_given_back(self):
        shown, note = self.view([
            said('カードが出ました。\n\n' + card_claim.MISSING),
            said('カードが出ました。\n\n%s\n\nカードで決めてください。'
                 % card_claim.REDONE),
            said('頼みました。承認カードで決めてください。\n\n'
                 + card_claim.BY_RANGE)])
        self.assertEqual([m['content'] for m in shown],
                         [NOT_DONE, 'カードで決めてください。', '頼みました。'])
        self.assertEqual(note, '')

    def test_only_recent_records_are_given(self):
        shown, note = self.view([
            said('%d' % i, '- list_workspace_files: ok ' + 'x' * 900)
            for i in range(9)])
        self.assertEqual(len(shown), 9)
        self.assertLess(len(note), 3200)

    def test_making_room_keeps_the_question_between_calls(self):
        call = {'role': 'assistant', 'content': '', 'tool_calls': [{}]}
        result = {'role': 'tool', 'content': '短い'}
        messages = [dict(call), dict(result), said('前の回答'),
                    user('今の質問'), dict(call), dict(result)]
        self.assertTrue(make_room(messages))
        self.assertEqual([m['content'] for m in messages],
                         ['前の回答', '今の質問', '', '短い'])


if __name__ == '__main__':
    unittest.main()
