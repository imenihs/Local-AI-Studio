# 正規操作レジストリ（機能別認可設計 §55・§56・§57、設計ID D-01）。
# 全MCP入口を一意のoperation_idへ対応づけるコード正本。
# §56で共通判定authorize_aliasを追加し、無条件に必要なゲート
# （gate_mode=all）だけを入口共通判定で強制する。これはhandler内
# 既存ゲートの必要条件のANDであり、既存権限の実効は変えない。
# mode依存（conditional）とゲートなし（none）は従来経路のまま。
# §57で機能/操作スイッチ（未設定=有効、明示無効のみ停止）を追加。
# §58でMCP aliasを持たない正規操作のスイッチ判定
# （authorize_operation）を追加し、REST同等入口・チャット入口も
# 同じ共通判定へ寄せる。
# §59でIDE入口・推論入口・Web UI管理面の正規操作を登録し、
# require_operation_switchで同じ判定を各入口へ配線する。
# §60でデータ操作の正規操作を登録する。
# §61で資源×操作の明示拒否（capability_resources）を共通判定へ
# 足す。未設定・定義なしは既存実効不変で、trueは新規付与しない。
# §62でREST同等入口・チャット入口へも資源判定を配線する。
# §63でジョブID入口もジョブ記録から資源を解決して判定する。
# §65でDB登録agentを既知資源として渡せるようにする。
# §67で主体×操作の明示拒否（capability_principals）を共通判定へ
# 足す。主体はサーバ導出のみで、未設定・定義なしは既存実効不変、
# trueは新規付与しない。
# §70で主体×操作の確認付き許可（confirm）を共通判定へ足す。
# 明示拒否が最優先で、次にconfirmation_requiredを返す。共通判定は
# 呼出し引数のconfirmフラグを読まない。
# §79で機能/操作スイッチの値にも期限（{"until": ISO8601}）を使えるようにする。
"""Capability registry: canonical operation descriptors for MCP entry points."""
from .capability_principals import (current_principal_ids,
                                     principal_block_reasons,
                                     principal_confirm_reasons,
                                     principal_state)
from .capability_resources import (EXECUTION_ID_ALIASES, JOB_ID_ALIASES,
                                   SESSION_ID_ALIASES,
                                   confirm_reason,
                                   confirm_value,
                                   WORK_ID_ALIASES,
                                   WORKFLOW_ID_ALIASES, _until_state,
                                   resource_block_reasons,
                                   resource_ids_for_alias,
                                   resource_ids_for_job_request,
                                   resource_confirm_reasons,
                                   resource_ids_for_workflow_request,
                                   resource_state,
                                   workspace_names_for_root)
from .permission_labels import LABELS, METHODS, not_allowed
from .permission_status import permission_status

__all__ = ['EXECUTION_ID_ALIASES', 'JOB_ID_ALIASES', 'SESSION_ID_ALIASES', 'WORK_ID_ALIASES', 'WORKFLOW_ID_ALIASES', 'authorize_alias', 'authorize_both',
           'authorize_operation', 'coverage', 'descriptors',
           'lookup_alias', 'registry_summary',
           'require_operation_switch', 'resource_ids_for_alias',
           'resource_ids_for_job_request',
           'resource_ids_for_workflow_request', 'workspace_names_for_root']

DESCRIPTOR_VERSION = 1

# 承認要求を作れない入口（REST・画面のボタン）で、理由の後ろに付ける文。
NO_APPROVAL_HERE = ('。この入口からは承認要求を作れません。チャットかMCPから'
                    '依頼し、表示される承認待ちで承認してください')

