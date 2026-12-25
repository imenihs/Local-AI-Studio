# -*- coding: utf-8 -*-
"""行の範囲の指定と、続きの返し方（V-02）。

以前は、0行目からの指定も広すぎる指定も「Read at most 400 lines」で断って
いた。モデルは行数を減らしても通らず、同じ呼び出しを50回くり返した。
"""
import unittest

from studio.jobs.workspace import MAX_LINES, MAX_TEXT, line_range, take_lines
from tests import test_candidate_check as base


class LineRangeTest(unittest.TestCase):
    def test_zero_means_first_line(self):
        self.assertEqual(line_range(0, 100), (1, 100))
        self.assertEqual(line_range(1, 1), (1, 1))

    def test_reason_says_what_to_change(self):
        for start, end in ((-1, 10), (0, 0), (10, 9)):
            with self.assertRaises(ValueError) as caught:
                line_range(start, end)
            text = str(caught.exception)
            self.assertIn('1から', text)
            self.assertIn('start=%d, end=%d' % (start, end), text)
        for start, end in (('1', 10), (1, None), (True, 10), (1.0, 10)):
            with self.assertRaises(ValueError) as caught:
                line_range(start, end)
            self.assertIn('整数', str(caught.exception))

    def test_wide_range_returns_what_fits_and_where_to_continue(self):
        lines = ['x\n'] * (MAX_LINES * 2 + 5)
        text, end, more = take_lines(lines, 1, 999999)
        self.assertEqual((text.count('\n'), end, more),
                         (MAX_LINES, MAX_LINES, MAX_LINES + 1))
        # 続きをたどると、抜けも重なりも無く最後まで読める。
        got, start = 0, 1
        while start:
            text, end, start = take_lines(lines, start, 999999)
            got += text.count('\n')
        self.assertEqual((got, end), (len(lines), len(lines)))

    def test_text_limit_also_continues(self):
        lines = ['y' * 999 + '\n'] * 40
        text, end, more = take_lines(lines, 1, 40)
        self.assertLessEqual(len(text), MAX_TEXT)
        self.assertEqual((end, more), (24, 25))
        # 1行だけで上限を超えても、進めなくなるより、その行を渡す。
        long = ['z' * (MAX_TEXT + 10) + '\n', 'end\n']
        self.assertEqual(take_lines(long, 1, 2)[1:], (1, 2))

    def test_asked_range_that_fits_is_not_marked_as_cut(self):
        self.assertEqual(take_lines(['a\n', 'b\n', 'c\n'], 1, 2),
                         ('a\nb\n', 2, None))
        self.assertEqual(take_lines(['a\n'], 1, 400), ('a\n', 1, None))
        self.assertEqual(take_lines([], 1, 400), ('', 0, None))


class ReadToolsTest(base.CandidateBase):
    def test_every_entrance_accepts_the_same_ranges(self):
        body = ''.join('LINE_%d = 1\n' % i for i in range(1, 902))
        (self.base / 'long.py').write_text(body, encoding='utf-8')
        asked = {'workspace': 'self', 'file': 'long.py',
                 'start': 0, 'end': 10000}
        failed, mcp = self.mcp('read_workspace_source', **asked)
        self.assertFalse(failed, mcp)
        rest = self.c.post('/api/v1/dev/read-source', json=asked)
        self.assertEqual(rest.status_code, 200, rest.text)
        chat = self.jobs.chat_agent.execute(
            base.Scope('shared'), 'read_workspace_source', asked)
        for got in (mcp, rest.json(), chat.get('result', chat)):
            self.assertEqual(
                (got['start'], got['end'], got['total_lines'],
                 got['truncated'], got['next_start']),
                (1, 400, 901, True, 401), got)

    def test_candidate_read_continues(self):
        body = ''.join('LINE_%d = 1\n' % i for i in range(1, 902))
        (self.base / 'sample.py').write_text(body, encoding='utf-8')
        row = self.candidate(old='LINE_5 = 1', new='LINE_5 = 2')
        first = self.jobs.candidate_source(row['id'], 'sample.py', 0, 9999)
        self.assertEqual((first['start'], first['end'], first['next_start']),
                         (1, 400, 401))
        self.assertIn('LINE_5 = 2', first['text'])
        last = self.jobs.candidate_source(row['id'], 'sample.py', 801, 9999)
        self.assertEqual((last['end'], last['truncated'], last['next_start']),
                         (901, False, None))


if __name__ == '__main__':
    unittest.main()
