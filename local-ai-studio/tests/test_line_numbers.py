# -*- coding: utf-8 -*-
"""モデルへ渡す本文の行番号と、渡せる長さへの切り直し（§115、設計ID V-02・T-38）。"""
import json
import unittest

from studio import tool_pages
from studio.delegation_evidence import summarize_fetched_section
from studio.delegation_session import build_file_context
from studio.line_numbers import (
    clean_arguments, number_lines, plain_lines, strip_content, strip_edit)
from studio.textutil import estimate
from studio.tool_pages import RESULT_CHARS, fit
from tests import test_candidate_check as base


def size(value):
    return len(json.dumps(value, ensure_ascii=False, default=str))


class NumberTest(unittest.TestCase):
    def test_number_and_back(self):
        for text in ('a\nb\n', 'a\nb', '\n\n', 'x', '  9: 番号に見える行\r\nb\r\n'):
            shown = number_lines(text, 336)
            self.assertTrue(shown.startswith('336│'), shown)
            self.assertEqual(plain_lines(shown), text)
        self.assertEqual(number_lines('', 1), '')

    def test_copied_numbers_are_removed_from_an_edit(self):
        old, new = strip_edit('10│def a():\n11│    return 1\n',
                              '10│def a():\n11│    x = 1\n    return x\n')
        self.assertEqual(old, 'def a():\n    return 1\n')
        self.assertEqual(new, 'def a():\n    x = 1\n    return x\n')
        # 途中から写した old は、頭の行にだけ番号が無い。
        self.assertEqual(strip_edit('return 1\n12│b', 'c')[0], 'return 1\nb')

    def test_text_without_copied_numbers_is_untouched(self):
        for old, new in (('a = 1', '3│a = 1'),
                         ('1│左\n1│右\n', 'x'),     # 続き番号ではない表
                         ('12: a\n13: b\n', 'x')):
            self.assertEqual(strip_edit(old, new), (old, new))
        for text in ('1│a', '1│a\nb\n', 'a\nb\n', ''):
            self.assertEqual(strip_content(text), text)
        self.assertEqual(strip_content('1│a\n2│b\n'), 'a\nb\n')

    def test_arguments_are_cleaned_without_changing_the_original(self):
        args = {'patches': {
            'a.py': {'edits': [{'old': '4│x', 'new': '4│y'}, '壊れた値']},
            'b.py': {'content': '1│p\n2│q\n'}, 'c.py': None}}
        before = json.dumps(args, ensure_ascii=False)
        got = clean_arguments('submit_candidate_patch', args)['patches']
        self.assertEqual(got['a.py']['edits'],
                         [{'old': 'x', 'new': 'y'}, '壊れた値'])
        self.assertEqual(got['b.py']['content'], 'p\nq\n')
        self.assertEqual(json.dumps(args, ensure_ascii=False), before)
        sent = clean_arguments('ssh_operation', {
            'files': [{'path': 'a', 'content': '1│p\n2│q\n'}, 3]})
        self.assertEqual(sent['files'][0]['content'], 'p\nq\n')
        self.assertEqual(clean_arguments('git_diff', {'x': '1│a'}),
                         {'x': '1│a'})