# (入口alias, operation_id, feature_id, effect_class, 対応ゲート)
# ゲートは "scope:key" 形式で permission_status の行に対応する。
# 空タプルは「対応するallow_*ゲートが無い」ことの明示であり、
# 暗黙の許可ではない。shadow比較でゲートなしとして一覧に出る。
_D = 'development:'
_R = 'development.remote:'
_DESCRIPTORS = (
    ('delegate_planning', 'model.delegate', 'model', 'execute', ()),
    ('delegate_code', 'model.delegate', 'model', 'execute', ()),
    ('delegate_design', 'model.delegate', 'model', 'execute', ()),
    ('delegate_review', 'model.delegate', 'model', 'execute', ()),
    ('delegate_test_design', 'model.delegate', 'model', 'execute', ()),
    ('list_delegation_sessions', 'task.read', 'task', 'read', ()),
    ('get_delegation_session', 'task.read', 'task', 'read', ()),
    ('list_work_sessions', 'task.read', 'task', 'read', ()),
    ('get_work_session', 'task.read', 'task', 'read', ()),
    ('continue_work_session', 'task.continue', 'task', 'execute', ()),
    ('cancel_delegation_session', 'task.cancel', 'task', 'write', ()),
    ('reject_delegation_session', 'task.reject', 'task', 'write', ()),
    ('record_delegation_outcome', 'task.continue', 'task', 'write', ()),
    # 作業（自律作業設計 §113）。中身を始める操作は、それぞれの入口で判定する。
    ('start_work', 'task.continue', 'task', 'write', ()),
    ('list_works', 'task.read', 'task', 'read', ()),
    ('get_work', 'task.read', 'task', 'read', ()),
    ('cancel_work', 'task.cancel', 'task', 'write', ()),
    ('get_vram_status', 'model.diagnostics', 'model', 'read', ()),
    ('verify_code', 'exec.inspect', 'execution', 'read', ()),
    # mode依存ゲート（patch=監督、deterministic=決定的、auto/directは
    # どちらも不要）。共通判定では止めずhandler内判定が正（§56）。
    ('submit_development_job', 'candidate.create', 'candidate', 'write',
     (_D + 'allow_supervisor_patch', _D + 'allow_deterministic_patch')),
    ('get_development_job', 'task.read', 'task', 'read', ()),
    ('cancel_development_job', 'task.cancel', 'task', 'write', ()),
    # 実ゲートは決定的パッチ許可のみ（§56食い違い修正）。
    ('submit_supervisor_patch', 'candidate.edit', 'candidate', 'write',
     (_D + 'allow_deterministic_patch',)),
    ('remote_status', 'service.status', 'service', 'read', ()),
    ('ssh_operation', 'exec.inspect', 'execution', 'execute',
     (_R + 'allow_ssh',)),
    ('ssh_plan', 'exec.inspect', 'execution', 'read', (_R + 'allow_ssh',)),
    ('agent_submit_operation', 'exec.test', 'execution', 'execute',
     (_R + 'agent_enabled',)),
    ('agent_list_jobs', 'task.read', 'task', 'read',
     (_R + 'agent_enabled',)),
    ('agent_cancel_job', 'task.cancel', 'task', 'write',
     (_R + 'agent_enabled',)),
    ('github_verify_sha', 'git.verify', 'git', 'read',
     (_R + 'allow_github_source',)),
    ('github_exit_status', 'git.verify', 'git', 'read',
     (_R + 'allow_github_source',)),
    ('github_create_work_branch', 'git.branch_create', 'git', 'write',
     (_R + 'allow_github_source',)),
    ('github_create_pull_request', 'git.pr_create', 'git', 'external',
     (_R + 'allow_github_source',)),
    ('github_merge_pull_request', 'git.merge', 'git', 'external',
     (_R + 'allow_github_source',)),
    ('github_delete_work_branch', 'git.branch_delete', 'git', 'write',
     (_R + 'allow_github_source',)),
    ('get_development_diff', 'candidate.diff', 'candidate', 'read', ()),
    ('list_workspace_files', 'source.list', 'source', 'read',
     (_D + 'allow_source_read',)),
    ('read_workspace_source', 'source.read', 'source', 'read',
     (_D + 'allow_source_read',)),
    ('search_workspace_text', 'source.search', 'source', 'read',
     (_D + 'allow_source_read',)),
    # 隔離した環境の中だけで動く調査コマンド（実行能力設計 §3.5）。
    ('run_isolated_command', 'exec.inspect', 'execution', 'execute',
     (_R + 'allow_isolated_exec', _D + 'allow_source_read')),
    # 裏で動かした分の照会と取消。設定を無効に戻した後も、止められるように
    # 実行の許可は条件にしない（実行能力設計 §3.7）。
    ('get_isolated_command', 'task.read', 'task', 'read', ()),
    ('cancel_isolated_command', 'task.cancel', 'task', 'write', ()),
    # 候補の中のテストを、このPCで動かす（実行能力設計 §101）。
    ('run_candidate_tests', 'exec.test', 'execution', 'execute',
     (_D + 'allow_host_test_execution',)),
    ('get_candidate_test_result', 'task.read', 'task', 'read', ()),
    ('list_development_jobs', 'task.read', 'task', 'read', ()),
    ('get_development_events', 'task.read', 'task', 'read', ()),
    ('read_candidate_source', 'candidate.read', 'candidate', 'read', ()),
    ('retry_development_job', 'task.retry', 'task', 'execute', ()),
    ('get_development_health', 'service.status', 'service', 'read', ()),
    ('studio_status', 'service.status', 'service', 'read', ()),
    # 承認要求の状態照会。ここまで確認付きにすると、承認待ちかどうかを
    # 確かめる手段が無くなるため、状態読取として扱う（§72）。
    ('get_approval_request', 'service.status', 'service', 'read', ()),
    ('studio_restart', 'service.restart', 'service', 'execute',
     (_D + 'allow_mcp_restart',)),
    ('git_status', 'git.status', 'git', 'read', (_D + 'git_tools',)),
    ('git_log', 'git.log', 'git', 'read', (_D + 'git_tools',)),
    ('git_diff', 'git.diff', 'git', 'read', (_D + 'git_tools',)),
    # fetchとpullは現行設定を共有する（機能別認可設計 §1）。
    # 操作IDは分けて登録し、共有はshadow比較で見える形にする。
    ('git_fetch', 'git.fetch', 'git', 'external', (_D + 'allow_git_pull',)),
    ('git_pull', 'git.pull', 'git', 'write', (_D + 'allow_git_pull',)),
    ('git_commit', 'git.commit', 'git', 'write', (_D + 'allow_git_commit',)),
    ('git_push', 'git.push', 'git', 'external', (_D + 'allow_git_push',)),
    ('read_web_page', 'external.web_read', 'external', 'external', ()),
    ('summarize_web_page', 'external.web_read', 'external', 'external', ()),
    ('fetch_url_raw', 'external.web_read', 'external', 'external', ()),
    ('submit_development_workflow', 'task.workflow', 'task', 'execute', ()),
    ('list_development_workflows', 'task.read', 'task', 'read', ()),
    ('get_development_workflow', 'task.read', 'task', 'read', ()),
    ('resume_development_workflow', 'task.workflow', 'task', 'execute', ()),
    ('cancel_development_workflow', 'task.cancel', 'task', 'write', ()),
    ('get_ide_diagnostics', 'exec.inspect', 'execution', 'read', ()),
    ('get_vram_history', 'model.diagnostics', 'model', 'read', ()),
    ('get_vram_policy', 'model.diagnostics', 'model', 'read', ()),
    ('benchmark_vram', 'model.benchmark', 'model', 'execute', ()),
)


