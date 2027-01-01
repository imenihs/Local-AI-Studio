# -*- coding: utf-8 -*-
"""候補編集の対象パス検証（許可リスト・拒否リスト・実パス確認）。

ジョブ受付・候補読み取り・親候補引き継ぎの全経路が最初に通る境界。
名前検証（safe_name）と実パス検証（source_path）をここに集約し、
秘密情報・設定・ワークスペース外への到達を一箇所で塞ぐ。
副作用は持たず、判定だけを行う。
"""
import hashlib, re
from pathlib import PurePosixPath

from agent.shared_text import INLINE_SECRET, inline_secret_line, is_secret_path, may_hold_secret

# Editable text sources for any registered project, not only this app.
# 編集許可は拡張子の許可リスト方式。未知のバイナリや実行ファイルを
# 候補へ持ち込ませないための境界であり、追加時は用途を確認すること。
EXTS={'.py','.js','.jsx','.ts','.tsx','.vue','.html','.css','.scss','.md','.json','.txt','.bat','.ps1','.sh',
'.c','.h','.cpp','.hpp','.cs','.java','.kt','.swift','.go','.rs','.rb','.php','.pl','.lua','.sql',
'.yaml','.yml','.toml','.ini','.cfg','.xml','.svg','.rst','.csv'}
SPECIAL_NAMES={'Makefile','Dockerfile'}
# 秘密ファイルは is_secret_path が断る（実行能力設計 §126）。ここに置くのは、
# 秘密ではないが候補編集・読み取りの対象にしない設定・依存物・実行時データ。
DENY={'.git','.venv','venv','node_modules','__pycache__','.localai-work','config.json','ollama','data','uploads','attachments'}
MAX_FILE=200_000
# 候補を作っている途中の状態。終わるまで、差分も中身もそろっていない。
ACTIVE=('queued','running')

class JobInProgress(ValueError):
    """候補を作っている途中なので、まだ答えられない（§98）。

    失敗ではなく、終われば答えられる。待つかどうかを呼び出し側が決められるよう、
    文だけでなく状態も運ぶ。
    """
    def __init__(self,job_id,status):
        super().__init__('候補を作っている途中です。get_development_job で終わったことを確かめてから、やり直してください')
        self.job_id,self.status=job_id,status
    def reply(self):
        return {'error':str(self),'id':self.job_id,'status':self.status}

# 存在しないファイルと上限超過を同一文言で返すと、workspace取り違え
# （例: project側docs/をself側で読む）を「肥大化」と誤認する事故になる
# （2026-12-17タスクJで実際に発生）。判定をここに集約し、原因と次アクションを
# 分けて返す。上限そのものは維持し、docsは分割して上限未満に保つ運用とする。
def require_editable_file(path,name,allow_oversized=False):
    if not path.is_file():
        raise ValueError('File not found in this workspace: '+name
            +' (check the workspace: app files use self, project-root files such as docs/ use project)')
    size=path.stat().st_size
    # 上限超過ファイルのアーカイブ移動は、移動そのものが上限以下への
    # 縮小編集なのに現行サイズで拒否され実行できなかった。決定的
    # パッチで上限以下へ縮小する場合だけ受付を許し（縮小後の
    # サイズ確認は投入側のパッチ事前検証が行う）、際限なく大きな
    # ファイルの読み込みを避けるため許容は上限の5倍までとする。
    if size>MAX_FILE and not (allow_oversized and size<=MAX_FILE*5):
        raise ValueError(f'File too large: {name} is {size} bytes, limit is {MAX_FILE} bytes; split the file or archive old sections')
    return size

# パス検証の第一関門。絶対パス・親参照・隠し要素・Windows予約名・
# 秘密ファイル・設定（config.*）をすべて拒否する。
# ここを通らない名前は、読み取りでも書き込みでも一切扱わない。
def safe_name(name):
    if not isinstance(name,str) or '\\' in name or ':' in name or any(ord(c)<32 for c in name):raise ValueError('Use a relative POSIX file path')
    p=PurePosixPath(name)
    if p.is_absolute() or any(x in ('..','.') or x.startswith('.') or x.lower() in DENY for x in p.parts) or not p.parts or (p.suffix.lower() not in EXTS and p.name not in SPECIAL_NAMES):raise ValueError('File not permitted: '+name)
    if any(x.rstrip(' .')!=x or x.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]} for x in p.parts):raise ValueError('Invalid Windows path')
    if is_secret_path(name) or any(re.match(r'config[.-]',x,re.I) for x in p.parts):raise ValueError('Sensitive file name excluded')
    return p.as_posix()

# 既存回帰テストは「合格させるためにテスト自体を弱める」改変を防ぐため
# 原則保護対象。ただし studio/test_runner.py のような実装モジュールは
# 名前が test_ で始まっても保護対象に含めない（上のdocstring参照）。
def is_regression_test(name):
    """Protected regression tests: test_*.py in tests/ or the app root, not modules like studio/test_runner.py."""
    p=PurePosixPath(name)
    return p.name.startswith('test_') and (len(p.parts)==1 or p.parts[0]=='tests')

# 既存テストの編集許可の目的（CLAUDE.md の安全原則と同じ内容）。自分自身を
# 直すジョブでは CLAUDE.md が対象フォルダの外にあり、モデルへ渡らない。
# テストを対象に含むジョブでは、この文を全工程の指示に足す。
TEST_EDIT_RULE=('テストの編集は、必要なテストの作成と、仕様の変更に合わせた書き直しのためだけに行う。'
                'テストを合格させることだけを目的に、期待値・検査内容・対象を書き換えない。'
                '製品側の不具合で失敗しているなら、テストではなく製品側を直す。')

# 名前検証だけでは不十分なため、実パスが root 配下に収まることと、
# 途中にシンボリックリンクが無いことを確認する。リンク経由で
# ワークスペース外や秘密ファイルへ抜ける経路を塞ぐため。
def source_path(root,name):
    p=root/safe_name(name)
    if not p.resolve().is_relative_to(root.resolve()) or any(x.is_symlink() for x in [p,*p.parents] if x!=root and x.is_relative_to(root)):raise ValueError('Symlink or external path excluded')
    return p

# 名前に token や password が付くソースは、値が直接書かれていないときだけ読ませる。
# 元のフォルダから読む所で使う。候補の中身は、ここを通った後のもの。
def require_no_inline_secret(path,name):
    if not may_hold_secret(name) or not path.is_file():return
    line=inline_secret_line(name,path.read_text(encoding='utf-8',errors='replace'))
    if line:raise ValueError(INLINE_SECRET%line+': '+name)

def digest(raw):return hashlib.sha256(raw).hexdigest()

DETERMINISTIC_MODE='deterministic_patch'
PATCH_MODES=('patch',DETERMINISTIC_MODE)
