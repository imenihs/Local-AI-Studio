# 主体×操作の明示拒否（CAPABILITY_AUTH_DESIGN §8・§67、設計ID D-01）。
# 主体別grantの既存等価部分として、特定の主体に対する特定の操作
# だけを共通判定で止める。未設定・定義なしは既存実効の維持であり、
# 定義の欠如を拒否と解釈しない。trueは新規付与ではなく無操作で、
# 既存のカテゴリ・割当・所有者判定が正である。主体は認証済み主体
# からサーバが導出し、呼出し本文からは受け入れない。
# §70でconfirm付与（"confirm"・期限付きconfirm）を足す。
# allow付与・範囲承認は後続スライスで置き換える。
"""Principal-scoped explicit deny for the common authorization check."""
from contextlib import contextmanager
from contextvars import ContextVar

from .capability_resources import _until_state
from .ownership import INTERNAL, Scope
from .permission_status import parse_deadline

# 共有資格の主体。個別ユーザーは不変user_idで user:<user_id> とし、
# 中継経由（gateway_user）と直接ログイン（user）は同一主体にする。
SERVICE_PRINCIPALS = ('service:mcp_key', 'service:api_key',
                      'service:gateway_key')

# PrincipalResolver状態。認証ミドルウェアがリクエスト単位で設定・
# 復元し、共通判定は明示引数が無い場合にこれを読む。承認後の実行だけは
# 要求した主体を use_principal_ids で戻してから再判定する（§72）。
_current_principal_ids = ContextVar(
    'capability_principal_ids', default=())


def principal_ids_for(principal):
    """認証済みprincipal辞書から主体ID一覧を導出する（§67）。

    public・agent内部配送は対象外として空を返す。主体不明も空とし、
    既存の認証・カテゴリ判定の結果を変えない。
    """
    if not isinstance(principal, dict):
        return []
    kind = principal.get('kind')
    if kind in ('user', 'gateway_user') and principal.get('user_id'):
        return ['user:' + str(principal['user_id'])]
    if kind in ('mcp_key', 'api_key', 'gateway_key'):
        return ['service:' + kind]
    return []


def set_current_principal(principal):
    """Resolver状態へ現在の主体を設定し、復元用tokenを返す。"""
    return _current_principal_ids.set(
        tuple(principal_ids_for(principal)))


def reset_current_principal(token):
    """Resolver状態をリクエスト前の状態へ復元する。"""
    _current_principal_ids.reset(token)


def current_principal_ids():
    """現在のリクエスト主体ID一覧を返す。"""
    return list(_current_principal_ids.get())


def current_owner_scope():
    """現在の主体の、記録に触れてよい範囲（§76）。

    個別ユーザは本人の記録だけ。共有資格（APIキー・MCPキー・中継キー）と
    HTTPを経由しない内部呼び出しは、チャット等（ownership.py）と同じく
    全件に触れ、新しい記録は所有者なしになる。
    """
    for principal in _current_principal_ids.get():
        if principal.startswith('user:'):
            return Scope('user', owner_id=principal[len('user:'):])
    return INTERNAL


@contextmanager
def use_principal_ids(principal_ids):
    """承認後の実行で、要求した主体を判定に使う（§72）。

    承認の操作は承認者のリクエストで届く。そのまま実行すると承認者の
    権限で判定してしまうため、要求時の主体へ置き換え、終わったら戻す。
    """
    token = _current_principal_ids.set(tuple(principal_ids or ()))
    try:
        yield
    finally:
        _current_principal_ids.reset(token)


def _dev(config):
    config = config if isinstance(config, dict) else {}
    dev = config.get('development')
    return dev if isinstance(dev, dict) else {}


def known_principal_ids(extra_known=None):
    """既知主体ID一覧を返す（§67）。

    service主体は固定、user主体はDB登録全件をextra_knownで渡す。
    ユーザ名は含めず不変user_idだけを使う。
    """
    ids = list(SERVICE_PRINCIPALS)
    ids += [str(item) for item in (extra_known or [])]
    return sorted(set(ids))


def principal_state(config, known_operations, now=None,
                    extra_known=None, known_error=None):
    """主体×操作設定の実効状態をまとめる（§67）。

    未知のprincipal_id・operation_idは無効化に使わず一覧に出す
    （落とすと設定したつもりの誤読が残るため）。不正の粒度は資源版
    （§61・§64）と同型で、主体側マップ不正=当該主体の全操作、
    操作値・期限不正=当該操作のみ。
    """
    raw = _dev(config).get('capability_principal_operations')
    state = {'known_principals': known_principal_ids(extra_known),
             'denied': [], 'expired': [], 'confirm': [],
             'confirm_expired': [], 'invalid': [],
             'unknown_principals': [],
             'unknown_operations': [], 'map_errors': [],
             'known_error': known_error}
    if raw is None:
        return state
    if not isinstance(raw, dict):
        state['map_errors'].append(
            'capability_principal_operations がオブジェクトでないため'
            '実効は無効')
        return state
    known = set(state['known_principals'])
    for principal_id in sorted(raw, key=str):
        if principal_id not in known:
            state['unknown_principals'].append(str(principal_id))
            continue
        operations = raw[principal_id]
        if not isinstance(operations, dict):
            state['invalid'].append(
                {'principal_id': principal_id, 'operation_id': None})
            continue
        for operation_id in sorted(operations, key=str):
            if operation_id not in known_operations:
                state['unknown_operations'].append(
                    {'principal_id': principal_id,
                     'operation_id': str(operation_id)})
            elif operations[operation_id] is False:
                state['denied'].append(
                    {'principal_id': principal_id,
                     'operation_id': operation_id, 'until': None})
            elif operations[operation_id] == 'confirm':
                # §70確認付き許可。期限なし。
                state['confirm'].append(
                    {'principal_id': principal_id,
                     'operation_id': operation_id, 'until': None})
            elif isinstance(operations[operation_id], dict) and \
                    operations[operation_id].get('effect') == 'confirm':
                # §70期限付きconfirm。期限後は確認なしの既存実効へ戻る。
                confirm_state, until = _confirm_until_state(
                    operations[operation_id], now=now)
                if confirm_state == 'active':
                    state['confirm'].append(
                        {'principal_id': principal_id,
                         'operation_id': operation_id, 'until': until})
                elif confirm_state == 'expired':
                    state['confirm_expired'].append(
                        {'principal_id': principal_id,
                         'operation_id': operation_id, 'until': until})
                else:
                    state['invalid'].append(
                        {'principal_id': principal_id,
                         'operation_id': operation_id})
            elif isinstance(operations[operation_id], dict):
                # 期限付き拒否。期限内は拒否中、期限後は拒否なし。
                until_state, until = _until_state(
                    operations[operation_id], now=now)
                if until_state == 'active':
                    state['denied'].append(
                        {'principal_id': principal_id,
                         'operation_id': operation_id, 'until': until})
                elif until_state == 'expired':
                    state['expired'].append(
                        {'principal_id': principal_id,
                         'operation_id': operation_id, 'until': until})
                else:
                    state['invalid'].append(
                        {'principal_id': principal_id,
                         'operation_id': operation_id})
            elif operations[operation_id] is not True:
                state['invalid'].append(
                    {'principal_id': principal_id,
                     'operation_id': operation_id})
    return state


