# -*- coding: utf-8 -*-
"""編集する場所が1つに決まらないときの説明（実行能力設計 §97、設計ID H-01・H-02）。

直し方まで返ることと、中身を読めない相手や記録に、中身が出ないことを確かめる。
"""
import json
import unittest
from contextlib import closing
from unittest.mock import AsyncMock, patch

from studio.delegation import apply_edits
from studio.edit_mismatch import EditMismatch
from tests import test_candidate_check as check_test

SOURCE = ('def total(prices, rate):\n'
          '    """税込みの合計。1円未満は切り捨てる。"""\n'
          '    return sum(prices) + rate\n')


def failure(text, *olds, name='price.py'):
    """当てられない編集の例外を返す。new は、当たったことが分かる文字。"""
    try:
        apply_edits(text, [{'old': o, 'new': '<%d>' % i}
                           for i, o in enumerate(olds)], name=name)
    except EditMismatch as e:
        return e
    raise AssertionError('編集が当たった')


class ExplanationTest(unittest.TestCase):
    def test_retyped_character_is_pointed_out(self):
        # 実際のモデルが繰り返した失敗。「1円」を「1 円」と書き写していた。
        text = failure(SOURCE, SOURCE.replace('1円', '1 円')).explain(True)
        self.assertIn('price.py の edits[0]', text)
        self.assertIn('1 円未満', text)
        self.assertIn('1〜3行目', text)
        self.assertIn('その行を外し', text)
        self.assertLess(text.index('違う所'), text.index('今の中身: '))

    def test_invisible_characters_are_made_visible(self):
        for actual, given, seen in (
                ('def f():\n\treturn 1\n', 'def f():\n    return 1', '\\t'),
                ('a = "名前\u3000一覧"\n', 'a = "名前 一覧"', '\\u3000'),
                ('call(\u200bvalue)\n', 'call(value)', '\\u200b')):
            with self.subTest(seen=seen):
                self.assertIn(seen, failure(actual, given).explain(True))

    def test_each_cause_gets_its_own_advice(self):
        many = failure('a=1\nb\na=1\n', 'a=1').explain(True)
        self.assertIn('2か所: 1・3行目', many)
        after = failure(SOURCE, 'sum(prices)', 'sum(prices) + rate')
        self.assertIn('edits[1]', str(after))
        self.assertIn('前の edits', str(after))
        nothing = failure(SOURCE, 'class Other(Base): pass').explain(True)
        self.assertIn('読み直して', nothing)
        self.assertNotIn('sum(prices)', nothing)

    def test_the_difference_is_found_deep_in_long_text(self):
        lines = ['value_%d = compute(%d)' % (i, i * 7) for i in range(4000)]
        given = '\n'.join(lines[3000:3080]).replace(
            'value_3070 =', 'value_3070=')
        text = failure('\n'.join(lines), given).explain(True)
        self.assertIn('value_3070 =', text)
        self.assertLess(len(text), 1000)
        one = 'a=1;' * 40000 + 'foo(bar,baz);' + 'c=2;' * 5000
        text = failure(one, 'foo(bar, baz)').explain(True)
        self.assertIn('foo(bar,baz)', text)
        self.assertLess(len(text), 1000)

    def test_contents_stay_out_of_the_plain_message(self):
        error = failure(SOURCE, SOURCE.replace('1円', '1 円'))
        for text in (str(error), error.explain(False)):
            self.assertNotIn('合計', text)
            self.assertNotIn('行目', text)
        secret = 'sk-' + 'a1B2' * 10
        text = failure('api_key = "%s"\n' % secret,
                       'api_key  = "%s' % secret[:9]).explain(True)
        self.assertNotIn(secret, text)

    def test_a_near_place_is_never_edited(self):
        with self.assertRaises(EditMismatch):
            apply_edits('a = 1\n', [{'old': 'a  = 1', 'new': 'a = 2'}])

    def test_newline_style_of_the_edit_does_not_matter(self):
        self.assertEqual(apply_edits('a\nb\nc\n', [
            {'old': 'a\r\nb', 'new': 'x\r\ny'}]), 'x\ny\nc\n')
        # そろえた後も、1か所に決まらなければ当てない。
        with self.assertRaises(EditMismatch):
            apply_edits('a\nb\na\nb\n', [{'old': 'a\r\nb', 'new': 'x'}])


