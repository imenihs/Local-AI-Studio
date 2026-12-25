# -*- coding: utf-8 -*-
"""画面のテストが、分割したファイルの名前に頼らないこと（AF-02、全体共通 §50）。"""
import re
import unittest
from pathlib import Path

from tests.static_text import _GROUPS, read_static

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'static'
# 名前そのものを確かめるテスト。配信・版の付け方・実ブラウザの組立て。
NAMED = {'static_text.py', 'test_static_text.py', 'test_web_ui_version.py',
         'test_codex_auth.py', 'test_role_matrix.py',
         'test_primary_admin.py',
         'test_accessibility_ui_continued_controls.py'}


class ScreenTextTest(unittest.TestCase):
    def test_groups_hold_every_script_of_the_screen(self):
        # 画面が読むファイルを足したのに、検査から漏れることを防ぐ。
        for page, groups in (('index.html', ('index.js',)),
                             ('remote.html', ('remote.js',
                                              'remote-settings.js')),
                             ('dev.html', ('dev.html',))):
            loaded = [n for n in re.findall(
                r'<script[^>]*src="[^"]*/([a-z-]+\.js)"',
                (STATIC / page).read_text(encoding='utf-8'))
                if n.startswith(page.split('.')[0])]
            held = [n for g in groups for n in _GROUPS[g] if n.endswith('.js')]
            self.assertTrue(loaded)
            self.assertEqual(sorted(loaded), sorted(held), page)

    def test_no_test_reads_one_piece_of_a_screen(self):
        # 1片だけを読むと、処理を別のファイルへ移しただけでテストが壊れる。
        pieces = {n for names in _GROUPS.values() for n in names
                  if n.endswith('.js') and n not in _GROUPS}
        found = []
        for path in sorted(TESTS.glob('*.py')):
            if path.name in NAMED or path.name.endswith('_browser.py'):
                continue
            text = path.read_text(encoding='utf-8')
            found += [path.name + ': ' + n for n in sorted(pieces)
                      if re.search('[\'"/]%s[\'"]' % re.escape(n), text)]
        self.assertEqual(found, [])

    def test_the_whole_screen_is_joined(self):
        self.assertIn(read_static('index-core.js'), read_static('index.js'))


if __name__ == '__main__':
    unittest.main()