def principal_block_reasons(config, operation_id, principal_ids,
                            known_operations, extra_known=None,
                            known_error=None):
    """この主体×操作を止める明示拒否・不正の理由一覧（§67）。

    主体を指定しない判定では止めない。定義なし・trueは止めない
    （既存のカテゴリ・割当・所有者判定が正であり、新規付与もしない）。
    """
    if not principal_ids:
        return []
    # 判定対象の主体IDはサーバ導出済みであり既知として扱う。DB登録
    # 一覧（extra_known）が無くてもuser主体の拒否が未知扱いで
    # 素通りしないためである。未知誤記の検出はhealth側で行う。
    state = principal_state(
        config, known_operations,
        extra_known=list(extra_known or []) + list(principal_ids),
        known_error=known_error)
    reasons = list(state['map_errors'])
    # DB読取失敗時は、user主体への拒否設定がある場合だけ安全側へ
    # 倒す。拒否設定が無ければ従来のhandler経路に委ねる（§65同型）。
    raw = _dev(config).get('capability_principal_operations')
    if known_error and isinstance(raw, dict) and any(
            str(key).startswith('user:') for key in raw) and any(
            str(item).startswith('user:') for item in principal_ids):
        reasons.append('ユーザー登録の読取に失敗したため、user主体への'
                       '拒否設定を判定できず実効は無効')
    denied = {(row['principal_id'], row['operation_id']):
              row.get('until') for row in state['denied']}
    invalid = {(row['principal_id'], row['operation_id'])
               for row in state['invalid']}
    for principal_id in principal_ids:
        if (principal_id, operation_id) in denied:
            until = denied[(principal_id, operation_id)]
            reasons.append(
                '主体 ' + principal_id + ' の操作 ' + operation_id
                + ' がcapability_principal_operationsで'
                '無効化されています'
                + ('（期限 ' + until + '）' if until else ''))
        if (principal_id, None) in invalid:
            reasons.append(
                '主体 ' + principal_id
                + ' のcapability_principal_operations値が'
                'オブジェクトでないため実効は無効')
        elif (principal_id, operation_id) in invalid:
            reasons.append(
                '主体 ' + principal_id + ' の操作 ' + operation_id
                + ' のcapability_principal_operations値が'
                '真偽・confirmでないため実効は無効')
    return reasons


def _confirm_until_state(value, now=None):
    """期限付きconfirmの値判定（§70）。

    {effect: confirm, until: ISO8601} だけを正とし、余分なキー・
    until欠落・不正な期限は誤記で確認付きのつもりを防ぐため
    invalidに倒す（当該操作だけ実効無効）。
    """
    if set(value) != {'effect', 'until'}:
        return 'invalid', None
    until = value.get('until')
    if not isinstance(until, str) or not until.strip():
        return 'invalid', None
    text = until.strip()
    expired, invalid = parse_deadline(text, now=now)
    if invalid:
        return 'invalid', None
    return ('expired' if expired else 'active'), text


def principal_confirm_reasons(config, operation_id, principal_ids,
                              known_operations, extra_known=None,
                              known_error=None):
    """この主体×操作の確認付き許可（confirm）の理由一覧（§70）。

    明示拒否・不正の判定は principal_block_reasons が正であり、
    呼び出し側は拒否を最優先してから本理由を使う。共通判定は
    呼出し引数のconfirmフラグを読まない。確認の成立は承認窓口での
    本人の決定だけであり（§72）、自己申告では通らない。
    """
    if not principal_ids:
        return []
    state = principal_state(
        config, known_operations,
        extra_known=list(extra_known or []) + list(principal_ids),
        known_error=known_error)
    confirm = {(row['principal_id'], row['operation_id']):
               row.get('until') for row in state['confirm']}
    reasons = []
    for principal_id in principal_ids:
        if (principal_id, operation_id) in confirm:
            until = confirm[(principal_id, operation_id)]
            reasons.append(
                'APPROVAL_REQUIRED: 主体 ' + principal_id + ' の操作 '
                + operation_id + ' は確認付き許可（confirm）です'
                + ('（期限 ' + until + '）' if until else '')
                + '。承認待ちに登録し、ログインした本人が'
                '承認すると実行します')
    return reasons