class FitTest(unittest.TestCase):
    """切った場所と続きの位置が合うこと。読めない部分を作らないこと。"""

    def test_failures_and_unknown_tools_are_untouched(self):
        long = {'error': 'x' * 9000}
        self.assertIs(fit('read_workspace_source', {}, long), long)
        other = {'text': 'x' * 9000}
        self.assertIs(fit('list_projects', {}, other), other)
        self.assertEqual(fit('git_diff', {}, None), None)

    def test_a_single_huge_line_does_not_stop_the_reader(self):
        got = fit('read_workspace_source', {}, {
            'text': 'あ' * 20000 + '\n', 'start': 5, 'end': 5,
            'total_lines': 9, 'truncated': True, 'next_start': 6})
        self.assertEqual((got['end'], got['next_start']), (5, 6))
        self.assertIn('全20003文字', got['text'])
        self.assertLessEqual(size(got), RESULT_CHARS)

    def test_diff_continues_at_the_cut(self):
        text = ''.join('+行%d "引用"\n' % i for i in range(3000))
        offset, joined = 0, ''
        while offset is not None:
            part = text[offset:offset + 24000]
            end = offset + len(part)
            got = fit('get_development_diff', {}, {
                'text': part, 'offset': offset,
                'next_offset': end if end < len(text) else None})
            self.assertLessEqual(size(got), RESULT_CHARS)
            joined += got['text']
            offset = got['next_offset']
        self.assertEqual(joined, text)

    def test_lists_continue_after_the_last_shown_item(self):
        files = ['src/とても長い名前/部品_%04d.py' % i for i in range(900)]
        got = fit('list_workspace_files', {}, {
            'files': files, 'truncated': False, 'next_cursor': None})
        self.assertLessEqual(size(got), RESULT_CHARS)
        self.assertTrue(got['truncated'])
        self.assertEqual(got['next_cursor'], got['files'][-1])
        self.assertEqual(got['files'], files[:len(got['files'])])
        hits = [{'path': 'a.py', 'line': i, 'text': 'y' * 100}
                for i in range(1, 300)]
        got = fit('search_workspace_text', {}, {
            'matches': hits, 'offset': 40, 'next_cursor': None})
        self.assertLessEqual(size(got), RESULT_CHARS)
        self.assertEqual(got['next_cursor'], str(40 + len(got['matches'])))

    def test_command_output_says_it_was_cut(self):
        got = fit('run_isolated_command', {}, {
            'stdout': 'line\n' * 5000, 'stderr': 'e' * 5000, 'exit_code': 1,
            'stdout_truncated': False})
        self.assertLessEqual(size(got), RESULT_CHARS)
        self.assertEqual((got['exit_code'], got['stdout_truncated'],
                          got['stderr_truncated']), (1, True, True))
        self.assertIn('絞り込む', got['note'])
        short = {'stdout': 'ok', 'stderr': '', 'exit_code': 0}
        self.assertIs(fit('run_isolated_command', {}, short), short)

    def test_ssh_page_is_followed_without_gaps(self):
        text = ''.join('%d行目の本文 "x"\n' % i for i in range(1, 1500))
        raw, offset, joined, line = text.encode('utf-8'), 0, '', 1
        while offset is not None:
            part = raw[offset:offset + 16384].decode('utf-8', 'ignore')
            end = offset + len(part.encode('utf-8'))
            got = fit('ssh_operation', {'operation': 'read_file_page'}, {
                'target': 't', 'record': 'r' * 300, 'data': {
                    'path': 'a', 'content': part, 'offset_bytes': offset,
                    'start_line': 1 + raw[:offset].count(b'\n'),
                    'end_offset': end, 'range_sha256': 'h',
                    'next_offset': end if end < len(raw) else None,
                    'eof': end >= len(raw)}})
            self.assertLessEqual(size(got), RESULT_CHARS)
            data = got['data']
            self.assertTrue(data['content'].startswith('%d│%d行目' % (
                line, line)), data['content'][:40])
            plain = plain_lines(data['content'])
            joined += plain
            line += plain.count('\n')
            offset = data['next_offset']
        self.assertEqual(joined, text)

    def test_ssh_files_point_to_the_page_reader(self):
        texts = ['短い\n', ''.join('長い%d\n' % i for i in range(3000))]
        got = fit('ssh_operation', {'operation': 'read_files'}, {
            'data': {'files': [{'path': str(i), 'content': t}
                               for i, t in enumerate(texts)]}})
        self.assertLessEqual(size(got), RESULT_CHARS)
        first, second = got['data']['files']
        self.assertEqual(first['content'], '1│短い\n')
        self.assertNotIn('truncated', first)
        shown = plain_lines(second['content'])
        self.assertTrue(texts[1].startswith(shown) and shown)
        self.assertIn('offset_bytes=%d' % len(shown.encode('utf-8')),
                      second['how_to_continue'])


