# -*- coding: utf-8 -*-
"""指示書を探す範囲と、リンクの扱い（自律作業設計 §84、設計ID G-03）。

標準ライブラリだけで動くので、リンクを作れない Windows の代わりに Linux でも
そのまま実行できる。
"""
import os
import tempfile
import unittest
from pathlib import Path

from studio.project_instructions import (collect_instructions,
                                         instruction_scope, require_decided)


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def link(self, name, target):
        try:
            os.symlink(target, self.root / name)
        except (OSError, NotImplementedError):
            self.skipTest('この環境ではシンボリックリンクを作れない')

    def test_unreadable_rules_cannot_be_decided_away(self):
        # 読めていないものは、判断を付けても通さない。
        collected = collect_instructions(self.root, [])
        item = {'id': 'b' * 12, 'kind': 'unreadable', 'paths': ['CLAUDE.md'],
                'detail': 'CLAUDE.md: unreadable', 'blocking': True,
                'decidable': False}
        collected['unresolved'] = [item]
        with self.assertRaisesRegex(ValueError, '読めるように直して'):
            require_decided(collected, [{'id': 'b' * 12, 'decision': '無視'}])

    def test_link_is_read_only_when_it_points_to_a_rule_file_inside(self):
        (self.root / 'CLAUDE.md').write_text('規約\n', encoding='utf-8')
        self.link('AGENTS.md', 'CLAUDE.md')
        result = collect_instructions(self.root, [])
        self.assertEqual([f['path'] for f in result['files']], ['CLAUDE.md'])
        self.assertEqual(result['unresolved'], [])

    def test_link_to_another_file_is_reported_not_read(self):
        (self.root / '.env').write_text('TOKEN=secret-value\n',
                                        encoding='utf-8')
        self.link('CLAUDE.md', '.env')
        result = collect_instructions(self.root, [])
        self.assertEqual(result['state'], 'incomplete')
        self.assertNotIn('secret-value', result['text'])
        with self.assertRaisesRegex(ValueError, '変更を保留'):
            require_decided(result)

    def test_scope_never_leaves_the_registered_folders(self):
        inner = self.root / 'a' / 'b'
        inner.mkdir(parents=True)
        config = {'development': {'workspaces': {'inner': str(inner)}}}
        self.assertEqual(instruction_scope(config, self.root, inner, ['x.py']),
                         (inner, ['x.py']))
        config['development']['workspaces']['a'] = str(self.root / 'a')
        self.assertEqual(instruction_scope(config, self.root, inner, ['x.py']),
                         (self.root / 'a', ['b/x.py']))


if __name__ == '__main__':
    unittest.main()
