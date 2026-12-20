# 製品・テストソース行数上限の自動検査（DESIGN_RECORD §51・§66、R-03）。
# 1ファイル1000行の目安を人の照合だけに依存させない決定的検査。
# テストの既存超過は増やせない天井付き例外として明示し、分割で解消する。
import unittest
from pathlib import Path

LIMIT = 1000
# 既存の超過分だけを明示する。分割したら一覧から外すこと。
# 一覧にあるのに1000行以下になった残存も失敗にして陳腐化を防ぐ。
EXCEPTIONS = {}
# テスト既存超過の天井（現在の行数）。天井超過・新規超過・陳腐化を失敗にする。
TEST_EXCEPTIONS = {
    'tests/test_accessibility_ui.py': 3231,
    'tests/test_accessibility_ui_continued.py': 1086,
    'tests/test_agent.py': 1086,
    'tests/test_chat_ux.py': 1523,
    'tests/test_delegation_session.py': 1336,
    'tests/test_remote_ssh.py': 1022,
    'tests/test_remote_ux.py': 1495,
}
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

    def test_test_sources_within_limit_or_ceiling(self):
        # §66: テストも上限対象。既存超過は天井までで増やせない。
        root = Path(__file__).resolve().parent.parent
        over = {}
        for path in sorted((root / 'tests').rglob('*.py')):
            lines = len(path.read_text(
                encoding='utf-8', errors='replace').splitlines())
            if lines > LIMIT:
                over[path.relative_to(root).as_posix()] = lines
        unexpected = {p: n for p, n in over.items()
                      if p not in TEST_EXCEPTIONS}
        grown = {p: (n, TEST_EXCEPTIONS[p]) for p, n in over.items()
                 if p in TEST_EXCEPTIONS and n > TEST_EXCEPTIONS[p]}
        stale = [p for p in TEST_EXCEPTIONS if p not in over]
        self.assertEqual(
            unexpected, {},
            '1000行を超えたテストは機能分割すること: %s' % unexpected)
        self.assertEqual(
            grown, {},
            '例外テストが天井を超えて増えた（分割すること）: %s' % grown)
        self.assertEqual(
            stale, [],
            '例外一覧の陳腐化（分割済みなら一覧から外すこと）: %s' % stale)


if __name__ == '__main__':
    unittest.main()
