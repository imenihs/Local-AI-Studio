"""配布物へ実値が再混入していないかの検出テスト。

プレースホルダ・例示・既定値には一般例（example.com、192.168.1.10、
my-project 等）だけを書き、実環境の値（実LANサブネット・実ユーザー名・
実鍵パス・実ドメイン・実プロジェクト名・実インストールパス）を書かない。

対象は配布物: static/・studio/・agent/・tools/・tests/ と、ルートの
*.py・*.bat・config.json・requirements.txt。
対象外の判断: CHANGELOG.md と docs/ は作業記録であり実環境の経緯を
残すための文書なので対象外。config.local.json は実設定そのものが
入るローカル専用ファイルで配布物ではないため対象外。

禁止パターン自体をこのファイルへ実値のまま書くと再混入になるため、
パターンは断片を組み立てて生成し、実値文字列を残さない。
失敗時はファイル名と分類ラベルだけを出し、実値は出力しない。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ('static', 'studio', 'agent', 'tools', 'tests')
SCAN_SUFFIXES = {'.py', '.js', '.html', '.css', '.json', '.bat', '.ps1',
                 '.sh', '.txt', '.md'}
ROOT_FILES = ('config.json', 'requirements.txt')


def _join(*parts):
    # 実値文字列そのものをソースへ残さないための組み立て。
    return ''.join(parts)


# (分類ラベル, 禁止パターン)。パターンは断片から組み立てる。
FORBIDDEN = (
    ('実LANサブネット', _join('192', '.168', '.10.')),
    ('実ユーザー名', _join('Ak', 'ira', 'Shi', 'mizu')),
    ('実ユーザー名（Git表記）', _join('ime', 'nihs')),
    ('実氏名', _join('清', '水')),
    ('実鍵パス', _join('Users', chr(92), 'Ak', 'ira')),
    ('実ドメイン', _join('rwc', '.', '0t', '0', '.', 'jp')),
    ('実ドメイン', _join('el', 'ex', 'li', 'nk', '.', 'jp')),
    ('実プロジェクト名', _join('off', 'ice', 'ke', 'ep')),
    ('実インストールパス',
     _join('D:', chr(92), 'prog', 'ram', chr(92), 'pyt', 'hon')),
    ('実インストールパス', _join('D:/', 'prog', 'ram/', 'pyt', 'hon')),
)


def _scan_targets():
    for dirname in SCAN_DIRS:
        base = ROOT / dirname
        if not base.is_dir():
            continue
        for path in sorted(base.rglob('*')):
            if (path.is_file() and not path.is_symlink()
                    and '__pycache__' not in path.parts
                    and path.suffix.lower() in SCAN_SUFFIXES):
                yield path
    for path in sorted(ROOT.glob('*.py')) + sorted(ROOT.glob('*.bat')):
        if path.is_file() and not path.is_symlink():
            yield path
    for name in ROOT_FILES:
        path = ROOT / name
        if path.is_file() and not path.is_symlink():
            yield path


class NoRealValuesTest(unittest.TestCase):
    def test_no_real_values_in_distributables(self):
        hits = []
        for path in _scan_targets():
            text = path.read_text(encoding='utf-8', errors='replace').lower()
            for label, pattern in FORBIDDEN:
                if pattern.lower() in text:
                    hits.append(f'{path.relative_to(ROOT).as_posix()}: {label}')
        self.assertEqual(hits, [],
                         '配布物に実値が混入しています（一般例へ置換してください）: '
                         + ', '.join(hits))

    def test_patterns_are_not_written_verbatim(self):
        # このテスト自身に実値文字列が残っていないことも固定する。
        own = Path(__file__).read_text(encoding='utf-8').lower()
        for label, pattern in FORBIDDEN:
            self.assertNotIn(pattern.lower(), own, label)


if __name__ == '__main__':
    unittest.main()
