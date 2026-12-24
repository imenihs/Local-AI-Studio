# -*- coding: utf-8 -*-
"""画面の文に、次の行動が変わらない説明を書かない（R-02、画面の配置「画面の文の決め方」）。

「できませんでした」の後ろに、入力が残っている・名前はそのまま、のような説明を
足すと、読む量だけが増えて理由が埋もれる。増え直さないように形で止める。
"""
import pathlib
import re
import unittest

STATIC = pathlib.Path(__file__).resolve().parents[1] / 'static'
# 判断が変わるので残す文。新しい未コミット変更と、画面のコミット対象が違うことを知らせる。
ALLOWED = ('編集中のコミット対象はそのままです（未コミット変更と異なる場合があります）',)
UNCHANGED = re.compile(
    r'(?:入力|内容|下書き|変更|選択|資料|チャット|一覧|履歴|差分|要約|名前|状態|添付)'
    r'[^。\'"`]{0,12}(?:そのままです|残っています|残しています|に残ります)')
RESTATED = re.compile(
    r'(?:はまだ表示できていません|は(?:変更|削除|保存|添付|投入)されていません)。')
RETRY_ONLY = re.compile(r'(?:^|[。\'"`])もう一度(?:押して|操作して)?(?:再試行|送信)してください')
# 計画を中止した後に、稼働版を戻す作業が要るかどうかの判断に使う。
RESTATED_ALLOWED = ('稼働版は変更されていません。',)


class UiMessagesTest(unittest.TestCase):
    def lines(self):
        for path in sorted(STATIC.glob('*')):
            if path.suffix not in ('.js', '.html') or path.name == 'tex-svg.js':
                continue
            for number, line in enumerate(
                    path.read_text(encoding='utf-8').splitlines(), 1):
                if line.strip().startswith(('//', '*', '/*')):
                    continue
                for text in ALLOWED + RESTATED_ALLOWED:
                    line = line.replace(text, '')
                yield f'{path.name}:{number}', line

    def test_no_text_that_does_not_change_the_next_action(self):
        found = [f'{where} {match.group()}' for where, line in self.lines()
                 for rule in (UNCHANGED, RESTATED, RETRY_ONLY)
                 for match in rule.finditer(line)]
        self.assertEqual(found, [])

    def test_rules_catch_the_removed_text(self):
        # 規則が空振りしていないこと。
        for text, rule in (("'。入力内容は残っています。'", UNCHANGED),
                           ("'。名前はそのままです。'", UNCHANGED),
                           ("'。一覧はまだ表示できていません。'", RESTATED),
                           ("'。もう一度押して再試行してください。'", RETRY_ONLY)):
            self.assertRegex(text, rule)


if __name__ == '__main__':
    unittest.main()
