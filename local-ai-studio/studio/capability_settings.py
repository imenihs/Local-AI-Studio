# 許可の設定の読み取り・変更・差分（機能別認可設計 §79、設計ID N-02）。
# 判定そのものは capability_registry / resources / principals が正本。ここは
# その4つの設定を「1行に1つの決まり」として読み書きする。扱うのは拒否と
# 確認だけで、許可を増やす値は書かない。
"""Read and edit capability deny/confirm rules without touching a grant."""
import copy
import hashlib
import json
from datetime import datetime, timezone

from . import capability_labels as labels
from .capability_registry import (_EXTRA_OPERATIONS, _effective_map,
                                  _gate_mode, authorize_operation,
                                  descriptors)
from .capability_resources import (_until_state, confirm_value,
                                   is_known_resource,
                                   parse_git_rule)
from .permission_status import parse_deadline, permission_status, until_text
from .permission_switches import read_switches
from .permission_switches import state as switch_state

# 範囲 → development の下の設定キー。
SCOPE_KEYS = {'feature': 'capability_features',
              'operation': 'capability_operations',
              'resource': 'capability_resource_operations',
              'principal': 'capability_principal_operations'}
_NESTED = ('resource', 'principal')
# 「毎回確認」を選べる範囲（§85）。機能は、承認を待てない操作も含むので外す。
CONFIRM_SCOPES = ('operation', 'resource', 'principal')
MAX_CHANGES = 100


class CapabilitySettingsError(ValueError):
    """画面にそのまま出す、許可の設定のエラー。"""


def feature_of():
    """操作ID → 機能ID。判定で使う登録表から作る。"""
    found = {row['operation_id']: row['feature_id'] for row in descriptors()}
    found.update(_EXTRA_OPERATIONS)
    return found


def _maps(config):
    development = (config or {}).get('development')
    development = development if isinstance(development, dict) else {}
    return {key: development.get(key) for key in SCOPE_KEYS.values()}


def revision(config):
    """拒否の設定とスイッチの版。別の画面や手作業での変更に気付くために使う。"""
    return hashlib.sha256(json.dumps(
        [_maps(config), switch_state(config)], sort_keys=True, ensure_ascii=False,
        default=str).encode('utf-8')).hexdigest()


class Targets:
    """選べる対象と、その表示名。未知の名前の見分けにも使う。"""

    def __init__(self, resources=(), principals=(), names=None, error=None,
                 git=()):
        self.resources = sorted(set(resources))
        self.names = dict(names or {})
        self.principals = list(labels.SERVICES) + sorted(
            p for p in set(principals) if p not in labels.SERVICES)
        self.error = error
        # リポジトリごとの登録名・ブランチ・リモート（§80）。
        self.git = list(git)

    def missing_git_name(self, target):
        """今のリポジトリに無いブランチ・リモートか。書き間違いを知らせる。"""
        rule = parse_git_rule(target)
        for row in self.git if rule else ():
            if rule[1].partition(':')[2] in row['names']:
                listed = row['branches' if rule[0] == 'branch' else 'remotes']
                return not row['error'] and rule[2].casefold() not in {
                    name.casefold() for name in listed}
        return False

    def label(self, scope, target):
        if scope == 'resource':
            return labels.resource_label(target, self.names)
        if scope == 'principal':
            if target in labels.SERVICES:
                return labels.SERVICES[target]
            return f'利用者「{self.names[target]}」' \
                if target in self.names else str(target)
        return str(target)


def _read_value(value, scope, now=None):
    """設定値1つを (効き方, 期限, 状態) に読む。判定側と同じ関数を使う。"""
    if value is False:
        return 'deny', None, 'active'
    if value is True:
        return 'none', None, 'noop'
    if scope in CONFIRM_SCOPES and confirm_value(value) is not None:
        state, until = confirm_value(value, now=now)
        return 'confirm', until, state
    if isinstance(value, dict):
        state, until = _until_state(value, now=now)
        return 'deny', until, state
    return 'deny', None, 'invalid'