class EntryTest(check_test.CandidateBase):
    """MCP・チャット・画面から、本物の受付で断らせる。"""

    BAD = 'def value( ):\n    return 1'
    SEEN = 'だが実際は'

    def request(self, old=None, **kw):
        return {'goal': '直す', 'files': ['sample.py'], 'patches': {
            'sample.py': {'edits': [{'old': old or self.BAD,
                                     'new': 'x = 1'}]}}, **kw}

    def replies(self, **kw):
        body = self.request(**kw)
        failed, by_mcp = self.mcp('submit_supervisor_patch', **body)
        self.assertTrue(failed)
        by_chat = self.jobs.chat_agent.execute(
            check_test.Scope('shared'), 'submit_candidate_patch', body,
            {'chat_id': 'c', 'turn_id': 't', 'user_text': '直して'})
        page = self.c.post('/api/v1/dev/jobs', json={
            **body, 'mode': 'deterministic_patch'})
        self.assertEqual(page.status_code, 400, page.text)
        return {'mcp': by_mcp['error'], 'chat': by_chat['error'],
                'page': json.loads(page.text)['detail']}

    def expect(self, shown, **kw):
        for entry, text in self.replies(**kw).items():
            with self.subTest(entry=entry):
                self.assertIn('sample.py の edits[0]', text)
                (self.assertIn if shown else self.assertNotIn)(
                    self.SEEN, text)
                (self.assertIn if shown else self.assertNotIn)(
                    'def value():', text)

    def test_every_entry_explains_the_difference(self):
        self.expect(True)

    def test_contents_are_hidden_without_the_read_switch(self):
        self.dev['allow_source_read'] = False
        self.expect(False)

    def test_contents_are_hidden_when_reading_is_denied_or_confirmed(self):
        for rule in (False, 'confirm'):
            self.dev['capability_resource_operations'] = {
                'workspace:self': {'source.read': rule}}
            with self.subTest(rule=rule):
                self.expect(False)
        # 説明のためだけに、承認要求を作らない。
        with closing(self.jobs.db()) as c:
            self.assertEqual(c.execute(
                'SELECT count(*) FROM approval_requests').fetchone()[0], 0)

    def test_inherited_contents_follow_the_candidate_rule(self):
        parent = self.candidate()['id']
        near = {'old': 'def value( ):\n    return 2',
                'parent_job_id': parent}
        for text in self.replies(**near).values():
            self.assertIn('return 2', text)
        self.dev['capability_resource_operations'] = {
            'workspace:self': {'candidate.read': False}}
        self.expect(False, **near)

    def test_crlf_file_is_edited_without_breaking_newlines(self):
        self.live.write_bytes(b'def value():\r\n    return 1\r\n')
        failed, row = self.mcp('submit_supervisor_patch', **{
            **self.request(), 'verification_level': 'none', 'patches': {
                'sample.py': {'edits': [{
                    'old': 'def value():\r\n    return 1',
                    'new': 'def value():\r\n    a = 2\r\n    return a'}]}}})
        self.assertFalse(failed, row)
        done = self.wait('jobs/' + row['id'], timeout=60)
        self.assertEqual(done['status'], 'needs_review', done)
        made = (self.base / '.localai-work' / row['id'] / 'candidate'
                / 'sample.py').read_bytes()
        self.assertEqual(
            made, b'def value():\r\n    a = 2\r\n    return a\r\n')

    def test_local_model_is_told_and_the_record_is_not(self):
        prompts = []

        async def ask(role, prompt):
            if role != 'code':
                return 'plan'
            prompts.append(prompt)
            return json.dumps({'edits': [{'old': self.BAD, 'new': 'x'}]})
        self.jobs.ask = ask
        with patch('studio.jobs.run_regressions',
                   new=AsyncMock(return_value={'status': 'pass'})):
            row = self.wait('jobs/' + self.post('jobs', {
                'goal': '直す', 'files': ['sample.py'],
                'mode': 'auto'})['id'], timeout=60)
        self.assertEqual(row['status'], 'failed', row)
        self.assertGreater(len(prompts), 1)
        self.assertNotIn(self.SEEN, prompts[0])
        self.assertIn(self.SEEN, prompts[1])
        kept = json.dumps([row, self.get('jobs/%s/events' % row['id'])],
                          ensure_ascii=False)
        self.assertIn('sample.py の edits[0]', kept)
        self.assertNotIn(self.SEEN, kept)


if __name__ == '__main__':
    unittest.main()
