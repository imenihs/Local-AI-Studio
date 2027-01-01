"""IDE の会話で、前回と同じ先頭を保つ（設計 §127）。"""
import unittest
from contextlib import closing

from studio.ide_notes import PinnedNotes
from tests.test_web_sources import AppCopyCase

FACT = 'ログインの仕様: セッションの有効時間は45分。切れたらログイン画面へ戻す。'
CALL = {'role': 'assistant', 'content': None, 'tool_calls': [
    {'id': '1', 'type': 'function',
     'function': {'name': 'read_file', 'arguments': '{"path":"a.py"}'}}]}


class SamePrefix(AppCopyCase):
    def setUp(self):
        super().setUp()
        self.id = self.c.post('/api/chats', json={}).json()['id']
        self.say('user', FACT)
        self.talk = [{'role': 'system', 'content': 'editor'}]

    def say(self, role, text):
        with closing(self.m.db()) as c:
            c.execute('INSERT INTO messages(chat_id,role,content) VALUES(?,?,?)',
                      (self.id, role, text))
            c.commit()

    def send(self, *messages, **extra):
        self.talk += messages
        payload, _ = self.m.ide_payload(self.id, {
            'model': 'qwen', 'messages': self.talk, 'max_tokens': 1024, **extra})
        return payload

    def test_earlier_messages_never_change(self):
        ask = lambda text: {'role': 'user', 'content': text}
        sent = []
        for step in ([ask('セッションの有効時間は？')],
                     [CALL, {'role': 'tool', 'tool_call_id': '1', 'content': 'x = 1'}],
                     [{'role': 'assistant', 'content': '45分'}, ask('OK')],
                     [{'role': 'assistant', 'content': 'はい'}, ask('ログインの仕様は？')]):
            sent.append(self.send(*step)['_native'])
            # 会話の途中で資料が増えても、前に渡した分は変えない。
            self.say('user', 'ログインの仕様: 共有キーは12文字以上。')
        for before, after in zip(sent, sent[1:]):
            self.assertEqual(after[:len(before)], before)
        self.assertIn('45分。', sent[0][-1]['content'])
        self.assertTrue(sent[0][-1]['content'].endswith('セッションの有効時間は？'))
        self.assertEqual(sent[2][-1]['content'], 'OK')
        self.assertIn('12文字', sent[3][-1]['content'])

    def test_asking_again_uses_the_new_material(self):
        ask = {'role': 'user', 'content': 'ログインの仕様は？'}
        self.assertNotIn('12文字', self.send(ask)['_native'][-1]['content'])
        self.say('user', 'ログインの仕様: 共有キーは12文字以上。')
        self.talk = self.talk[:1]
        self.assertIn('12文字', self.send(ask)['_native'][-1]['content'])

    def test_recorded_conversation_is_not_repeated(self):
        self.c.put(f'/api/chats/{self.id}/ide', json={'record': True})
        first = 'ログインの仕様をもとに直して'
        self.send({'role': 'user', 'content': first})
        self.say('user', first)
        self.say('assistant', 'ログインの仕様どおりに直した。')
        last = self.send({'role': 'assistant', 'content': 'ログインの仕様どおりに直した。'},
                         {'role': 'user', 'content': 'ログインの仕様は？'})
        note = last['_native'][-1]['content']
        self.assertIn('45分。', note)
        self.assertNotIn('直した', note)

    def test_only_the_question_is_recorded(self):
        payload = self.send({'role': 'user', 'content': 'セッションの有効時間は？'})
        self.assertEqual(payload['messages'][-1]['content'], 'セッションの有効時間は？')

    def test_old_notes_go_first_when_full(self):
        big = '# 在庫\n' + 'value = stock + 1\n' * 200
        self.send({'role': 'user', 'content': 'ログインの仕様は？' + big},
                  {'role': 'assistant', 'content': '45分'})
        self.talk.append({'role': 'user', 'content': 'セッションの仕様は？'})
        full = self.send()
        need = full['_plan']['input_estimate']
        plan = self.m.policy_for

        def tight(alias, messages, *args, **kwargs):
            out = plan(alias, messages, *args, **kwargs)
            if out['input_estimate'] >= need:
                raise ValueError('full')
            return out
        self.m.policy_for = tight
        self.addCleanup(setattr, self.m, 'policy_for', plan)
        users = [m['content'] for m in self.send()['_native'] if m['role'] == 'user']
        self.assertNotIn('参考情報', users[0])
        self.assertIn('参考情報', users[1])


class Remember(unittest.TestCase):
    def test_keeps_a_bounded_number(self):
        pinned = PinnedNotes(keep=3)
        for i in range(10):
            pinned.notes('c', [{'role': 'user', 'content': str(i)}], lambda t, f: t)
        self.assertEqual(len(pinned._notes), 3)


if __name__ == '__main__':
    unittest.main()
