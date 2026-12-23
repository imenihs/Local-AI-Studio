# -*- coding: utf-8 -*-
"""本人が承認した操作を実行している間だけ立てる目印（§85、D-02）。

「毎回確認」の対象かどうかは、入口だけでなく、Gitの実行の直前にも見る。
承認された実行までそこで止めないよう、承認した操作IDをここに置く。
立てるのは承認窓口（approvals.py）だけで、引数やモデルの出力からは立たない。
操作IDごとに分け、承認していない別の操作は通さない。
"""
from contextlib import contextmanager
from contextvars import ContextVar

_approved = ContextVar('approved_operations', default=frozenset())


class ApprovalNeeded(ValueError):
    """承認がまだ無いので、ここから先を実行できない。"""

    def __init__(self, operation_id, reasons):
        super().__init__('共通判定で停止: ' + '; '.join(reasons))
        self.operation_id = operation_id


def is_approved(operation_id):
    return operation_id in _approved.get()


@contextmanager
def approved_operation(operation_id):
    token = _approved.set(_approved.get() | {operation_id})
    try:
        yield
    finally:
        _approved.reset(token)
