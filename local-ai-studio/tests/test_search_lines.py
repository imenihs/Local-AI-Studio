# -*- coding: utf-8 -*-
"""検索が、関係の深い行から返す（チャットエージェント設計 §120）。

この PC の検索と、SSHの対象PCの検索が使う関数を、ここで1回だけ確かめる。
"""
import inspect
import json
import tempfile
import unittest
from pathlib import Path

from agent import shared_text
from agent.shared_text import mask_secrets, search_lines
from studio.jobs.workspace import JobWorkspaceMixin
from studio.remote_agent import REMOTE_AGENT_SCRIPT

BUTTON = '<a href="/work">実績を記録</a>'


def search(files, terms, offset=0, limit=50, mask=str):
    return search_lines(files, terms, offset, limit, mask)


class SearchLinesTest(unittest.TestCase):
    def test_rare_words_come_before_common_ones(self):
        # 名前の順だと、先頭の文書だけで一杯になり、目当ての画面が出てこない。
        files = [('CLAUDE.md', ['記録は案件ごとに残す'] * 100),
                 ('views/list.php', ['<div>', BUTTON])]
        found, total = search(files, ['実績を記録', '記録'], limit=3)
        self.assertEqual((found[0]['path'], found[0]['line']),
                         ('views/list.php', 2))
        self.assertEqual(total, 101)

    def test_each_file_is_shown_once_before_the_second_hit(self):
        files = [('a%d.py' % n, ['x'] * 9) for n in range(5)]
        found, _ = search(files, ['x'], limit=5)
        self.assertEqual({f['path'] for f in found},
                         {'a%d.py' % n for n in range(5)})

    def test_pages_cover_every_line_once(self):
        files = [('f%d' % n, ['second first', 'first', '', 'second'])
                 for n in range(4)]
        seen, offset = [], 0
        while True:
            page, total = search(files, ['first', 'second'], offset, 5)
            seen += [(m['path'], m['line']) for m in page]
            offset += len(page)
            if offset >= total:
                break
        self.assertEqual(sorted(seen), sorted(
            ('f%d' % n, line) for n in range(4) for line in (1, 2, 4)))

    def test_long_lines_show_the_part_with_the_word(self):
        found, _ = search([('a.js', ['y' * 5000 + 'word' + 'z' * 5000])],
                          ['word'])
        self.assertIn('word', found[0]['excerpt'])
        self.assertLessEqual(len(found[0]['excerpt']), 200)

    def test_secrets_are_masked_before_the_line_is_cut(self):
        # 切り出してから伏せると、名前の欠けた鍵が残る。
        secret = 'Zq9' * 40
        line = 'api_key = "%s" # word' % secret
        self.assertNotIn(secret, mask_secrets(line))
        found, _ = search([('a.py', [line])], ['word'], mask=mask_secrets)
        self.assertNotIn('Zq9', found[0]['excerpt'])
        self.assertIn('word', found[0]['excerpt'])

    def test_the_same_function_is_sent_to_the_target(self):
        self.assertIn(inspect.getsource(shared_text), REMOTE_AGENT_SCRIPT)
        compile(REMOTE_AGENT_SCRIPT, 'agent', 'exec')


class MaskTest(unittest.TestCase):
    def test_every_form_is_hidden_in_one_place(self):
        value = 'abcdEFGH' * 3
        for text in ('Authorization: Basic ' + value, 'Bearer ' + value,
                     'app --api-key ' + value, 'app --db-password=' + value,
                     'token=' + value, "secret: '" + value + "'",
                     'sk-' + value, 'ghp_' + value, 'xoxb-' + value,
                     '-----BEGIN PRIVATE KEY-----\n' + value
                     + '\n-----END PRIVATE KEY-----'):
            self.assertNotIn(value, mask_secrets(text), text)

    def test_other_text_is_left_as_it_is(self):
        for text in ('app --token-limit 500', 'app --max-tokens 100',
                     'token count is 5', 'a' * 40, '--password --port 80'):
            self.assertEqual(mask_secrets(text), text)
        self.assertEqual(mask_secrets('/api?token=abc&next=/home 200'),
                         '/api?token=<redacted>&next=/home 200')
        self.assertNotIn('cd', mask_secrets('password=ab&cd'))


class LocalSearchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.jobs = JobWorkspaceMixin()
        self.jobs.base = self.root / 'none'
        self.jobs.config = {'development': {
            'enabled': True, 'workspaces': {'w': str(self.root)},
            'permissions': {'allow_source_read': True},
            'allow_source_read': True}}
        for name, text in (('a.md', '記録\n' * 60),
                           ('views/list.php', '<div>\n' + BUTTON + '\n'),
                           ('.env', '実績を記録\n')):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding='utf-8')

    def test_order_and_paging(self):
        first = self.jobs.search_workspace('w', ['実績を記録', '記録'])
        self.assertEqual(first['matches'][0]['path'], 'views/list.php')
        self.assertEqual((first['total_matches'], first['next_cursor'],
                          first['truncated']), (61, '50', True))
        rest = self.jobs.search_workspace('w', ['実績を記録', '記録'],
                                          cursor=first['next_cursor'])
        self.assertEqual(len(rest['matches']), 11)
        self.assertIsNone(rest['next_cursor'])
        self.assertFalse(rest['truncated'])
        self.assertNotIn('.env', json.dumps([first, rest]))

    def test_an_old_cursor_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'Invalid cursor'):
            self.jobs.search_workspace('w', ['記録'], cursor='a.md:3')

    def test_directory_narrows_the_search(self):
        found = self.jobs.search_workspace('w', ['記録'], 'views')
        self.assertEqual(found['total_matches'], 1)


if __name__ == '__main__':
    unittest.main()
