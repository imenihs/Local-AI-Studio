# -*- coding: utf-8 -*-
"""モデル評価の固定課題（§75）: 正解が計算と一致すること。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import evaluate_models  # noqa: E402
import evaluation_tasks as T  # noqa: E402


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


if __name__ == '__main__':
    unittest.main()
