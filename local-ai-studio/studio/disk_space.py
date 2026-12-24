# -*- coding: utf-8 -*-
"""まとまった量を書く前に、ディスクの空きを確かめる（自律作業設計 §5.1）。"""
import shutil

GB = 1000 ** 3
# 書いた後にも残しておく空き容量。DBやログの書込を止めないため。
FREE_MARGIN_BYTES = 1 * GB


def require_free_space(folder, size, what):
    """空きが足りなければ、書き始める前に断る。"""
    needed = size + FREE_MARGIN_BYTES
    free = shutil.disk_usage(folder).free
    if free < needed:
        raise ValueError(
            '%s: 保存先の空き容量が足りません（空き %.1f GB、必要 %.1f GB）。'
            '不要なファイルを片付けてください'
            % (what, free / GB, needed / GB))
