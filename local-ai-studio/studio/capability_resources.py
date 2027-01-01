# 資源×操作の明示拒否（機能別認可設計 §61、設計ID D-01）。
# 資源別grantの既存等価部分として、特定の資源に対する特定の操作
# だけを共通判定で止める。未設定・定義なしは既存実効の維持であり、
# 定義の欠如を拒否と解釈しない。trueは新規付与ではなく無操作で、
# 既存ゲート・割当が正である。
# §63でジョブ記録のrequestから資源を導出するhelperを足す。
# §64で拒否へ期限（{"until": ISO8601}）を付けられるようにする。
# 期限後は拒否なしとして既存実効へ戻り、新規付与はしない。
# §65でDB登録agent（失効済み含む）を既知資源として渡せるようにする。
# §80で、Gitのブランチとリモートを資源として指せるようにする。
# §85で、拒否のほかに「毎回確認」（confirm）を書けるようにする。
# §71で、省略時の既定と記録側の対象を、実際に作用する対象に合わせる。
"""Resource-scoped explicit deny for the common authorization check."""
import re
from pathlib import Path

from .permission_status import parse_deadline


def _dev(config):
    config = config if isinstance(config, dict) else {}
    dev = config.get('development')
    return dev if isinstance(dev, dict) else {}


def known_resource_ids(config, extra_known=None):
    """config登録済み資源のID一覧を返す（§61）。

    資源IDは対象表示（§26）と同じ形。agent資源はDB登録のため
    extra_knownで明示的に渡す（§65、失効済み含む）。DB側の
    登録・失効が正であり、ここは既知判定の材料だけを持つ。
    """
    dev = _dev(config)
    remote = dev.get('remote')
    remote = remote if isinstance(remote, dict) else {}
    workspaces = dev.get('workspaces')
    if not isinstance(workspaces, dict):
        workspaces = {'self': ''}
    ids = ['workspace:' + str(name) for name in workspaces]
    targets = remote.get('ssh_targets')
    if isinstance(targets, dict):
        ids += ['ssh:' + str(name) for name in targets]
    sources = remote.get('github_sources')
    if isinstance(sources, dict):
        ids += ['github:' + str(name) for name in sources]
    ids += [str(item) for item in (extra_known or [])]
    return sorted(set(ids))


# 作業フォルダーのリポジトリの中の、1つのブランチかリモートを指す資源ID
# （§80）。例: branch:workspace:project:main。Gitの名前に「:」は使えない
# ので、最後の区切りで一意に分けられる。
_GIT_RULE_NAMES = {
    'branch': re.compile(r'(?![-/.])(?!.*(?:\.\.|//|@\{|/\.|\.lock(?:/|$)))'
                         r'[^\x00-\x20\x7f~^:?*\[\\]{1,200}(?<![/.])'),
    'remote': re.compile(r'[A-Za-z0-9_][A-Za-z0-9._-]{0,99}')}


def parse_git_rule(resource_id):
    """ブランチ・リモートの資源IDを (種類, 作業フォルダーの資源ID, 名前) へ。

    形が違うもの、Gitの名前として使えないものはNoneを返す。
    """
    kind, _, rest = str(resource_id).partition(':')
    owner, _, name = rest.rpartition(':')
    if kind not in _GIT_RULE_NAMES or not owner.startswith('workspace:') \
            or not _GIT_RULE_NAMES[kind].fullmatch(name):
        return None
    return kind, owner, name


def is_known_resource(resource_id, known):
    """登録済みの資源か。ブランチとリモートは、持ち主の登録で決まる。"""
    if resource_id in known:
        return True
    rule = parse_git_rule(resource_id)
    return rule is not None and rule[1] in known


def _until_state(value, now=None):
    """期限付き拒否の値判定（§64）。

    戻り値は (状態, 期限文字列)。状態は active（期限内・拒否中）、
    expired（期限後・拒否なし）、invalid（不正・当該操作だけ
    実効無効）。until以外のキー・until欠落・不正な期限文字列は
    誤記で止めたつもり・戻したつもりを防ぐためinvalidに倒す。
    """
    if set(value) != {'until'}:
        return 'invalid', None
    until = value.get('until')
    if not isinstance(until, str) or not until.strip():
        return 'invalid', None
    text = until.strip()
    expired, invalid = parse_deadline(text, now=now)
    if invalid:
        return 'invalid', None
    return ('expired' if expired else 'active'), text


