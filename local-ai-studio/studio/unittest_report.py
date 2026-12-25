# -*- coding: utf-8 -*-
"""候補の unittest を動かし、1件ずつの結果を書き出す（実行能力設計 §101、Y-02）。

test_runner.py が、候補のフォルダで別プロセスとして起動する。
使い方: python unittest_report.py <結果ファイル> (discover | テスト名...)

- 画面の出力を読み取って数えると、テストが出した文字と混ざる。だから結果は
  別のファイルへ、1行に1つのJSONで書く。時間切れで止められても、そこまでの
  結果が残る。
- 候補のコードと同じプロセスで動く。候補が結果を偽らないことまでは、
  このファイルでは保証できない（終了コードも同じ）。
- Studio の部品を読み込まない。候補の中の同じ名前の部品と混ざるため。
"""
import os
import sys

# python -m unittest と同じ探し方にする。このファイルのフォルダ（studio/）を
# 先頭に残すと、候補ではなく、動いている Studio の部品を読み込んでしまう。
if __name__ == '__main__':
    if sys.path and os.path.realpath(sys.path[0]) == os.path.dirname(
            os.path.realpath(__file__)):
        del sys.path[0]
    sys.path.insert(0, os.getcwd())

import json
import unittest

MAX_REASON = 500


def _reason(kind, value):
    """1行目と最後の行。読み込みの失敗は、最後の行にだけ原因が出る。"""
    lines = [x.strip() for x in str(value).splitlines() if x.strip()]
    text = kind.__name__ + ': ' + (lines[0] if lines else '')
    if len(lines) > 1 and issubclass(kind, ImportError):
        text += ' / ' + lines[-1]
    return text[:MAX_REASON]


class Result(unittest.TextTestResult):
    report = None       # 書き出し先。main で入れる

    def _write(self, test, outcome, reason=None):
        row = {'test': test.id(), 'outcome': outcome}
        if reason:
            row['reason'] = str(reason)[:MAX_REASON]
        write(self.report, row)

    def startTest(self, test):
        super().startTest(test)
        self._write(test, 'started')

    def addSuccess(self, test):
        super().addSuccess(test)
        self._write(test, 'passed')

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._write(test, 'failed', _reason(*err[:2]))

    def addError(self, test, err):
        super().addError(test, err)
        self._write(test, 'error', _reason(*err[:2]))

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._write(test, 'skipped', reason)

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self._write(test, 'passed', '失敗すると決めてあるテスト')

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self._write(test, 'failed', '失敗すると決めてあるテストが成功した')

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self._write(test, 'failed' if issubclass(
                err[0], test.failureException) else 'error',
                '%s %s' % (subtest._subDescription(), _reason(*err[:2])))


class Runner(unittest.TextTestRunner):
    resultclass = Result


def write(report, row):
    report.write(json.dumps(row, ensure_ascii=False) + '\n')
    report.flush()


def load(names, report):
    """名前ごとに読み込み、それぞれ何件あったかを残す。

    0件の名前は、何も確かめていない。1つの名前の誤りで、ほかを止めない。
    """
    suite = unittest.TestSuite()
    for name in names:
        row = {'name': name, 'count': 0}
        try:
            part = unittest.defaultTestLoader.loadTestsFromName(name)
            # 中に無いクラスや関数の名前。読み込みの失敗とは分ける。
            missing = getattr(next(iter(part), None), '_exception', None)
            if isinstance(missing, AttributeError):
                raise missing
        except Exception as error:      # テストではない名前など
            row['reason'] = _reason(type(error), error)
        else:
            row['count'] = part.countTestCases()
            suite.addTest(part)
        write(report, row)
    return suite


def main(argv):
    path, names = argv[1], argv[2:]
    with open(path, 'w', encoding='utf-8') as report:
        Result.report = report
        if names == ['discover']:
            found = unittest.main(module=None, testRunner=Runner, exit=False,
                                  argv=['python -m unittest', 'discover',
                                        '-v']).result
        else:
            found = Runner(verbosity=2, warnings='default').run(
                load(names, report))
        # 最後まで動いた印。途中で終わったのに終了コード0、を見分ける。
        write(report, {'ended': True})
    return 0 if found.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
