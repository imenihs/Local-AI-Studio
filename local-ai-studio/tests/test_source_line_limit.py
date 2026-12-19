# 製品ソース行数上限の自動検査（DESIGN_RECORD §51、R-03）。
# 1ファイル1000行の目安を人の照合だけに依存させない決定的検査。
# テストファイルは対象外（含めるかは判断待ち、DESIGN_IN_PROGRESS R）。
import unittest
from pathlib import Path

LIMIT = 1000
# 既存の超過分だけを明示する。分割したら一覧から外すこと。
# 一覧にあるのに1000行以下になった残存も失敗にして陳腐化を防ぐ。
EXCEPTIONS = {}
_EXTS = {'.py', '.js', '.css', '.html'}


def _product_sources(root):
    for base in ('studio', 'agent', 'static'):
        for path in sorted((root / base).rglob('*')):
            if path.is_file() and path.suffix in _EXTS:
                yield path
    yield from sorted(root.glob('*.py'))


class SourceLineLimitTest(unittest.TestCase):
    def test_product_sources_within_limit(self):
        root = Path(__file__).resolve().parent.parent
        over = {}
        for path in _product_sources(root):
            lines = len(path.read_text(
                encoding='utf-8', errors='replace').splitlines())
            if lines > LIMIT:
                over[path.relative_to(root).as_posix()] = lines
        unexpected = {p: n for p, n in over.items() if p not in EXCEPTIONS}
        stale = [p for p in EXCEPTIONS if p not in over]
        self.assertEqual(
            unexpected, {},
            '1000行を超えた製品ソースは機能分割すること: %s' % unexpected)
        self.assertEqual(
            stale, [],
            '例外一覧の陳腐化（分割済みなら一覧から外すこと）: %s' % stale)


if __name__ == '__main__':
    unittest.main()