def _confirm_until_state(value, now=None):
    """期限付きconfirmの値判定（§70）。

    {effect: confirm, until: ISO8601} だけを正とし、余分なキー・
    until欠落・不正な期限は誤記で確認付きのつもりを防ぐため
    invalidに倒す（当該操作だけ実効無効）。
    """
    if set(value) != {'effect', 'until'}:
        return 'invalid', None
    return _until_state({'until': value['until']}, now=now)


def confirm_value(value, now=None):
    """「毎回確認」の値なら (状態, 期限)、そうでなければNone（§70・§85）。

    主体・対象・操作のどの設定でも、同じ書き方と期限の数え方にする。
    """
    if value == 'confirm':
        return 'active', None
    if isinstance(value, dict) and value.get('effect') == 'confirm':
        return _confirm_until_state(value, now=now)
    return None


def confirm_reason(where, until):
    """「毎回確認」で止めた理由。どの設定によるかを where で示す。"""
    return ('APPROVAL_REQUIRED: ' + where + ' は確認付き許可（confirm）です'
            + ('（期限 ' + until + '）' if until else '')
            + '。実行には、ログインした本人の承認が要ります')


def resource_state(config, known_operations, now=None,
                   extra_known=None, known_error=None):
    """資源×操作設定の実効状態をまとめる（§61）。

    未知のresource_id・operation_idは無効化に使わず一覧に出す
    （落とすと設定したつもりの誤読が残るため）。不正の粒度は、
    資源側マップ不正=当該資源の全操作、操作値不正=当該操作のみ。
    """
    raw = _dev(config).get('capability_resource_operations')
    state = {'known_resources': known_resource_ids(config, extra_known),
             'denied': [], 'expired': [], 'confirm': [],
             'confirm_expired': [], 'invalid': [],
             'unknown_resources': [],
             'unknown_operations': [], 'map_errors': [],
             'known_error': known_error}
    if raw is None:
        return state
    if not isinstance(raw, dict):
        state['map_errors'].append(
            'capability_resource_operations がオブジェクトでないため'
            '実効は無効')
        return state
    known = set(state['known_resources'])
    for resource_id in sorted(raw, key=str):
        if not is_known_resource(resource_id, known):
            state['unknown_resources'].append(str(resource_id))
            continue
        operations = raw[resource_id]
        if not isinstance(operations, dict):
            state['invalid'].append(
                {'resource_id': resource_id, 'operation_id': None})
            continue
        for operation_id in sorted(operations, key=str):
            if operation_id not in known_operations:
                state['unknown_operations'].append(
                    {'resource_id': resource_id,
                     'operation_id': str(operation_id)})
            elif operations[operation_id] is False:
                state['denied'].append(
                    {'resource_id': resource_id,
                     'operation_id': operation_id, 'until': None})
            elif confirm_value(operations[operation_id]) is not None:
                # §85確認付き許可。期限後は確認なしの既存実効へ戻る。
                confirm_state, until = confirm_value(
                    operations[operation_id], now=now)
                row = {'resource_id': resource_id,
                       'operation_id': operation_id}
                if confirm_state == 'invalid':
                    state['invalid'].append(row)
                else:
                    state['confirm' if confirm_state == 'active'
                          else 'confirm_expired'].append(
                        {**row, 'until': until})
            elif isinstance(operations[operation_id], dict):
                # §64期限付き拒否。期限内は拒否中、期限後は拒否なし。
                until_state, until = _until_state(
                    operations[operation_id], now=now)
                if until_state == 'active':
                    state['denied'].append(
                        {'resource_id': resource_id,
                         'operation_id': operation_id, 'until': until})
                elif until_state == 'expired':
                    state['expired'].append(
                        {'resource_id': resource_id,
                         'operation_id': operation_id, 'until': until})
                else:
                    state['invalid'].append(
                        {'resource_id': resource_id,
                         'operation_id': operation_id})
            elif operations[operation_id] is not True:
                state['invalid'].append(
                    {'resource_id': resource_id,
                     'operation_id': operation_id})
    return state


