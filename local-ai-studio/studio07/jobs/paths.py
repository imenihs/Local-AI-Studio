# -*- coding: utf-8 -*-
"""候補編集の対象パス検証（許可リスト・拒否リスト・実パス確認）。

ジョブ受付・候補読み取り・親候補引き継ぎの全経路が最初に通る境界。
名前検証（safe_name）と実パス検証（source_path）をここに集約し、
秘密情報・設定・ワークスペース外への到達を一箇所で塞ぐ。
副作用は持たず、判定だけを行う。
"""
import hashlib, re
from pathlib import PurePosixPath

# Editable text sources for any registered project, not only this app.
# 編集許可は拡張子の許可リスト方式。未知のバイナリや実行ファイルを
# 候補へ持ち込ませないための境界であり、追加時は用途を確認すること。
EXTS={'.py','.js','.jsx','.ts','.tsx','.vue','.html','.css','.scss','.md','.json','.txt','.bat','.ps1','.sh',
'.c','.h','.cpp','.hpp','.cs','.java','.kt','.swift','.go','.rs','.rb','.php','.pl','.lua','.sql',
'.yaml','.yml','.toml','.ini','.cfg','.xml','.svg','.rst','.csv'}
SPECIAL_NAMES={'Makefile','Dockerfile'}
# 秘密情報・設定・実行時データは名前の時点で全面拒否する。config.json や
# api-key.txt、.env 等を候補編集・読み取りの対象にしないための防壁。
DENY={'.git','.venv','venv','node_modules','__pycache__','.localai-work','api-key.txt','config.json','config.local.json','start.local.bat','chats.sqlite3','ollama','data','secrets','credentials','.env','uploads','attachments'}
MAX_FILE=200_000

# パス検証の第一関門。絶対パス・親参照・隠し要素・Windows予約名・
# 秘密情報を示す名前（secret/token/password 等）をすべて拒否する。
# ここを通らない名前は、読み取りでも書き込みでも一切扱わない。
def safe_name(name):
    if not isinstance(name,str) or '\\' in name or ':' in name or any(ord(c)<32 for c in name):raise ValueError('Use a relative POSIX file path')
    p=PurePosixPath(name)
    if p.is_absolute() or any(x in ('..','.') or x.startswith('.') or x.lower() in DENY for x in p.parts) or not p.parts or (p.suffix.lower() not in EXTS and p.name not in SPECIAL_NAMES):raise ValueError('File not permitted: '+name)
    if any(x.rstrip(' .')!=x or x.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]} for x in p.parts):raise ValueError('Invalid Windows path')
    if any(re.search(r'(secret|credential|api[-_]?key|password|token|^config[.-])',x,re.I) for x in p.parts):raise ValueError('Sensitive file name excluded')
    return p.as_posix()

# 既存回帰テストは「合格させるためにテスト自体を弱める」改変を防ぐため
# 原則保護対象。ただし studio07/test_runner.py のような実装モジュールは
# 名前が test_ で始まっても保護対象に含めない（上のdocstring参照）。
def is_regression_test(name):
    """Protected regression tests: test_*.py in tests/ or the app root, not modules like studio07/test_runner.py."""
    p=PurePosixPath(name)
    return p.name.startswith('test_') and (len(p.parts)==1 or p.parts[0]=='tests')

# 名前検証だけでは不十分なため、実パスが root 配下に収まることと、
# 途中にシンボリックリンクが無いことを確認する。リンク経由で
# ワークスペース外や秘密ファイルへ抜ける経路を塞ぐため。
def source_path(root,name):
    p=root/safe_name(name)
    if not p.resolve().is_relative_to(root.resolve()) or any(x.is_symlink() for x in [p,*p.parents] if x!=root and x.is_relative_to(root)):raise ValueError('Symlink or external path excluded')
    return p

def digest(raw):return hashlib.sha256(raw).hexdigest()

DETERMINISTIC_MODE='deterministic_patch'
PATCH_MODES=('patch',DETERMINISTIC_MODE)
