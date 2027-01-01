"""ファイルを、途中の状態を見せずに書き換える。Studio と常駐エージェントで、この1つを使う。

別々に持つと、片方だけが、使用中のファイルを待たずに失敗する。対象PCで動くので、
標準ライブラリだけを使い、ほかの自作モジュールを import しない。
"""
import os
import tempfile
import time
from pathlib import Path

# 他のプログラム（ウイルス対策・バックアップ等）がファイルを開いている間、
# Windows は読取や置換を一時的に断る。すぐ放されるのが普通なので、合計1秒まで
# 待つ。イベントループ上でも保存するため、それ以上は待たずにエラーにする。
SHARING_WAIT_SECONDS = 1.0


def wait_sharing(action, seconds=None):
    """使用中で断られたら、少し待ってやり直す。"""
    limit = SHARING_WAIT_SECONDS if seconds is None else seconds
    deadline, pause = time.monotonic() + limit, 0.005
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() + pause > deadline:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 0.1)


def write_file(path, data, mode=None, seconds=None):
    """同じフォルダの一時ファイルに書いてから置き換える。文字は UTF-8 にする。

    一時ファイルは排他で作るので、仕込まれたリンクを辿らない。名前は元の名前で
    始め、秘密の除外（名前で判定）が書きかけにも効くようにする。
    """
    path = Path(path)
    raw = data.encode('utf-8') if isinstance(data, str) else data
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=str(path.parent),
                                prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(raw)
        if mode is not None:
            os.chmod(temp, mode)
        wait_sharing(lambda: os.replace(temp, path), seconds)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
