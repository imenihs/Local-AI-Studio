# 正規操作レジストリ第一スライス（DESIGN_RECORD §55、設計ID D-01）。
# 全MCP入口を一意のoperation_idへ対応づけるコード正本。
# 強制経路は変えず、coverage検出とhealthのshadow比較だけに使う。
# 既存権限は移行・検証終了まで維持し（CAPABILITY_AUTH_DESIGN冒頭）、
# 食い違いが見えてから入口共通判定へ切り替える。
"""Capability registry: canonical operation descriptors for MCP entry points."""
from .permission_status import permission_status

DESCRIPTOR_VERSION = 1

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
    ('get_vram_status', 'model.diagnostics', 'model', 'read', ()),
    ('verify_code', 'exec.inspect', 'execution', 'read', ()),
    ('submit_development_job', 'candidate.create', 'candidate', 'write',
     (_D + 'allow_deterministic_patch',)),
    ('get_development_job', 'task.read', 'task', 'read', ()),
    ('cancel_development_job', 'task.cancel', 'task', 'write', ()),
    ('submit_supervisor_patch', 'candidate.edit', 'candidate', 'write',
     (_D + 'allow_supervisor_patch', _D + 'allow_deterministic_patch')),
    ('remote_status', 'service.status', 'service', 'read', ()),
    ('ssh_operation', 'exec.inspect', 'execution', 'execute',
     (_R + 'allow_ssh',)),
    ('ssh_plan', 'exec.inspect', 'execution', 'read', (_R + 'allow_ssh',)),
    ('agent_submit_operation', 'exec.test', 'execution', 'execute', ()),
    ('agent_list_jobs', 'task.read', 'task', 'read', ()),
    ('agent_cancel_job', 'task.cancel', 'task', 'write', ()),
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
    ('list_development_jobs', 'task.read', 'task', 'read', ()),
    ('get_development_events', 'task.read', 'task', 'read', ()),
    ('read_candidate_source', 'candidate.read', 'candidate', 'read', ()),
    ('retry_development_job', 'task.retry', 'task', 'execute', ()),
    ('get_development_health', 'service.status', 'service', 'read', ()),
    ('studio_status', 'service.status', 'service', 'read', ()),
    ('studio_restart', 'service.restart', 'service', 'execute',
     (_D + 'allow_mcp_restart',)),
    ('git_status', 'git.status', 'git', 'read', ()),
    ('git_log', 'git.log', 'git', 'read', ()),
    ('git_diff', 'git.diff', 'git', 'read', ()),
    # fetchとpullは現行設定を共有する（CAPABILITY_AUTH_DESIGN §1）。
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

    未知操作を暗黙に許可しないための材料であり、本スライスでは
    強制には使わない（§55）。"""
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


def registry_summary(config, entry_names=None):
    """health用のregistry要約と、既存許可とのshadow比較を返す。

    shadowは読み取り専用で、強制結果は変えない。ゲートなし操作は
    隠さず一覧に出し、移行時の判断材料にする。"""
    rows = permission_status(config)
    effective = {(row['scope'] + ':' + row['key']): bool(row['effective'])
                 for row in rows}
    gate_effective, gate_ineffective, ungated = [], [], []
    features = {}
    for row in descriptors():
        features[row['feature_id']] = features.get(row['feature_id'], 0) + 1
        if not row['gates']:
            ungated.append(row['alias'])
        elif all(effective.get(gate, False) for gate in row['gates']):
            gate_effective.append(row['alias'])
        else:
            gate_ineffective.append(row['alias'])
    summary = {'descriptor_version': DESCRIPTOR_VERSION,
               'operation_count': len(_DESCRIPTORS),
               'features': features,
               'shadow': {'gate_effective': sorted(gate_effective),
                          'gate_ineffective': sorted(gate_ineffective),
                          'ungated': sorted(ungated)}}
    if entry_names is not None:
        cov = coverage(entry_names)
        summary['coverage'] = {'entry_count': cov['entry_count'],
                               'unmapped': cov['unmapped'],
                               'extra': cov['extra']}
    return summary