def descriptors():
    """登録済みDescriptorの一覧を返す（呼び出し側で書き換えられない形）。"""
    return [{'alias': alias, 'operation_id': operation_id,
             'feature_id': feature_id, 'effect_class': effect_class,
             'gates': list(gates)}
            for alias, operation_id, feature_id, effect_class, gates
            in _DESCRIPTORS]


def lookup_alias(alias):
    """入口aliasからDescriptorを引く。未登録は理由付きで返す。

    未知操作を暗黙に許可しないための材料。強制はauthorize_alias
    （§56）が担う。"""
    for row in descriptors():
        if row['alias'] == alias:
            return {'registered': True, 'descriptor': row}
    return {'registered': False, 'alias': alias,
            'reason': '未登録の操作です。Descriptorへ登録してから公開してください'}


def coverage(entry_names):
    """入口一覧に対する登録漏れ（未マップ）と余剰登録を検出する。"""
    entries = list(entry_names or [])
    registered = {row['alias'] for row in descriptors()}
    return {'entry_count': len(entries),
            'mapped': sorted(set(entries) & registered),
            'unmapped': sorted(set(entries) - registered),
            'extra': sorted(registered - set(entries))}


# 引数・mode依存でhandler内判定が正の入口。共通判定では止めず、
# 従来経路のゲート（mode別の許可・対象個別許可・確認）に委ねる。
_CONDITIONAL = frozenset({'submit_development_job'})


