# -*- coding: utf-8 -*-
"""許可のスイッチを、画面から読み書きする（機能別認可設計 §79、設計ID N-02）。

何を許すかを決めるのは人で、ここはその値を1つずつ切り替えるだけ。切り替えた
ものだけを書き、ほかのスイッチ・拒否の設定・手で書いた値には触らない。
判定は permission_status と各ゲートが正本。
"""
import copy

from .permission_labels import SWITCHES
from .permission_status import (permission_deadline, permission_status,
                                until_text)

SCOPE = 'switch'
_PLACES = {key: scope for key, scope, *_ in SWITCHES}


def _dict(value):
    return value if isinstance(value, dict) else {}


def read_switches(config):
    """画面に並べる順で、今の値と、許可したのに使えない理由を返す。"""
    development = _dict(_dict(config).get('development'))
    status = {(row['scope'], row['key']): row
              for row in permission_status(config)}
    rows = []
    for key, scope, group, label, note in SWITCHES:
        row = status[(scope, key)]
        until, blocked, _ = permission_deadline(development, key)
        rows.append({
            'key': key, 'group': group, 'label': label, 'note': note,
            'on': row['configured'], 'effective': row['effective'],
            'until': until,
            # 期限の読み違いを防ぐため、表示の時刻はサーバーが作る。
            'until_text': until_text(until) if until and not blocked else '',
            'reason': '' if row['effective'] or not row['configured']
            else row['reason']})
    return rows


def state(config):
    """設定の版に入れる値。別の画面や手作業での変更に気付くために使う。"""
    return [[r['key'], r['on'], r['until']] for r in read_switches(config)]


def apply_switches(config, changes, read_until):
    """変更を重ねた設定の写しを返す。読めない変更は ValueError。

    read_until は、画面から来た期限を保存する形にする関数。
    """
    config = copy.deepcopy(_dict(config))
    development = config['development'] = _dict(config.get('development'))
    for change in changes:
        key, on = change.get('target'), change.get('on')
        if key not in _PLACES or type(on) is not bool \
                or change.get('action') != 'set' \
                or change.get('operation_id') is not None:
            raise ValueError('変更の形式が正しくありません')
        holder = development
        if _PLACES[key] == 'development.remote':
            holder = development['remote'] = _dict(development.get('remote'))
        holder[key] = on
        # 切り替えたら、前の期限は残さない。残すと、許可し直しても
        # 期限切れのままになる。
        limits = {name: value for name, value in _dict(
            development.get('permission_until')).items() if name != key}
        if on and change.get('until') not in (None, ''):
            limits[key] = read_until(change['until'])
        development['permission_until'] = limits or None
    return config


def stored_values(local, after, changes):
    """config.local.json の development へ書く分だけを返す。"""
    values, development = {}, _dict(after.get('development'))
    for change in changes:
        key = change['target']
        if _PLACES[key] == 'development':
            values[key] = development[key]
        else:
            remote = values.setdefault(
                'remote', dict(_dict(local.get('remote'))))
            remote[key] = development['remote'][key]
    if changes:
        values['permission_until'] = development.get('permission_until')
    return values


def _text(row):
    if not row['on']:
        return '禁止'
    if row['until_text']:
        return '許可（%s まで）' % row['until_text']
    return '許可（期限切れ）' if row['until'] else '許可'


def describe_switches(before, after):
    """保存ボタンの横に出す変更点。変わらないものは出さない。"""
    rows = []
    for was, now in zip(read_switches(before), read_switches(after)):
        if (was['on'], was['until']) == (now['on'], now['until']):
            continue
        note, level = '', ''
        if now['on'] and now['reason']:
            note = now['reason']
        elif now['effective'] and not was['effective']:
            note, level = 'できることが増えます', 'grant'
        rows.append({'key': SCOPE + ':' + now['key'], 'label': now['label'],
                     'text': _text(was) + ' → ' + _text(now),
                     'note': note, 'level': level})
    return rows
