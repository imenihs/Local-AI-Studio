# -*- coding: utf-8 -*-
"""モデル評価の固定課題（§75）: 正解が計算と一致すること。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import evaluate_models  # noqa: E402
import evaluation_edits as E  # noqa: E402
import evaluation_tasks as T  # noqa: E402
from studio.delegation import apply_edits, edit_prompt, parse_object  # noqa: E402


def _raises(retry):
    def fail():
        raise OSError
    try:
        retry(fail)
    except OSError:
        return True
    return False


def _keeps(merge):
    a = {'x': {'y': 1}}
    return merge(a, {'z': 2, 'x': {'w': 3}}) == \
        {'x': {'y': 1, 'w': 3}, 'z': 2} and a == {'x': {'y': 1}}


def _bucket():
    left, last = 100, 0
    for at, want in ((0, 80), (3, 60), (5, 40)):
        left, last = min(100, left + 10 * (at - last)), at
        if want <= left:
            left -= want
    return left


class EvaluationTasksTest(unittest.TestCase):
    def setUp(self):
        self.answers = {t['id']: t['answer'] for t in T.tasks()}

    def test_ten_tasks_per_group(self):
        groups = [t['group'] for t in T.tasks()]
        self.assertEqual({g: groups.count(g) for g in set(groups)},
                         {'code': 10, 'review': 10, 'reason': 10})
        self.assertEqual(len(self.answers), 30)

    def test_code_answers(self):
        for task_id, code in T.CODE_SOURCES.items():
            space = {}
            exec(code, space)
            with self.subTest(task_id):
                self.assertEqual(space['result'], self.answers[task_id])

    def test_review_answers(self):
        # 誤りのある課題は、直す前は失敗し、その1行を直すと合格する。
        for task_id, _spec, code, line, fixed, check in T.REVIEWS:
            def passes(source):
                space = {'raises': _raises, 'keeps': _keeps}
                exec(source, space)
                return bool(eval(check, space))
            with self.subTest(task_id):
                self.assertEqual(passes(code), line == 0)
                if line:
                    lines = code.split('\n')
                    lines[line - 1] = fixed
                    self.assertTrue(passes('\n'.join(lines)))

    def test_reason_answers(self):
        for task_id, check in T.REASON_CHECKS.items():
            self.assertEqual(eval(check, {'bucket': _bucket}),
                             self.answers[task_id], task_id)

    def test_answer_is_read_only_from_the_last_answer_line(self):
        read = evaluate_models.read_answer
        self.assertEqual(read('途中 答え: 3\n**答え: 12**'), 12)
        self.assertEqual(read('答え： -4。'), -4)
        self.assertIsNone(read('結果は 12 です'))
        self.assertIsNone(read(''))


# 各課題の正しい編集の一例。課題が解けることと、採点が合格を出すことの確認用。
_SOLUTIONS = {
    'e01': [('        del self.items[name]\n',
             '        if name not in self.items:\n            return False\n'
             '        del self.items[name]\n')],
    'e02': [('    def names(self):\n        return list(self.items)',
             '    def names(self, limit=None):\n'
             '        return list(self.items)[:limit]')],
    'e03': [('            return False\n        self.items[name] = value\n',
             '            return False\n        if self.items[name] == value:\n'
             '            return True\n        self.items[name] = value\n')],
    'e04': [('    def names(self):\n',
             '    def rename(self, old, new):\n'
             '        if old not in self.items or new in self.items:\n'
             '            return False\n'
             '        self.items[new] = self.items.pop(old)\n'
             '        self.changes += 1\n        return True\n\n'
             '    def names(self):\n')],
    'e05': [('    if value < 0:\n        raise ValueError("timeout")',
             '    if not 1 <= value <= 600:\n        raise ValueError("timeout")')],
    'e06': [('    value = values.get("port", default)\n',
             '    value = values.get("port", default)\n    if value is None:\n'
             '        value = default\n'),
            ('    value = values.get("timeout", default)\n',
             '    value = values.get("timeout", default)\n    if value is None:\n'
             '        value = default\n')],
    'e07': [('def clean_name(text):', 'def clean_name(text, max_length=20):'),
            ('        raise ValueError("empty")\n',
             '        raise ValueError("empty")\n    if len(text) > max_length:\n'
             '        raise ValueError("long")\n')],
    'e08': [('attempt == limit:', 'attempt == limit - 1:')],
    'e09': [('range(0, len(jobs) - size, size)', 'range(0, len(jobs), size)')],
    'e10': [('(hours, minutes, s)', '(hours, m, s)')],
}


class EvaluationEditsTest(unittest.TestCase):
    def grade(self, task, edits):
        text = json.dumps({'edits': [{'old': a, 'new': b} for a, b in edits]})
        return E.grade('次のとおり。\n```json\n' + text + '\n```',
                       task['source'], task['checks'], parse_object, apply_edits)

    def test_each_task_is_solvable_and_not_already_solved(self):
        tasks = E.tasks(edit_prompt)
        self.assertEqual({t['id'] for t in tasks}, set(_SOLUTIONS))
        for task in tasks:
            with self.subTest(task['id']):
                self.assertIs(E.check(task['source'], task['checks'])[0], False)
                self.assertEqual(self.grade(task, _SOLUTIONS[task['id']]),
                                 (True, None))

    def test_production_refusals_are_failures(self):
        task = E.tasks(edit_prompt)[0]
        same = '        del self.items[name]\n'
        self.assertEqual(self.grade(task, [(same, same)]), (False, '変更が無い'))
        self.assertIs(self.grade(task, [])[0], False)
        self.assertIs(self.grade(task, [('return True', 'return 1')])[0], False)
        self.assertIs(E.grade('できません', task['source'], task['checks'],
                              parse_object, apply_edits)[0], False)

    def test_code_that_could_touch_the_pc_is_not_run(self):
        for source in ('import os\n', 'open("x", "w")\n',
                       'x = ().__class__\n', 'eval("1")\n',
                       '__builtins__\n', 'def f(x):\n    return x.system\n',
                       'with x as y:\n    pass\n'):
            with self.subTest(source):
                self.assertIsNone(E.check(source, ['True'])[0])


if __name__ == '__main__':
    unittest.main()
