"""テスト全体の見張り: 稼働中のデータを書き換えるテストを、その場で失敗させる。

本体の app.py は、読み込むだけで DB に表を足し、動いている作業を「再起動で中断」に
書き換える。作業フォルダは稼働版と同じ場所なので、写しを使わずに読み込んだテストは
稼働中の記録を変えてしまう（2026-12-24 に見つけた）。気を付けるだけでは防げないため、
開こうとした時点で止める。子プロセスまでは見ないので、起動する側が写しを渡すこと。
"""
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


_DB = _norm(_ROOT / 'chats.sqlite3')
_FILES = {_DB, *(_norm(_ROOT / n) for n in (
    'api-key.txt', 'config.json', 'config.local.json'))}
_DIRS = tuple(_norm(p) + os.sep for p in (
    _ROOT / '.localai-work', _ROOT.parent / 'runtime'))
_WRITE = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def is_live(path):
    """稼働版が使っているファイルなら True。"""
    if not isinstance(path, (str, bytes, os.PathLike)):
        return False    # 開き直したファイル番号など
    name = _norm(os.fsdecode(path))
    return name in _FILES or name.startswith(_DIRS)


def _watch(event, args):
    if event == 'sqlite3.connect':
        name = os.fsdecode(args[0]) if isinstance(
            args[0], (str, bytes, os.PathLike)) else ''
        if name.startswith('file:'):
            name = name[5:].split('?')[0]
        if name and _norm(name) == _DB:
            raise PermissionError('テストから稼働中のDBは開けません。写しを使ってください')
    elif event == 'open' and isinstance(args[2], int) and args[2] & _WRITE:
        if is_live(args[0]):
            raise PermissionError(
                'テストから稼働中のファイルは書けません。写しを使ってください: %s'
                % os.path.basename(os.fsdecode(args[0])))


sys.addaudithook(_watch)
