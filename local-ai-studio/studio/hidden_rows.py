# -*- coding: utf-8 -*-
"""一覧から、止めた対象の行を除く（機能別認可設計 §86、設計ID D-01）。

1件ずつの読取は対象ごとの設定で止まるのに、一覧にはその対象の目標や
エラー文が出ていた。§4.1 のとおり、存在も知らせないよう行ごと除く。
"""
from .capability_registry import _known_operations
from .capability_resources import (resource_block_reasons,
                                   resource_confirm_reasons)


def hidden_check(config, operation_id='task.read', known=None, error=None):
    """資源IDの一覧を受け、一覧に出さないなら True を返す関数を作る。

    対象ごとの設定が1つも無ければ None を返し、呼び出し側は何も調べない。
    「毎回確認」の対象も除く。承認していない内容を見せないため。
    """
    dev = (config or {}).get('development')
    if not isinstance(dev, dict) or \
            not dev.get('capability_resource_operations'):
        return None
    operations, cache = _known_operations(), {}

    def check(resource_ids):
        key = tuple(resource_ids)
        if key not in cache:
            cache[key] = any(judge(
                config, operation_id, list(key), operations,
                extra_known=known, known_error=error)
                for judge in (resource_block_reasons,
                              resource_confirm_reasons))
        return cache[key]
    return check