def _known(rule, targets, features):
    if rule['scope'] == 'feature':
        return rule['target'] in set(features.values())
    if rule['operation_id'] is not None \
            and rule['operation_id'] not in features:
        return False
    if rule['scope'] == 'resource':
        return is_known_resource(rule['target'], targets.resources) or bool(
            targets.error and str(rule['target']).startswith('agent:'))
    if rule['scope'] == 'principal':
        # 一覧を読めないときは、消えた利用者だと決めつけない。
        return rule['target'] in targets.principals or bool(targets.error)
    return True


def rule_key(scope, target, operation_id):
    """1行分の目印。画面の JSON.stringify と同じ文字列にする。"""
    return json.dumps([scope, target, operation_id], ensure_ascii=False,
                      separators=(',', ':'))


def read_rules(config, targets, now=None):
    """4つの設定を、1行に1つの決まりへ並べる。"""
    features, rules = feature_of(), []

    def add(scope, target, operation_id, value, broken=False):
        effect, until, state = ('deny', None, 'invalid') if broken \
            else _read_value(value, scope, now=now)
        rule = {'key': rule_key(scope, target, operation_id), 'scope': scope,
                'target': target, 'operation_id': operation_id,
                'effect': effect, 'until': until, 'state': state}
        if not broken and not _known(rule, targets, features):
            rule['state'] = 'unknown'
        rule['label'] = _rule_label(rule, targets)
        rules.append(rule)

    for scope, key in SCOPE_KEYS.items():
        values = _maps(config)[key]
        if values is None:
            continue
        if not isinstance(values, dict):
            add(scope, None, None, values, broken=True)
            continue
        for name in sorted(values, key=str):
            value = values[name]
            if scope == 'feature':
                add(scope, name, None, value)
            elif scope == 'operation':
                add(scope, None, name, value)
            elif not isinstance(value, dict):
                add(scope, name, None, value, broken=True)
            else:
                for operation_id in sorted(value, key=str):
                    add(scope, name, operation_id, value[operation_id])
    return rules


_SCOPE_NAMES = {'feature': '機能', 'operation': '操作', 'resource': '対象',
                'principal': '利用者・入口'}


def _rule_label(rule, targets):
    """どこの何の決まりかを、人が読める形にする。"""
    scope, target = rule['scope'], rule['target']
    operation = rule['operation_id']
    if target is None and operation is None:
        return f'{_SCOPE_NAMES[scope]}ごとの設定の全体'
    if scope == 'feature':
        return f'機能「{labels.feature_label(target)}」の全部'
    if scope == 'operation':
        return f'「{labels.operation_label(operation)}」'
    where = targets.label(scope, target)
    return where + ('の全部' if operation is None
                    else f'の「{labels.operation_label(operation)}」')


def confirm_available(operation_id):
    """「毎回確認」にしたとき、承認を待つしくみがある操作か（§72）。"""
    return operation_id in labels.APPROVABLE_WITHOUT_ALIAS or any(
        row['operation_id'] == operation_id for row in descriptors())


def _check_operation(scope, target, operation_id, effect, features):
    """選んでも効かない組み合わせを、理由を付けて止める。"""
    if operation_id not in features:
        raise CapabilitySettingsError(f'知らない操作です: {operation_id}')
    name = labels.operation_label(operation_id)
    if operation_id in labels.ALWAYS_ON:
        raise CapabilitySettingsError(
            f'「{name}」は止められません。設定を間違えたときに、'
            '原因を確かめるために使います')
    if operation_id in labels.NO_ENTRY:
        raise CapabilitySettingsError(
            f'「{name}」には、まだ使う入口がありません')
    if scope == 'resource':
        kind = target.partition(':')[0]
        if operation_id not in labels.RESOURCE_OPERATIONS.get(kind, ()):
            raise CapabilitySettingsError(
                f'{labels.RESOURCE_KINDS.get(kind, kind)}ごとに'
                f'「{name}」は止められません。この操作は、対象を分けずに'
                '判定します。操作の範囲で止めてください')
    if effect == 'confirm' and not confirm_available(operation_id):
        raise CapabilitySettingsError(
            f'「{name}」には、承認を待つしくみがありません。'
            '「止める」を選んでください')