def _gate_mode(row):
    if row['alias'] in _CONDITIONAL:
        return 'conditional'
    return 'all' if row['gates'] else 'none'


def _effective_map(config):
    """ゲート名→実効状態。permission_statusの実効（期限・git_tools
    連動を含む）を正とし、方式有効化の疑似ゲートを重ねる。"""
    config = config if isinstance(config, dict) else {}
    dev = config.get('development')
    dev = dev if isinstance(dev, dict) else {}
    remote = dev.get('remote')
    remote = remote if isinstance(remote, dict) else {}
    agent = remote.get('agent')
    agent = agent if isinstance(agent, dict) else {}
    effective, reasons = {}, {}
    for row in permission_status(config):
        key = row['scope'] + ':' + row['key']
        effective[key] = bool(row['effective'])
        if row.get('reason'):
            reasons[key] = row['reason']
        elif not row['effective'] and (
                row['key'] in LABELS or row['key'] in METHODS):
            reasons[key] = not_allowed(row['key'])
        effective['development.remote:agent_enabled'] = bool(
        agent.get('enabled', False))
    reasons.setdefault(
        'development.remote:agent_enabled',
        not_allowed('agent_enabled'))
    return effective, reasons


# MCP aliasを持たない正規操作（operation_id→feature_id）。チャット固有
# ツールやWeb UI操作が到達する操作で、スイッチの既知操作として登録する。
# ここに無いと未知キー扱いになり、無効化設定が黙って効かない（§58）。
_EXTRA_OPERATIONS = {
    'candidate.delete_path': 'candidate',
    'candidate.discard': 'candidate',
    'exec.cancel': 'execution',
    'external.web_search': 'external',
    'git.revert': 'git',
    'release.apply': 'release',
    'release.rollback': 'release',
    # §59: IDE入口・推論入口・Web UI管理面が到達する正規操作。
    # ここに無いと無効化設定が未知キー扱いで黙って効かない。
    'model.infer': 'model',
    'model.update': 'model',
    'service.backup': 'service',
    'service.agent_register': 'service',
    'service.agent_revoke': 'service',
    'admin.user_manage': 'admin',
    'admin.resource_assign': 'admin',
    'admin.audit_read': 'admin',
    # §60: データ操作入口が到達する正規操作。削除・インポート・
    # エクスポートは別IDとし、プロジェクトは文書と混同しない。
    'data.chat_read': 'data',
    'data.chat_write': 'data',
    'data.chat_delete': 'data',
    'data.chat_import': 'data',
    'data.export': 'data',
    'data.document_read': 'data',
    'data.document_write': 'data',
    'data.document_delete': 'data',
    'data.memory_read': 'data',
    'data.memory_write': 'data',
    'data.project_read': 'data',
    'data.project_write': 'data',
    'data.project_delete': 'data',
}


# 状態読取は誤設定の診断入口であり、スイッチで締め出さない（§57）。
# falseを設定しても効かず、その旨をhealthのswitchesに出す。
_SWITCH_EXEMPT = frozenset(
    {'get_development_health', 'studio_status', 'remote_status',
     'get_approval_request'})


