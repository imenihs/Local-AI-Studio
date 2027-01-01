# 役割: 旧版(v0.6.x)のconfig.jsonを新版の既定値へ取り込む移行用ツール。
# 既存値が勝つマージで、利用者の設定を消さずに新しい既定項目だけを補う。
"""Merge an existing v0.6.x configuration into this release's defaults."""
import argparse,json
from pathlib import Path

from agent.shared_files import write_file
from local_config import merge

# 取り込み前にmodelsが文字列値の辞書であることを検証し、壊れた設定を書き込まない。
# 書き込みは一時ファイル経由の置換で、途中失敗時にconfig.jsonを壊さない。
# 開発系フラグ等の権限設定は移行後に人が見直す前提(完了メッセージでも促す)。
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('backup',type=Path);a=p.parse_args();dst=Path(__file__).resolve().with_name('config.json');old=json.loads(a.backup.read_text(encoding='utf-8-sig'));new=json.loads(dst.read_text(encoding='utf-8-sig'));out=merge(new,old)
    if not isinstance(out,dict) or not isinstance(out.get('models'),dict) or not all(isinstance(v,str) for v in out['models'].values()):raise ValueError('Expected compatible config with string-valued models')
    write_file(dst,json.dumps(out,ensure_ascii=False,indent=2)+'\n');print('Merged existing settings; review development flags before enabling.')
if __name__=='__main__':main()
