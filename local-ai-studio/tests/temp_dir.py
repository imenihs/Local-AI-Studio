# -*- coding: utf-8 -*-
"""検査用の一時フォルダ。外のプログラムが一瞬つかんだファイルは、待って消し直す。

作ったばかりの config.json を、ウイルス対策などが読んでいる間は消せない
（WinError 32）。エラーを無視すると、製品側の閉じ忘れも見えなくなる。
2秒待っても消せないときは、これまでどおり失敗にする。
"""
import tempfile
import time


class TempDir(tempfile.TemporaryDirectory):
    def cleanup(self, wait_seconds=2.0):
        end = time.monotonic() + wait_seconds
        while True:
            try:
                return super().cleanup()
            except PermissionError:
                if time.monotonic() >= end:
                    raise
                time.sleep(0.05)
