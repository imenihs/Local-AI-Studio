"""通し確認の合否の決め方（自律作業設計 §8.2）。本物のモデルは使わない。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from check_real_use import judge  # noqa: E402


def call(read):
    return {'model': 'qwen', 'input': 6000, 'read': read, 'made': 5}


class Judge(unittest.TestCase):
    def test_right_answer_read_once_passes(self):
        self.assertEqual(judge('45分', [call(0.5)], ('45',), 1, True, 11.0), [])

    def test_any_spelling_of_the_word_is_enough(self):
        self.assertEqual(judge('税率は8%', [call(9)], ('0.08|8%',), 1, False, 0), [])

    def test_each_problem_is_named(self):
        for reply, calls, word in (
                ('30分', [call(0.5)], '45'), ('', [call(0.5)], '答えに無い'),
                ('45分', [call(0.5)] * 3, '3 回呼んだ'),
                ('45分', [call(11.7)], '読み直した')):
            bad = judge(reply, calls, ('45',) if reply else (), 1, True, 11.4)
            self.assertEqual(len(bad), 1, bad)
            self.assertIn(word, bad[0])

    def test_the_first_question_may_read_everything(self):
        self.assertEqual(judge('45', [call(20)], ('45',), 1, False, 1.0), [])


if __name__ == '__main__':
    unittest.main()