def resource_block_reasons(config, operation_id, resource_ids,
                           known_operations, extra_known=None,
                           known_error=None):
    """この資源×操作を止める明示拒否・不正の理由一覧（§61）。

    資源を指定しない判定では止めない。定義なし・trueは止めない
    （既存の分散許可と割当が正であり、新規付与もしない）。
    """
    if not resource_ids:
        return []
    state = resource_state(config, known_operations,
                           extra_known=extra_known,
                           known_error=known_error)
    reasons = list(state['map_errors'])
    # §65: DB読取失敗時は、agent資源への拒否設定がある場合だけ
    # 安全側へ倒す。拒否設定が無ければ従来のhandler経路に委ねる。
    raw = _dev(config).get('capability_resource_operations')
    if known_error and isinstance(raw, dict) and any(
            str(key).startswith('agent:') for key in raw) and any(
            str(item).startswith('agent:') for item in resource_ids):
        reasons.append('agent登録の読取に失敗したため、agent資源への'
                       '拒否設定を判定できず実効は無効')
    denied = {(row['resource_id'], row['operation_id']): row.get('until')
              for row in state['denied']}
    invalid = {(row['resource_id'], row['operation_id'])
               for row in state['invalid']}
    for resource_id in resource_ids:
        if (resource_id, operation_id) in denied:
            until = denied[(resource_id, operation_id)]
            reasons.append(
                '資源 ' + resource_id + ' の操作 ' + operation_id
                + ' がcapability_resource_operationsで'
                '無効化されています'
                + ('（期限 ' + until + '）' if until else ''))
        if (resource_id, None) in invalid:
            reasons.append(
                '資源 ' + resource_id
                + ' のcapability_resource_operations値が'
                'オブジェクトでないため実効は無効')
        elif (resource_id, operation_id) in invalid:
            reasons.append(
                '資源 ' + resource_id + ' の操作 ' + operation_id
                + ' のcapability_resource_operations値が'
                '真偽でないか、confirmの書き方が違うため実効は無効')
    return reasons


def resource_confirm_reasons(config, operation_id, resource_ids,
                             known_operations, extra_known=None,
                             known_error=None):
    """この資源×操作の確認付き許可の理由一覧（§85）。

    拒否と不正な値の判定は resource_block_reasons が正で、呼び出し側は
    拒否が無いときだけ使う。ブランチとリモートは、実体で判定する
    git_targets が受け持つ。
    """
    if not resource_ids:
        return []
    state = resource_state(config, known_operations,
                           extra_known=extra_known, known_error=known_error)
    return [confirm_reason('資源 ' + row['resource_id'] + ' の操作 '
                           + operation_id, row['until'])
            for row in state['confirm']
            if row['operation_id'] == operation_id
            and row['resource_id'] in resource_ids]


# workspace引数が資源を決める入口。既定値selfの入口と、指定時のみ
# 資源が定まる入口（委任・継続）を区別する。
_WORKSPACE_DEFAULT = frozenset({
    'submit_development_job', 'submit_supervisor_patch',
    'list_workspace_files', 'read_workspace_source',
    'search_workspace_text', 'run_isolated_command'})
# MCP/RESTのgit操作は、workspace省略時に self ではなく Studio の
# リポジトリ全体（本体の親フォルダ）へ作用する（§71）。
_GIT_DEFAULT = frozenset({
    'git_status', 'git_log', 'git_diff', 'git_commit', 'git_fetch',
    'git_pull', 'git_push'})
_WORKSPACE_OPTIONAL = frozenset({'continue_work_session', 'start_work'})


def workspace_names_for_root(config, base, root):
    """rootを指す登録名の一覧を返す（§71）。

    workspace省略時に作用する対象を、名前の決め打ちではなく実体で
    決める。同じ場所の登録名が複数あれば全て判定対象にする。
    登録が無ければ、標準構成の名前 project で判定する。
    """
    workspaces = _dev(config).get('workspaces')
    base, root = Path(base), Path(root).resolve()
    names = []
    for name, value in (workspaces.items()
                        if isinstance(workspaces, dict) else ()):
        try:
            # 相対パスは本体フォルダ基準（jobs.workspace_rootと同じ）。
            if (base / Path(value)).resolve() == root:
                names.append(str(name))
        except (TypeError, ValueError, OSError):
            continue  # 壊れた登録は実行側の既存検証が明示エラーにする
    return sorted(names) or ['project']


