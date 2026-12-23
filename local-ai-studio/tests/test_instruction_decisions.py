# -*- coding: utf-8 -*-
"""指示書の階層と矛盾（自律作業設計 §84、設計ID G-03）。

止めるのは変更だけで、監督の判断を付ければ先へ進めること、判断は指示書の
中身に結び付くこと、反映の直前に指示書を照合し直すことを確かめる。
"""
import re
import unittest

from studio.promotion import promote_candidate
from tests import test_candidate_deletion as jobs_case

EDIT = {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}


class HoldAndDecideTest(unittest.TestCase):
    setUp = jobs_case.DeletionTest.setUp
    write = jobs_case.DeletionTest.write
    run_job = jobs_case.DeletionTest.run_job

    def patch(self, **kw):
        return self.run_job({
            'goal': '値を変える', 'mode': 'deterministic_patch',
            'workspace': 'project', 'files': ['b.py'],
            'patches': {'b.py': EDIT}, **kw})

    def rules(self, name, text):
        (self.project / name).write_text(text, encoding='utf-8')

    def conflict(self):
        self.rules('CLAUDE.md', 'タブ文字を使うこと\n')
        self.rules('AGENTS.md', 'タブ文字は禁止\n')

    def held(self, **kw):
        row = self.patch(**kw)
        self.assertEqual(row['status'], 'failed', row)
        self.assertIn('変更を保留', row['error'])
        return row

    def test_a_decision_with_the_shown_id_lets_the_change_proceed(self):
        self.conflict()
        row = self.held()
        self.assertIn('指示書の判断', row['next_action'])
        ident = re.search(r'\[([0-9a-f]{12})\]', row['error'])[1]
        decision = {'id': ident, 'decision': 'AGENTS.md に従う。既存の形に合う'}
        row = self.patch(instruction_decisions=[decision])
        self.assertEqual(row['status'], 'needs_review', row)
        made = row['result']['project_instruction_decisions']
        self.assertEqual([(d['id'], d['decision']) for d in made],
                         [(ident, decision['decision'])])
        self.assertIn('AGENTS.md:1', made[0]['detail'])
        # 指示書の中身が変われば、前の判断は使えない。
        self.rules('AGENTS.md', 'タブ文字は禁止\n追記\n')
        self.held(instruction_decisions=[decision])

    def test_decisions_never_skip_the_human_approval(self):
        self.config['development']['allow_auto_promote'] = True
        with self.assertRaisesRegex(ValueError, 'auto_promote'):
            self.patch(auto_promote=True, verification_level='related',
                       instruction_decisions=[{'id': 'a' * 12,
                                               'decision': 'x'}])
        for bad in ('x', [{'id': 'zz', 'decision': 'x'}],
                    [{'id': 'a' * 12, 'decision': ' '}],
                    [{'id': 'a' * 12, 'decision': 'x' * 501}],
                    [{'id': 'a' * 12}],
                    [{'id': 'a' * 12, 'decision': 'x'}] * 2):
            with self.assertRaisesRegex(ValueError, 'instruction_decisions'):
                self.patch(instruction_decisions=bad)

    def test_different_files_side_by_side_are_only_a_note(self):
        self.rules('CLAUDE.md', '規約A\n')
        self.rules('AGENTS.md', 'CLAUDE.md を見る\n')
        row = self.patch()
        self.assertEqual(row['status'], 'needs_review', row)
        self.assertEqual([u['kind'] for u in
                          row['result']['project_instruction_unresolved']],
                         ['different'])

    def test_rules_are_checked_again_right_before_promotion(self):
        self.rules('CLAUDE.md', '規約A\n')
        row = self.patch()
        before = (self.project / 'b.py').read_bytes()
        for name, text in (('CLAUDE.md', '規約B\n'), ('AGENTS.md', '追加\n')):
            self.rules(name, text)
            with self.assertRaisesRegex(RuntimeError, '指示書が変わった.*' + name):
                promote_candidate(self.base, row['id'],
                                  row['result']['diff_hash'])
            self.assertEqual((self.project / 'b.py').read_bytes(), before)
            self.rules('CLAUDE.md', '規約A\n')
        (self.project / 'AGENTS.md').unlink()
        # 元に戻っていれば、そのまま反映できる。
        promote_candidate(self.base, row['id'], row['result']['diff_hash'])
        self.assertNotEqual((self.project / 'b.py').read_bytes(), before)

    def test_nested_target_inherits_the_parent_rules(self):
        inner = self.project / 'app'
        inner.mkdir()
        (inner / 'b.py').write_bytes(b'VALUE = 1\n')
        self.rules('CLAUDE.md', '親の規約\n')
        self.config['development']['workspaces']['inner'] = str(inner)
        row = self.patch(workspace='inner')
        self.assertEqual(row['status'], 'needs_review', row)
        self.assertEqual([f['path'] for f in
                          row['result']['project_instructions']],
                         ['CLAUDE.md'])
        self.rules('CLAUDE.md', '親の規約を変えた\n')
        with self.assertRaisesRegex(RuntimeError, '指示書が変わった'):
            promote_candidate(self.base, row['id'], row['result']['diff_hash'])


if __name__ == '__main__':
    unittest.main()