def _new_value(change, now=None):
    """追加・上書きする値を、判定側が読む形で返す。"""
    effect, until = change.get('effect'), change.get('until')
    if effect not in ('deny', 'confirm'):
        raise CapabilitySettingsError(
            '効き方は「止める」か「毎回確認」を選んでください')
    if effect == 'confirm' and change['scope'] not in CONFIRM_SCOPES:
        raise CapabilitySettingsError(
            '「毎回確認」は、機能をまとめた設定では選べません。'
            '操作を1つずつ選んでください')
    if until in (None, ''):
        return False if effect == 'deny' else 'confirm'
    text = read_until(until, now=now)
    return {'until': text} if effect == 'deny' \
        else {'effect': 'confirm', 'until': text}


def read_until(until, now=None):
    """画面から来た期限を、保存する形にする。"""
    expired, invalid = parse_deadline(until, now=now) \
        if isinstance(until, str) else (False, True)
    if invalid:
        raise CapabilitySettingsError('期限の日時を読み取れません')
    if expired:
        raise CapabilitySettingsError(
            '期限が過ぎています。これから先の日時を選んでください')
    # 保存する時刻には必ず時差を付ける。読む環境で意味が変わらないように。
    return datetime.fromisoformat(until.strip().replace('Z', '+00:00')) \
        .astimezone().isoformat(timespec='seconds')


def _change_fields(change):
    if not isinstance(change, dict) or \
            change.get('action') not in ('set', 'remove') or \
            change.get('scope') not in SCOPE_KEYS:
        raise CapabilitySettingsError('変更の形式が正しくありません')
    target, operation = change.get('target'), change.get('operation_id')
    if any(v is not None and not isinstance(v, str)
           for v in (target, operation)):
        raise CapabilitySettingsError('変更の形式が正しくありません')
    return change['scope'], target, operation


def apply_changes(maps, changes, targets, now=None):
    """変更だけを4つの設定へ適用し、新しい設定を返す。

    触らない行は、不正な値や未知の名前も含めてそのまま残す。`true` も
    許可ではなく無操作なので、書き換えずに残す。
    """
    if not isinstance(changes, list) or not 1 <= len(changes) <= MAX_CHANGES:
        raise CapabilitySettingsError(
            f'変更は1〜{MAX_CHANGES}件で指定してください')
    result, features = copy.deepcopy(maps), feature_of()
    for change in changes:
        scope, target, operation = _change_fields(change)
        key = SCOPE_KEYS[scope]
        if change['action'] == 'remove':
            _remove(result, key, scope, target, operation)
            continue
        value = _new_value(change, now=now)
        if scope == 'feature':
            if target not in set(features.values()) or operation is not None:
                raise CapabilitySettingsError(f'知らない機能です: {target}')
        else:
            if scope == 'operation' and target is not None:
                raise CapabilitySettingsError('変更の形式が正しくありません')
            if scope == 'resource' and not is_known_resource(
                    target, targets.resources):
                if str(target).startswith(('branch:', 'remote:')):
                    raise CapabilitySettingsError(
                        'Gitの名前として使えないか、作業フォルダーが登録'
                        f'されていません: {target}')
                raise CapabilitySettingsError(f'知らない対象です: {target}')
            if scope == 'principal' and target not in targets.principals:
                raise CapabilitySettingsError(
                    f'知らない利用者・入口です: {target}')
            _check_operation(scope, target, operation, change['effect'],
                             features)
        values = result.get(key)
        if values is None:
            values = result[key] = {}
        inner = values if not isinstance(values, dict) or \
            scope not in _NESTED else values.setdefault(target, {})
        if not isinstance(inner, dict):
            raise CapabilitySettingsError(
                '設定ファイルの書き方が壊れています。「今の設定」に出ている'
                '壊れた行を先に外してください')
        inner[target if scope == 'feature' else operation] = value
    return result