def _switch_map(dev, key):
    """スイッチ設定マップを読む。戻り値は (マップ, 不正理由)。

    未設定は空マップ（全て有効＝既存実効不変）。マップ自体が
    オブジェクトでない場合は不正として返し、呼び出し側で
    状態読取以外を止める（黙って無視して有効だと思い込まない）。
    """
    raw = dev.get(key)
    if raw is None:
        return {}, ''
    if not isinstance(raw, dict):
        return {}, key + ' がオブジェクトでないため実効は無効'
    return raw, ''


def _switch_values(values, known, confirmable=False):
    """スイッチの値を、停止中・期限切れ・不正に分ける（§57・§79）。

    期限の解釈は資源×操作の拒否（§64）と同じにする。期限後は停止なし
    として既存実効へ戻り、新規付与はしない。confirmable は「毎回確認」を
    書ける設定（操作スイッチ、§85）だけで真にする。機能ごとには書けない。
    """
    state = {'disabled': [], 'invalid': [], 'expired': [], 'until': {},
             'confirm': {}, 'confirm_expired': []}
    for key in sorted(k for k in values if k in known):
        value = values[key]
        if value is False:
            state['disabled'].append(key)
        elif confirmable and confirm_value(value) is not None:
            kind, until = confirm_value(value)
            if kind == 'active':
                state['confirm'][key] = until
            else:
                state['invalid' if kind == 'invalid'
                      else 'confirm_expired'].append(key)
        elif isinstance(value, dict):
            kind, until = _until_state(value)
            if kind == 'active':
                state['disabled'].append(key)
                state['until'][key] = until
            else:
                state[kind].append(key)
        elif value is not True:
            state['invalid'].append(key)
    return state


def _switch_state(config):
    """機能/操作スイッチの実効状態をまとめる（§57）。

    未知のfeature_id/operation_idは無効化に使わず一覧に出す
    （落とすと設定したつもりの誤読が残るため）。
    """
    config = config if isinstance(config, dict) else {}
    dev = config.get('development')
    dev = dev if isinstance(dev, dict) else {}
    features, feature_error = _switch_map(dev, 'capability_features')
    operations, operation_error = _switch_map(
        dev, 'capability_operations')
    known_features = ({row[2] for row in _DESCRIPTORS}
                      | set(_EXTRA_OPERATIONS.values()))
    known_operations = ({row[1] for row in _DESCRIPTORS}
                        | set(_EXTRA_OPERATIONS))
    feature_state = _switch_values(features, known_features)
    operation_state = _switch_values(operations, known_operations,
                                     confirmable=True)
    return {
        'disabled_features': feature_state['disabled'],
        'disabled_operations': operation_state['disabled'],
        'invalid_features': feature_state['invalid'],
        'invalid_operations': operation_state['invalid'],
        # 期限付きの停止（§79）。期限内のものは disabled_* にも入る。
        'feature_until': feature_state['until'],
        'operation_until': operation_state['until'],
        'expired_features': feature_state['expired'],
        'expired_operations': operation_state['expired'],
        # 確認付き許可（§85）。操作ID → 期限（無ければNone）。
        'confirm_operations': operation_state['confirm'],
        'confirm_expired_operations': operation_state['confirm_expired'],
        'unknown_features': sorted(
            k for k in features if k not in known_features),
        'unknown_operations': sorted(
            k for k in operations if k not in known_operations),
        'map_errors': [e for e in (feature_error, operation_error) if e],
        'exempt_aliases': sorted(_SWITCH_EXEMPT),
    }


def _known_operations():
    return ({row[1] for row in _DESCRIPTORS} | set(_EXTRA_OPERATIONS))


def _until_text(until):
    return '（期限 ' + until + '）' if until else ''


