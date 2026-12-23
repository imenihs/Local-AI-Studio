"""tools/design_context.py: 着手前に読む経緯を、欠けずに集める。"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from tools import design_context as dc

REAL_DOCS = Path(__file__).resolve().parents[2] / 'docs'
HEADER = '| ID | 状態 | 対象 | 守る判断 | 残り | 設計 |\n|---|---|---|---|---|---|\n'
DESIGN = '''# 設計
## 1. 最初の節
前の節の本文
## 2. 上限の決め方
設計ID: T
固定値にしない理由
### 2.1 内訳
内訳の本文
## 12. 別の節
T-02 に関係する本文
## 確認の決め方（2026-12-24）
見出し名で探す本文
'''
REJECTED = '''# 却下設計
### 固定値にする案
**設計ID: T**
却下した理由の全文
### 関係の無い案
**設計ID: AK**
別の案の理由
'''


class DesignContextTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.docs = Path(temp.name)
        self.write('INDEX.md', '| 設計ID | 名称 |\n| --- | --- |\n'
                               '| T | 調査 |\n| AK | 実行 |\n')
        self.write('設計/確定設計/設計.md', DESIGN)
        self.write('設計/却下設計.md', REJECTED)
        self.write('設計/ドラフト設計.md', '# ドラフト\n\n> 説明\n\n未決の案\n')
        self.write('管理/動作確認.md',
                   '| ☐ | T-01 | 上限を見る | 合う |\n'
                   '| ☐ | T（画面） | 親の確認 | 合う |\n'
                   '| ☐ | T-02 | 別の確認 | 合う |\n')
        self.rows('T-01 | 未実装 | 上限 | 固定値にしない | 実装 | '
                  '[設計](../設計/確定設計/設計.md) §2「確認の決め方」')

    def write(self, name, text):
        path = self.docs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def rows(self, *lines):
        self.write('管理/実装管理.md',
                   HEADER + ''.join(f'| {line} |\n' for line in lines))

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dc.main([*args, '--docs', str(self.docs)])
        return code, out.getvalue(), err.getvalue()

    def test_collects_decision_rejection_design_and_checks(self):
        code, out, _ = self.run_main('T-01')
        self.assertEqual(code, 0)
        for text in ('守る判断: 固定値にしない', '却下した理由の全文', '未決の案',
                     '上限を見る', '親の確認', '固定値にしない理由',
                     '内訳の本文', '見出し名で探す本文', 'ここまでで全部'):
            self.assertIn(text, out)
        # 他の節・他のIDの経緯を混ぜない。
        for text in ('前の節の本文', '別の案の理由', '別の確認'):
            self.assertNotIn(text, out)

    def test_section_number_is_not_matched_by_prefix(self):
        # §1 と §12、§2 と §2.1 を取り違えると、違う経緯を読むことになる。
        for number, title in (('1', '1. 最初の節'), ('12', '12. 別の節'),
                              ('2.1', '2.1 内訳')):
            self.assertEqual(
                dc.find_heading(DESIGN, ('number', number))[2], title)

    def test_locator_range_and_id(self):
        self.assertEqual(dc.locators('§3.5・§25〜§27、ID AK'),
                         [('number', '3.5'), ('number', '25'),
                          ('number', '26'), ('number', '27'), ('id', 'AK')])

    def test_headings_in_code_block_are_ignored(self):
        self.assertEqual(len(dc.headings('# a\n```\n# b\n```\n# c')), 2)

    def test_mentions_elsewhere_are_listed(self):
        self.rows('T-02 | 未実装 | 対象 | 判断 | なし | '
                  '[設計](../設計/確定設計/設計.md) §1')
        self.assertIn('- 設計「12. 別の節」', self.run_main('T-02')[1])

    def test_parent_id_collects_every_row(self):
        link = '[設計](../設計/確定設計/設計.md) §1'
        self.rows(f'T-01 | 未実装 | 甲 | 判断1 | なし | {link}',
                  f'T-02 | 未実装 | 乙 | 判断2 | なし | {link}')
        out = self.run_main('T')[1]
        self.assertIn('判断1', out)
        self.assertIn('判断2', out)
        self.assertEqual(out.count('前の節の本文'), 1)

    def test_missing_reference_is_reported_not_hidden(self):
        self.rows('T-01 | 未実装 | 上限 | 判断 | なし | '
                  '[設計](../設計/確定設計/設計.md) §99、[無し](../設計/無し.md) §1')
        for args in (['T-01'], ['--check']):
            code, out, _ = self.run_main(*args)
            self.assertEqual(code, 1)
            self.assertIn('節が無い: 設計 99', out)
            self.assertIn('文書が無い: ../設計/無し.md', out)

    def test_unknown_id_and_missing_docs_are_errors(self):
        for ident in ('T-99', 'ZZ', 'x'):
            code, out, err = self.run_main(ident)
            self.assertEqual((code, out), (2, ''))
            self.assertIn('エラー', err)
        (self.docs / '設計/却下設計.md').unlink()
        self.assertEqual(self.run_main('T-01')[0], 2)

    def test_long_output_is_split_without_loss(self):
        body = '\n'.join(f'行{n} ' + 'あ' * 90 for n in range(600))
        self.write('設計/確定設計/設計.md', DESIGN.replace('内訳の本文', body))
        first = self.run_main('T-01')[1]
        self.assertIn('続きがある: --part 2', first.splitlines()[0])
        self.assertIn('続きがある: --part 2', first.splitlines()[-1])
        whole = dc.build(self.docs, 'T-01')[0]
        count = len(dc.split_parts(whole))
        parts = [self.run_main('T-01', '--part', str(n + 1))[1]
                 for n in range(count)]
        joined = '\n'.join('\n'.join(p.splitlines()[1:-1]) for p in parts)
        self.assertEqual(joined, whole)
        self.assertEqual(self.run_main('T-01', '--part', str(count + 1))[0], 2)

    def test_line_longer_than_a_part_is_kept(self):
        text = 'a\n' + 'b' * 25 + '\nc'
        self.assertEqual(''.join(dc.split_parts(text, 10)).replace('\n', ''),
                         text.replace('\n', ''))

    def test_check_finds_format_problems(self):
        link = '[設計](../設計/確定設計/設計.md) §1'
        self.rows(f'T-01 | できた | 対象 | {"長" * 161} | なし | {link}',
                  f'T-01 | 未実装 | 対象 | 判断 | なし | {link}',
                  f'ZZ-01 | 未実装 | 対象 |  | なし | {link}')
        code, out, _ = self.run_main('--check')
        self.assertEqual(code, 1)
        for text in ('状態の値が違う', '守る判断が161字', '同じIDの行が2つ',
                     '台帳に無い', '空の列'):
            self.assertIn(text, out)

    def test_check_rejects_file_without_table(self):
        self.write('管理/実装管理.md', '# 表なし\n')
        self.assertEqual(self.run_main('--check')[0], 1)

    def test_real_documents_pass(self):
        # ジョブの検証で使う写しには docs が入らない。合格とせずスキップにする。
        if not (REAL_DOCS / dc.STATUS_FILE).is_file():
            self.skipTest('docs が無い写しで実行している')
        self.assertEqual(dc.check(REAL_DOCS), [])
        app = Path(dc.__file__).resolve().parents[1]
        self.assertEqual(dc.check_files(REAL_DOCS, app), [])

    def test_missing_product_file_is_named(self):
        app = self.docs / 'app'
        (app / 'studio').mkdir(parents=True)
        (app / 'studio/now.py').write_text('', encoding='utf-8')
        self.write('利用説明/使い方.md',
                   '`studio/now.py` と `local-ai-studio/studio/now.py`\n'
                   '`studio/old.py`（分割前）と `studio/jobs/`、studio/x.py\n')
        self.assertEqual(dc.check_files(self.docs, app),
                         ['利用説明/使い方.md:2: studio/old.py が無い'])


if __name__ == '__main__':
    unittest.main()
