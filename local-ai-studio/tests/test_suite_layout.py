# -*- coding: utf-8 -*-
"""テストが、製品の検証と同じ起動方法で読み込めること。

開発ジョブの検証は、アプリのルートから `tests.test_x` として実行する。`tests/` を
起点に実行すると、`import test_y` のような直接の参照でも動くため、製品の検証
だけが不合格になる状態を見逃す（v0.34.70〜0.34.73 で実際に起きた）。
"""
import ast
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


class SuiteLayoutTest(unittest.TestCase):
    def test_sibling_modules_are_imported_through_the_package(self):
        names = {p.stem for p in HERE.glob('*.py')} - {'__init__'}
        found = []
        for path in sorted(HERE.glob('*.py')):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Import):
                    used = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    used = [node.module]
                else:
                    continue
                found += [(path.name, node.lineno, u) for u in used
                          if u.split('.')[0] in names]
        self.assertEqual(found, [], '`from tests.<名前> import` と書く')


if __name__ == '__main__':
    unittest.main()