def _switch_block_reasons(state, row):
    """この入口を止めるスイッチ理由の一覧。状態読取は対象外。"""
    if row['alias'] in _SWITCH_EXEMPT:
        return []
    reasons = []
    reasons.extend(state['map_errors'])
    if row['feature_id'] in state['disabled_features']:
        reasons.append('機能 ' + row['feature_id']
                       + ' がcapability_featuresで無効化されています'
                       + _until_text(state['feature_until'].get(
                           row['feature_id'])))
    if row['feature_id'] in state['invalid_features']:
        reasons.append('機能 ' + row['feature_id']
                       + ' のcapability_features値が真偽でないため'
                       '実効は無効')
    if row['operation_id'] in state['disabled_operations']:
        reasons.append('操作 ' + row['operation_id']
                       + ' がcapability_operationsで無効化されています'
                       + _until_text(state['operation_until'].get(
                           row['operation_id'])))
    if row['operation_id'] in state['invalid_operations']:
        reasons.append('操作 ' + row['operation_id']
                       + ' のcapability_operations値が真偽でないか、confirmの書き方が'
                       '違うため'
                       '実効は無効')
    return reasons


def _confirm_reasons(config, operation_id, resource_ids, principals,
                     switch_state, resources, users):
    """確認付き許可の理由を、操作・対象・主体の設定から集める（§85）。

    拒否が1つも無いときだけ呼ぶ。どれか1つでも確認付きなら、承認が要る。
    resources と users は、既知判定に渡す (追加の一覧, 読取の失敗)。
    """
    found = switch_state['confirm_operations']
    reasons = [confirm_reason('操作 ' + operation_id, found[operation_id])] \
        if operation_id in found else []
    return reasons + resource_confirm_reasons(
        config, operation_id, resource_ids, _known_operations(),
        extra_known=resources[0], known_error=resources[1]) \
        + principal_confirm_reasons(
            config, operation_id, principals, _known_operations(),
            extra_known=users[0], known_error=users[1])


def authorize_alias(config, alias, resource_ids=None,
                    extra_known_resources=None, known_error=None,
                    principal_ids=None, extra_known_principals=None,
                    principal_known_error=None):
    """入口aliasの共通判定（§56）。

    gate_mode=all の入口だけが既存ゲートで止まる。これはhandler内
    既存ゲートの必要条件のANDであり、実効は変えない。conditional
    とnoneは従来経路を通し、判定材料として blocked_gates を返す。
    機能/操作スイッチ（§57）の明示無効はgate_modeによらず止める。
    未設定は有効であり、新規付与ではない。未知aliasは未登録として
    拒否材料を返す（暗黙許可しない）。
    """
    found = lookup_alias(alias)
    if not found['registered']:
        return {'registered': False, 'alias': alias, 'allowed': False,
                'gate_mode': None, 'enforcement': 'common',
                'gates': [], 'blocked_gates': [],
                'reasons': [found['reason']]}
    row = found['descriptor']
    mode = _gate_mode(row)
    effective, gate_reasons = _effective_map(config)
    blocked = [gate for gate in row['gates']
               if not effective.get(gate, False)]
    reasons = [gate_reasons.get(gate, gate + ' が無効のため実効は無効')
               for gate in blocked]
    switch_state = _switch_state(config)
    switch_reasons = _switch_block_reasons(switch_state, row)
    # §61資源×操作の明示拒否。状態読取は診断入口として対象外。
    resource_reasons = [] if alias in _SWITCH_EXEMPT else \
        resource_block_reasons(config, row['operation_id'],
                               resource_ids, _known_operations(),
                               extra_known=extra_known_resources,
                               known_error=known_error)
    # §67主体×操作の明示拒否。明示引数が無ければPrincipalResolver
    # 状態（認証ミドルウェアが設定）を読む。状態読取は対象外。
    principals = current_principal_ids() if principal_ids is None \
        else list(principal_ids)
    principal_reasons = [] if alias in _SWITCH_EXEMPT else \
        principal_block_reasons(
            config, row['operation_id'], principals,
            _known_operations(), extra_known=extra_known_principals,
            known_error=principal_known_error)
    # §70確認付き許可。明示拒否・スイッチ・資源拒否が最優先で、
    # 拒否がある場合はconfirm理由を重ねない。
    confirm_reasons = [] if (alias in _SWITCH_EXEMPT
                             or switch_reasons or resource_reasons
                             or principal_reasons) else \
        _confirm_reasons(
            config, row['operation_id'], resource_ids, principals,
            switch_state, (extra_known_resources, known_error),
            (extra_known_principals, principal_known_error))
    enforcement = {'all': 'common', 'conditional': 'legacy',
                   'none': 'none'}[mode]
    if switch_reasons or resource_reasons or principal_reasons \
            or confirm_reasons:
        enforcement = 'common'
    gate_reasons = reasons if mode == 'all' else []
    return {'registered': True, 'alias': alias,
            'operation_id': row['operation_id'],
            'feature_id': row['feature_id'],
            'allowed': not switch_reasons and not resource_reasons
            and not principal_reasons and not confirm_reasons
            and (mode != 'all' or not blocked),
            'confirmation_required': bool(confirm_reasons),
            'confirmation_reasons': confirm_reasons,
            'gate_mode': mode, 'enforcement': enforcement,
            'gates': list(row['gates']), 'blocked_gates': blocked,
            'switch_blocked': bool(switch_reasons),
            'resource_blocked': bool(resource_reasons),
            'resource_ids': list(resource_ids or []),
            'principal_blocked': bool(principal_reasons),
            'principal_ids': principals,
            'reasons': switch_reasons + resource_reasons
            + principal_reasons + confirm_reasons + gate_reasons}