def _remove(result, key, scope, target, operation):
    missing = CapabilitySettingsError(
        '外そうとした設定が、もうありません。読み込み直してください')
    values = result.get(key)
    if target is None and operation is None:
        # 設定の全体が壊れているときだけ、まとめて消せる。
        if values is None or isinstance(values, dict):
            raise missing
        result[key] = None
        return
    if not isinstance(values, dict):
        raise missing
    if scope in _NESTED:
        inner = values.get(target)
        if operation is None:
            if target not in values or isinstance(inner, dict):
                raise missing
            del values[target]
        else:
            if not isinstance(inner, dict) or operation not in inner:
                raise missing
            del inner[operation]
            if not inner:
                del values[target]
    else:
        name = target if scope == 'feature' else operation
        if name not in values:
            raise missing
        del values[name]
    if not values:
        result[key] = None


def with_maps(config, maps):
    """4つの設定だけを差し替えた設定（差の計算用の写し）を返す。"""
    config = dict(config or {})
    development = config.get('development')
    development = dict(development) if isinstance(development, dict) else {}
    for key, value in maps.items():
        if value is None:
            development.pop(key, None)
        else:
            development[key] = value
    config['development'] = development
    return config


def _effect_text(rule):
    if rule is None or rule['state'] in ('expired', 'noop', 'unknown'):
        return '制限なし'
    if rule['state'] == 'invalid':
        return '止める（値が正しくない）'
    text = '毎回確認' if rule['effect'] == 'confirm' else '止める'
    return text + (f'（{until_text(rule["until"])} まで）'
                   if rule['until'] else '')


def _strength(rule):
    """制限の強さ。弱くなる変更に注記を付けるために比べる。"""
    text = _effect_text(rule)
    return 0 if text == '制限なし' else 1 if text.startswith('毎回') else 2


def _still_blocked(config, rule):
    """この行を外しても、ほかの設定で止まったままか。"""
    if rule['operation_id'] is None or rule['state'] == 'unknown':
        return False
    decision = authorize_operation(
        config, rule['operation_id'],
        [rule['target']] if rule['scope'] == 'resource' else [],
        extra_known_resources=[rule['target']],
        principal_ids=[rule['target']]
        if rule['scope'] == 'principal' else [])
    return not decision['allowed'] and not decision['confirmation_required']


def describe_changes(before, after, targets, now=None):
    """保存ボタンの横に出す変更点。変わらない行は出さない。"""
    old = {r['key']: r for r in read_rules(before, targets, now=now)}
    new = {r['key']: r for r in read_rules(after, targets, now=now)}
    rows = []
    for key in sorted(set(old) | set(new)):
        was, now_rule = old.get(key), new.get(key)
        same = was and now_rule and (
            was['effect'], was['until'], was['state']) == (
            now_rule['effect'], now_rule['until'], now_rule['state'])
        if same:
            continue
        rule = now_rule or was
        note, level = '', ''
        if _strength(now_rule) < _strength(was):
            if _still_blocked(after, rule):
                note = 'ほかの設定で止まったままです'
            else:
                note, level = 'できることが増えます', 'grant'
        elif _strength(now_rule) == _strength(was) == 0:
            note = '動作は変わりません'
        elif now_rule and targets.missing_git_name(rule['target']):
            note = '今のリポジトリに無い名前です。書き間違いでないか確かめてください'
        rows.append({'key': key, 'label': rule['label'],
                     'text': f'{_effect_text(was)} → '
                             f'{_effect_text(now_rule)}'
                             if now_rule or not was or _strength(was)
                             else '一覧から消す',
                     'note': note, 'level': level})
    return rows


def _gate_note(rows, config):
    """MCPの入口が、この画面とは別の許可で閉じているときの説明。"""
    gated = [row for row in rows if _gate_mode(row) == 'all']
    if not gated or len(gated) != len(rows):
        return ''
    effective, _ = _effective_map(config)
    names = {f"{r['scope']}:{r['key']}": r['label']
             for r in permission_status(config)}
    names['development.remote:agent_enabled'] = 'エージェント方式'
    closed = [[names.get(gate, gate) for gate in row['gates']
               if not effective.get(gate)] for row in gated]
    if not all(closed):
        return ''
    needed = sorted({name for group in closed for name in group})
    return 'MCPからは使えません（「' + '」「'.join(needed) + '」を許可していません）'