def resource_ids_for_alias(alias, args, git_default=('project',)):
    """MCP入口の引数から対象資源IDを導出する（§61）。

    導出できない入口は空を返し、従来判定のまま通す。§65で
    agent入口（agent_id引数）も導出する。agent_id未指定一覧の
    全件判定と取消のjob_id解決は呼び出し側で資源を補う。
    git_defaultは、git操作でworkspace省略時に作用する登録名（§71）。
    """
    args = args if isinstance(args, dict) else {}
    ids = []
    if alias in _WORKSPACE_DEFAULT:
        ids.append('workspace:' + str(args.get('workspace') or 'self'))
    elif alias in _GIT_DEFAULT:
        ids += ['workspace:' + str(name) for name in (
            [args['workspace']] if args.get('workspace') else git_default)]
    elif alias == 'submit_development_workflow':
        ids += resource_ids_for_workflow_request(args)
    elif alias in _WORKSPACE_OPTIONAL or alias.startswith('delegate_'):
        if args.get('workspace'):
            ids.append('workspace:' + str(args['workspace']))
    if alias in ('ssh_operation', 'ssh_plan') and args.get('target'):
        ids.append('ssh:' + str(args['target']))
    if alias == 'agent_read' and args.get('target'):
        ids.append('agent:' + str(args['target']).partition('/')[0])
    if alias.startswith('github_') and args.get('source'):
        ids.append('github:' + str(args['source']))
    remote = args.get('remote')
    if isinstance(remote, dict) and remote.get('target'):
        if remote.get('method') == 'ssh':
            ids.append('ssh:' + str(remote['target']))
        elif remote.get('method') == 'agent':
            ids.append('agent:' + str(remote['target']))
    return ids


# ジョブIDだけを受け、対象資源がジョブ記録側にあるMCP入口（§63）。
JOB_ID_ALIASES = frozenset({
    'get_development_job', 'cancel_development_job',
    'get_development_diff', 'get_development_events',
    'read_candidate_source', 'retry_development_job',
    'run_candidate_tests', 'get_candidate_test_result'})
# 裏で動く調査コマンドの番号だけを受け、対象が記録側にある入口（AK-01）。
EXECUTION_ID_ALIASES = frozenset({
    'get_isolated_command', 'cancel_isolated_command'})
# 作業の番号だけを受け、対象が中身の記録側にある入口（AD-02）。
WORK_ID_ALIASES = frozenset({'get_work', 'cancel_work'})
# ワークフローIDだけを受け、対象が各段階の記録側にある入口（§71）。
WORKFLOW_ID_ALIASES = frozenset({
    'get_development_workflow', 'resume_development_workflow',
    'cancel_development_workflow'})


# 委任・作業の番号を受け、対象が記録側にある入口（§86）。delegate_* の
# session_id も、前の委任の内容を引き継ぐので同じ扱いにする。
SESSION_ID_ALIASES = frozenset({
    'get_delegation_session', 'cancel_delegation_session',
    'reject_delegation_session', 'record_delegation_outcome',
    'get_work_session', 'continue_work_session'})


def resource_ids_for_workflow_request(request):
    """ワークフローの各段階が作用する資源IDを導出する（§71）。

    段階の形式不正は投入側の既存検証が明示エラーにするため、ここでは
    読める段階だけを対象にする。fallbackは対象を変更できない。
    """
    steps = request.get('steps') if isinstance(request, dict) else None
    ids = []
    for step in steps if isinstance(steps, list) else ():
        ids += resource_ids_for_job_request(step)
    return list(dict.fromkeys(ids))


def resource_ids_for_job_request(request, overrides=None):
    """ジョブ記録のrequestから対象資源IDを導出する（§63）。

    workspace未指定は投入時の既定self、remoteのSSH対象も資源に
    含める。再試行のoverridesでworkspace・remoteが上書きされる
    場合は上書き先も判定対象にし、古い資源だけ見て迂回させない。
    requestが読めない場合は空を返し、従来のエラー経路を変えない
    （壊れた記録で取消・回収や診断読取を締め出さないため）。"""
    if not isinstance(request, dict):
        return []
    ids = []
    for source in (request, overrides):
        if not isinstance(source, dict):
            continue
        workspace = source.get('workspace')
        if source is request or workspace:
            ids.append('workspace:' + str(workspace or 'self'))
        remote = source.get('remote')
        if isinstance(remote, dict) and remote.get('target'):
            if remote.get('method') == 'ssh':
                ids.append('ssh:' + str(remote['target']))
            elif remote.get('method') == 'agent':
                ids.append('agent:' + str(remote['target']))
    return list(dict.fromkeys(ids))