def _severity(decision):
    if not decision.get('registered', True) or any(decision.get(
            key + '_blocked') for key in ('switch', 'resource', 'principal')):
        return 3
    if decision['gate_mode'] == 'all' and decision['blocked_gates']:
        return 2
    return 1 if decision['confirmation_required'] else 0


def authorize_both(config, aliases, resource_ids, **known):
    """2つの許可が要る入口の判定。いちばん厳しい結果を返す（§96）。

    候補の中身で命令を動かすときに使う。命令だけを許して候補の読取を
    止めた設定を、命令の出力で通り抜けさせない。
    """
    return max((authorize_alias(config, alias, resource_ids, **known)
                for alias in aliases), key=_severity)


def authorize_operation(config, operation_id, resource_ids=None,
                        extra_known_resources=None, known_error=None,
                        principal_ids=None,
                        extra_known_principals=None,
                        principal_known_error=None):
    """operation_id単位のスイッチ判定（§58）。

    MCP aliasを持たない入口（チャット固有ツール・Web UI操作）用。
    既存allow_*ゲートはalias側の判定が正であり、ここでは機能/操作
    スイッチ（未設定=有効、明示無効のみ停止）だけを評価する。
    未知operationは未登録として拒否材料を返す。"""
    feature_id = _EXTRA_OPERATIONS.get(operation_id)
    if feature_id is None:
        for row in descriptors():
            if row['operation_id'] == operation_id:
                feature_id = row['feature_id']
                break
    if feature_id is None:
        return {'registered': False, 'operation_id': operation_id,
                'allowed': False,
                'reasons': ['未登録の操作です。Descriptorへ登録してから'
                            '公開してください']}
    row = {'alias': '', 'operation_id': operation_id,
           'feature_id': feature_id}
    switch_state = _switch_state(config)
    switch_reasons = _switch_block_reasons(switch_state, row)
    resource_reasons = resource_block_reasons(
        config, operation_id, resource_ids, _known_operations(),
        extra_known=extra_known_resources, known_error=known_error)
    # §67主体×操作の明示拒否。状態読取（service.status）は診断入口
    # として対象外とし、明示引数が無ければResolver状態を読む。
    principals = current_principal_ids() if principal_ids is None \
        else list(principal_ids)
    principal_reasons = [] if operation_id == 'service.status' else \
        principal_block_reasons(
            config, operation_id, principals, _known_operations(),
            extra_known=extra_known_principals,
            known_error=principal_known_error)
    # §70確認付き許可。拒否が最優先で、状態読取は対象外。
    confirm_reasons = [] if (operation_id == 'service.status'
                             or switch_reasons or resource_reasons
                             or principal_reasons) else \
        _confirm_reasons(
            config, operation_id, resource_ids, principals, switch_state,
            (extra_known_resources, known_error),
            (extra_known_principals, principal_known_error))
    reasons = switch_reasons + resource_reasons + principal_reasons \
        + confirm_reasons
    return {'registered': True, 'operation_id': operation_id,
            'feature_id': feature_id, 'allowed': not reasons,
            'confirmation_required': bool(confirm_reasons),
            'confirmation_reasons': confirm_reasons,
            'switch_blocked': bool(switch_reasons),
            'resource_blocked': bool(resource_reasons),
            'resource_ids': list(resource_ids or []),
            'principal_blocked': bool(principal_reasons),
            'principal_ids': principals,
            'reasons': reasons}