def operation_states(config, rules):
    """操作ごとの今の効き方と理由。画面の一覧に使う。"""
    active = [r for r in rules if r['state'] in ('active', 'invalid')]
    aliases = {}
    for row in descriptors():
        aliases.setdefault(row['operation_id'], []).append(row)
    out = []
    for operation_id, feature_id in sorted(feature_of().items()):
        reasons, state = [], 'open'
        fixed = operation_id in labels.ALWAYS_ON
        for rule in [] if fixed else active:
            whole = rule['target'] is None and rule['operation_id'] is None
            # 対象や利用者ごとの設定が壊れていると、その範囲の全操作が止まる。
            hits = whole or rule['operation_id'] == operation_id or (
                rule['scope'] == 'feature' and rule['target'] == feature_id
            ) or (rule['scope'] in _NESTED and rule['operation_id'] is None)
            if not hits:
                continue
            # 利用者ごとの設定の全体が壊れていると、全員が止まる（§67）。
            everyone = rule['scope'] in ('feature', 'operation') or (
                whole and rule['scope'] == 'principal')
            # 強いものを残す。止める > 全員が毎回確認 > 一部だけの制限。
            if everyone and rule['effect'] == 'deny':
                state = 'stopped'
            elif everyone and state != 'stopped':
                state = 'confirm'
            elif state not in ('stopped', 'confirm'):
                state = 'partial'
            reasons.append(_reason(rule))
        gate = _gate_note(aliases.get(operation_id, []), config)
        if gate:
            reasons.append(gate)
        if fixed:
            reasons = ['状態の確認に使うので、止められません']
        elif operation_id in labels.NO_ENTRY:
            state, reasons = 'none', ['まだ使う入口がありません']
        out.append({
            'id': operation_id, 'label': labels.operation_label(operation_id),
            'feature_id': feature_id,
            'feature_label': labels.feature_label(feature_id),
            'state': state, 'reasons': reasons,
            'settable': not fixed and operation_id not in labels.NO_ENTRY,
            'confirmable': confirm_available(operation_id)})
    return out


def _reason(rule):
    if rule['state'] == 'invalid':
        return f'{rule["label"]}の値が正しくないので止めています'
    verb = 'は毎回確認します' if rule['effect'] == 'confirm' \
        else 'を止めています'
    return rule['label'] + verb + (
        f'（{until_text(rule["until"])} まで）' if rule['until'] else '')


def build_view(saved, effective, targets):
    """画面1枚分。savedはファイルの設定、effectiveは今効いている設定。"""
    rules = read_rules(saved, targets)
    live = read_rules(effective, targets)
    for rule in rules:
        rule['text'] = _effect_text(rule)
    return {
        'revision': revision(saved), 'rules': rules,
        'switches': read_switches(saved),
        # 手で書き換えたファイルは、保存か再起動まで効かない。
        'file_differs': revision(saved) != revision(effective),
        'operations': operation_states(effective, live),
        'features': [{'id': key, 'label': labels.feature_label(key)}
                     for key in sorted(set(feature_of().values()))],
        'resources': [
            {'id': item, 'label': targets.label('resource', item),
             'operations': sorted(labels.RESOURCE_OPERATIONS.get(
                 item.partition(':')[0], ()))}
            for item in targets.resources],
        'git': [{**row, 'label': labels.RESOURCE_KINDS['workspace'] + ''.join(
            f'「{name}」' for name in row['names'])} for row in targets.git],
        'git_operations': {
            kind: sorted(labels.RESOURCE_OPERATIONS[kind])
            for kind in ('branch', 'remote')},
        'principals': [{'id': item, 'label': targets.label('principal', item)}
                       for item in targets.principals],
        'target_error': targets.error,
        'server_time': datetime.now(timezone.utc).isoformat(
            timespec='seconds')}
