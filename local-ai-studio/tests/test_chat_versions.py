# -*- coding: utf-8 -*-
"""送った質問を直したときの、直す前のやり取りの扱い（§119）。"""
import json
import unittest
from contextlib import closing

from tests.test_web_sources import AppCopyCase


class VersionsTest(AppCopyCase):
    def setUp(self):
        super().setUp()

        async def none(_text):
            return []
        self.m.web_sources_for = none
        self.answer = '答え'

        async def infer(h, model, messages, stream=False, **extra):
            self.seen.append(messages)
            if self.answer is None:
                raise RuntimeError('落ちた')
            yield {'message': {'content': self.answer}, 'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        self.m.infer = infer
        self.cid = self.c.post('/api/chats', json={}).json()['id']

    def ask(self, text, **more):
        reply = self.c.post('/api/chat', json={
            'chat_id': self.cid, 'text': text, 'mode': 'qwen',
            'reasoning_effort': 'none', **more})
        if reply.status_code != 200:
            return reply
        return [json.loads(x) for x in reply.text.splitlines() if x[:1] == '{']

    def page(self):
        return self.c.get(f'/api/chats/{self.cid}/messages').json()['messages']

    def said(self):
        return [m['content'] for m in self.page() if m['role'] == 'user']

    def db(self, sql, *args):
        with closing(self.m.S.db()) as c:
            rows = c.execute(sql, args).fetchall()
            c.commit()
        return [tuple(r) for r in rows]

    def choose(self, version, chat=None):
        return self.c.post(f'/api/chats/{chat or self.cid}/versions/{version}')

    def test_the_replaced_part_leaves_every_reader(self):
        self.ask('一番目');self.ask('かえる池の話')
        first, _, second, _ = self.page()
        events = self.ask('山の話', edit_message_id=second['id'])
        self.assertEqual(events[-1]['replaced'], second['id'])
        self.assertEqual(self.said(), ['一番目', '山の話'])
        # AIへ渡した文にも、検索にも、書き出しにも出ない。
        self.assertNotIn('かえる池', str(self.seen[-1]))
        self.assertIn('一番目', str(self.seen[-1]))
        self.assertEqual(self.c.get('/api/chats?q=かえる池').json(), [])
        self.assertNotIn('かえる池', self.c.get(
            f'/api/chats/{self.cid}/export').text)
        # ↑で出す文は、今の会話にあるものだけ。
        self.assertEqual(self.c.get('/api/chats/inputs?chat=' + self.cid)
                         .json(), {'inputs': ['山の話', '一番目'], 'more': False})
        mark = self.page()[2]['versions']
        self.assertEqual((mark['index'], mark['count'], mark['next']), (2, 2, None))
        self.assertNotIn('versions', self.page()[0])

    def test_nested_edits_come_back_where_they_were(self):
        self.ask('甲');self.ask('乙')
        self.ask('乙2', edit_message_id=self.page()[2]['id'])
        inner = self.page()[2]['versions']['previous']
        self.ask('甲2', edit_message_id=self.page()[0]['id'])
        self.assertEqual(self.said(), ['甲2'])
        # 外側が脇にある間は、内側へは切り替えられない。
        self.assertEqual(self.choose(inner).status_code, 404)
        outer = self.page()[0]['versions']['previous']
        self.assertEqual(self.choose(outer).json(), {'after': 0})
        self.assertEqual(self.said(), ['甲', '乙2'])
        self.assertEqual(self.choose(inner).status_code, 200)
        self.assertEqual(self.said(), ['甲', '乙'])
        self.ask('丙')
        self.assertEqual(self.said(), ['甲', '乙', '丙'])
        # 3回直すと、送った順に並ぶ。
        self.ask('乙3', edit_message_id=self.page()[2]['id'])
        self.assertEqual({k: v for k, v in self.page()[2]['versions'].items()
                          if k in ('index', 'count')}, {'index': 3, 'count': 3})
        count = self.db('SELECT count(*) FROM messages')[0][0]
        self.assertEqual(self.c.delete(f'/api/chats/{self.cid}').status_code, 200)
        self.assertGreater(count, 0)
        self.assertEqual(self.db('SELECT count(*) FROM messages'), [(0,)])
        self.assertEqual(self.db('SELECT count(*) FROM message_versions'), [(0,)])

    def test_a_failed_edit_changes_nothing(self):
        self.ask('一番目');self.ask('二番目')
        before = self.page()
        self.answer = None
        events = self.ask('直した', edit_message_id=before[2]['id'])
        self.assertEqual(events[-1]['type'], 'error')
        self.assertEqual(self.page(), before)
        self.assertEqual(self.db('SELECT count(*) FROM message_versions'), [(0,)])

    def plan(self):
        found = self.c.get(f'/api/chats/{self.cid}/plan').json()['plan']
        return found and [s['title'] for s in found['steps']]

    def write_plan(self, title, edited=None):
        return self.m.S.plans.save(self.cid, {'steps': [
            {'title': title, 'state': 'doing'}]}, edited=edited)

    def test_the_plan_moves_with_its_exchange(self):
        # 計画は、質問と回答が会話に入る前（回答の途中）に書かれる。
        self.write_plan('一番目の計画');self.ask('一番目')
        self.write_plan('直す前の計画');self.ask('直す前')
        second = self.page()[2]['id']
        found = []

        async def infer(h, model, messages, stream=False, **extra):
            from studio.chat_versions import editing
            found.append(self.m.S.plans.get(editing(self.cid)))
            self.write_plan('直した後の計画', second)
            yield {'message': {'content': '答え'}, 'done': False}
            yield {'done': True, 'done_reason': 'stop'}
        self.m.infer = infer
        self.ask('直した後', edit_message_id=second)
        self.assertEqual(found[0]['steps'][0]['title'], '一番目の計画')
        self.assertEqual(self.plan(), ['直した後の計画'])
        previous = self.page()[2]['versions']['previous']
        self.assertEqual(self.choose(previous).status_code, 200)
        self.assertEqual(self.plan(), ['直す前の計画'])
        self.assertEqual(self.choose(
            self.page()[2]['versions']['next']).status_code, 200)
        self.assertEqual(self.plan(), ['直した後の計画'])
        self.assertEqual(self.c.delete(f'/api/chats/{self.cid}').status_code,
                         200)
        self.assertEqual(self.db('SELECT chat_id FROM chat_plans'), [])

    def test_a_failed_edit_keeps_the_plan(self):
        self.write_plan('元の計画');self.ask('元の質問')
        first = self.page()[0]['id']
        self.answer = None
        self.ask('直した質問', edit_message_id=first)
        self.assertEqual(self.said(), ['元の質問'])
        self.assertEqual(self.plan(), ['元の計画'])

    def test_editing_withdraws_undecided_approvals(self):
        self.ask('Aをコミットして')
        first = self.page()[0]['id']
        withdrawn = []

        class Approvals:
            def withdraw(self, chat_id, reason):
                withdrawn.append((chat_id, reason))
        jobs = self.m.S.dev_jobs
        before, jobs.approvals = jobs.approvals, Approvals()
        self.addCleanup(setattr, jobs, 'approvals', before)
        self.ask('続き')
        self.assertEqual(withdrawn, [])
        self.ask('Bをコミットして', edit_message_id=first)
        self.assertEqual(withdrawn, [
            (self.cid, '質問を直したため取り下げました')])

    def test_only_a_question_of_this_chat_can_be_edited(self):
        self.ask('一番目')
        question, reply = self.page()
        other = self.c.post('/api/chats', json={}).json()['id']
        for ident in (reply['id'], 99999):
            self.assertEqual(self.ask('x', edit_message_id=ident).status_code, 404)
        mine, self.cid = self.cid, other
        self.assertEqual(self.ask('x', edit_message_id=question['id'])
                         .status_code, 404)
        self.cid = mine
        self.ask('直した', edit_message_id=question['id'])
        version = self.page()[0]['versions']['previous']
        self.assertEqual(self.choose(version, other).status_code, 404)

    def test_the_summary_goes_and_returns_with_its_part(self):
        self.ask('一番目');self.ask('二番目')
        last = self.page()
        self.db('INSERT INTO summaries VALUES (?,?,?,?)', self.cid,
                '二番目までの要約', last[3]['id'], 1)
        self.ask('直した', edit_message_id=last[2]['id'])
        self.assertNotIn('二番目までの要約', str(self.seen[-1]))
        self.assertEqual(self.db('SELECT * FROM summaries'), [])
        self.choose(self.page()[2]['versions']['previous'])
        self.assertEqual(self.db('SELECT content,through_id FROM summaries'),
                         [('二番目までの要約', last[3]['id'])])
        # 直した所より前までの要約は、そのまま使う。
        self.db('UPDATE summaries SET content=?,through_id=?', '一番目の要約',
                last[1]['id'])
        self.ask('また直した', edit_message_id=last[2]['id'])
        self.assertIn('一番目の要約', str(self.seen[-1]))
        self.assertEqual(self.db('SELECT content FROM summaries'),
                         [('一番目の要約',)])

    def test_operations_of_the_replaced_part_are_told(self):
        done = ('直した。\n\n【ツール実行記録】\n- read_file: ok\n'
                '- submit_candidate_patch: ok（ジョブID: ' + 'a' * 32
                + '、状態: running）')
        self.ask('直して')
        # 記録はサーバーが付ける。モデルが書いても落とされるので、直接入れる。
        self.db("UPDATE messages SET content=? WHERE role='assistant'", done)
        self.ask('別の直し方で', edit_message_id=self.page()[0]['id'])
        for _ in range(2):  # 直した回だけでなく、その後の質問でも伝える
            text = str(self.seen[-1])
            self.assertIn('取り消されていない', text)
            self.assertIn('a' * 32, text)
            self.assertNotIn('- read_file: ok', text)
            self.ask('続き')

    def test_no_switch_while_answering(self):
        self.ask('一番目')
        self.ask('直した', edit_message_id=self.page()[0]['id'])
        version = self.page()[0]['versions']['previous']
        locked = self.m.S.lock.locked
        self.m.S.lock.locked = lambda: True
        try:
            self.assertEqual(self.choose(version).status_code, 409)
        finally:
            self.m.S.lock.locked = locked
        self.assertEqual(self.said(), ['直した'])

    def test_past_inputs_are_only_my_own(self):
        store = self.m.S.user_store
        store.create_user('mine', 'mine-password', 'chat')
        self.ask('持ち主なしの質問')
        with closing(self.m.S.db()) as c:
            c.execute("UPDATE chats SET owner_id='someone'")
            c.commit()
        self.c.headers.pop('Authorization')
        self.c.post('/api/auth/login', json={
            'username': 'mine', 'password': 'mine-password'})
        self.assertEqual(self.c.get('/api/chats/inputs').json(),
                         {'inputs': [], 'more': False})


if __name__ == '__main__':
    unittest.main()