def require_operation_switch(config, operation_id, resource_ids=None,
                             principal_ids=None):
    """operation単位スイッチの入口配線用helper（§59）。

    明示無効（不正値含む）なら理由付き403で止める。未設定時は
    既存実効を変えない。既存の所有者・admin・確認判定へのAND
    であり、置き換えない。状態読取・認証・設定保存の入口には
    配線しない（診断・復旧を締め出さないため）。
    """
    decision = authorize_operation(config or {}, operation_id,
                                   resource_ids,
                                   principal_ids=principal_ids)
    if not decision['allowed']:
        from fastapi import HTTPException
        raise HTTPException(
            403, '共通判定で停止: ' + '; '.join(decision['reasons'])
            + (NO_APPROVAL_HERE if decision.get('confirmation_required')
               else ''))


def registry_summary(config, entry_names=None,
                     extra_known_resources=None, known_error=None,
                     extra_known_principals=None,
                     principal_known_error=None):
    """health用のregistry要約と、既存許可とのshadow比較を返す。

    shadowは読み取り専用で、強制結果は変えない。ゲートなし操作は
    隠さず一覧に出し、移行時の判断材料にする。"""
    effective, _reasons = _effective_map(config)
    switch_state = _switch_state(config)
    gate_effective, gate_ineffective, ungated = [], [], []
    common_enforced, conditional, switch_disabled = [], [], []
    features = {}
    for row in descriptors():
        features[row['feature_id']] = features.get(row['feature_id'], 0) + 1
        mode = _gate_mode(row)
        if _switch_block_reasons(switch_state, row):
            switch_disabled.append(row['alias'])
        if mode == 'conditional':
            conditional.append(row['alias'])
        elif mode == 'none':
            ungated.append(row['alias'])
        elif all(effective.get(gate, False) for gate in row['gates']):
            gate_effective.append(row['alias'])
            common_enforced.append(row['alias'])
        else:
            gate_ineffective.append(row['alias'])
            common_enforced.append(row['alias'])
    summary = {'descriptor_version': DESCRIPTOR_VERSION,
               'operation_count': len(_DESCRIPTORS),
               'features': features,
               'shadow': {'gate_effective': sorted(gate_effective),
                          'gate_ineffective': sorted(gate_ineffective),
                          'ungated': sorted(ungated),
                          'common_enforced': sorted(common_enforced),
                          'conditional': sorted(conditional),
                          'switch_disabled': sorted(switch_disabled)},
               'switches': switch_state,
               'resources': resource_state(
                   config, _known_operations(),
                   extra_known=extra_known_resources,
                   known_error=known_error),
               'principals': principal_state(
                   config, _known_operations(),
                   extra_known=extra_known_principals,
                   known_error=principal_known_error)}
    if entry_names is not None:
        cov = coverage(entry_names)
        summary['coverage'] = {'entry_count': cov['entry_count'],
                               'unmapped': cov['unmapped'],
                               'extra': cov['extra']}
    return summary