class ChatToolsTest(base.CandidateBase):
    """本物の道具で、読む→写す→編集する、を通す。"""

    def run_tool(self, name, **args):
        got = self.jobs.chat_agent.execute(
            base.Scope('shared'), name, args,
            {'chat_id': 'c', 'turn_id': 't', 'user_text': '直して'})
        return got.get('result', got)

    def test_following_the_continuation_reads_every_line(self):
        body = ''.join('値_%d = "%s"\n' % (i, 'あ' * (i % 60))
                       for i in range(1, 902))
        (self.base / 'long.py').write_text(body, encoding='utf-8')
        start, joined, calls = 1, '', 0
        while start is not None:
            got = self.run_tool('read_workspace_source', workspace='self',
                                file='long.py', start=start, end=10000)
            self.assertLessEqual(size(got), RESULT_CHARS)
            self.assertTrue(got['text'].startswith('%d│値_%d ' % (
                start, start)))
            joined += plain_lines(got['text'])
            start = got['next_start']
            calls += 1
            self.assertLess(calls, 40)
        self.assertEqual(joined, body)
        self.assertGreater(calls, 3)

    def test_a_missing_folder_name_is_pointed_out(self):
        (self.base / 'manual').mkdir()
        (self.base / 'manual' / 'office.md').write_text('x\n',
                                                        encoding='utf-8')
        (self.base / '.hidden').mkdir()
        (self.base / '.hidden' / 'office.md').write_text('y\n',
                                                         encoding='utf-8')
        got = self.run_tool('read_workspace_source', workspace='self',
                            file='Office.md', start=1, end=5)
        self.assertIn('manual/office.md', got['error'])
        self.assertNotIn('.hidden', got['error'])
        got = self.run_tool('read_workspace_source', workspace='self',
                            file='nothing.md', start=1, end=5)
        self.assertIn('check the workspace', got['error'])

    def test_external_ai_gets_the_text_as_it_is(self):
        # 番号と切り直しはチャットだけ。MCP の返事は変えない。
        (self.base / 'long.py').write_text('x = 1\n' * 390, encoding='utf-8')
        failed, got = self.mcp('read_workspace_source', workspace='self',
                               file='long.py', start=1, end=400)
        self.assertFalse(failed, got)
        self.assertEqual(got['text'], 'x = 1\n' * 390)


class DelegationTest(unittest.TestCase):
    def test_supplied_text_has_real_numbers(self):
        body = ''.join('本文%d\n' % i for i in range(336, 340))

        def reader(path, start, end):
            return {'text': body, 'start': 336, 'end': 339,
                    'total_lines': 700}
        manifest, section = build_file_context(
            reader, ['a.md:336-339'], 5000)
        self.assertIn('336│本文336\n337│本文337\n', section)
        item = manifest[0] if isinstance(manifest, list) \
            else manifest['files'][0]
        self.assertEqual(item['supplied_range'], [336, 339])
        self.assertEqual(item['chars_total'], len(body))

    def test_numbers_alone_do_not_halve_the_file(self):
        body = '本文の行です。\n' * 100
        plain, shown = estimate(body), estimate(number_lines(body))
        self.assertGreater(shown, plain)

        def supplied(budget):
            return build_file_context(
                lambda path, start, end: {
                    'text': body, 'start': 1, 'end': 100,
                    'total_lines': 100}, ['a.md'], budget)[0][0]
        self.assertFalse(supplied(shown)['truncated'])
        self.assertFalse(supplied(int(shown / 1.1) + 1)['truncated'])
        # 本文そのものが入らないときと、番号の分が1割を超えるときは、切る。
        self.assertTrue(supplied(plain - 1)['truncated'])
        self.assertTrue(supplied(int(shown / 1.2))['truncated'])

    def test_summary_index_uses_the_original_lines(self):
        body = number_lines('def alpha():\n    return 1\n' + 'x = 1\n' * 200,
                            10)
        got = summarize_fetched_section(
            '--- studio/a.py (10-211行) ---\n' + body, token_budget=200)
        self.assertIn('alpha', got)
        self.assertNotIn('10│', got)


if __name__ == '__main__':
    unittest.main()
