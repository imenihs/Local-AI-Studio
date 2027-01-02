# 対象・環境の能力表示統一（設計ID E/V、委任と調査の設計 §26）。
# 接続方式を能力の上限にせず、対象ごとに「何ができて、何が未提供で、
# なぜか」を同じ形で返す。表示は現行の有効化・接続状態の写像であり、
# ここで新しい許可を発明しない。秘密（鍵・接続先実値）は含めない。
"""Target/environment capability descriptors (display only)."""

DESCRIPTOR_VERSION = 1

# 任意コマンド実行は対象環境の実証（隔離・副作用・資源制御）が済むまで
# 未提供として理由を明示する。無効化自体を目的にしない。
_EXEC_UNVERIFIED = '対象環境の実証（隔離・副作用・資源制御）が未完了'


def _cap(operation_id, available, reason=None, offered=True):
    # offered=False は、その対象にもともと無い機能。画面には並べない。
    return {'operation_id': operation_id, 'available': bool(available),
            'offered': offered,
            'unavailable_reason': None if available else reason}


def _absent(operation_id, reason=_EXEC_UNVERIFIED):
    return _cap(operation_id, False, reason, offered=False)


def _isolated_cap(isolated):
    """隔離した調査コマンドの可否。理由は設定と確認結果から出す（AK）。"""
    if not isinstance(isolated, dict):
        return _absent('exec.inspect')
    row = _cap('exec.inspect', isolated.get('state') == 'ready',
               isolated.get('reason') or _EXEC_UNVERIFIED)
    if isolated.get('state') == 'unchecked':
        # 起動の後、まだ確かめていないだけ。頼まれたときに確かめて動く。
        row['checked_on_use'] = True
    return row


def _environments(inspect_available, candidate_available):
    # 環境は副作用境界の区別。enforcement_version は実証済み方式が
    # 記録されるまで None とし、未実証を実証済みと偽らない。
    return [
        {'mode': 'inspect', 'available': bool(inspect_available),
         'enforcement_version': None,
         'verified_capabilities': ['source.list', 'source.search',
                                   'source.read'] if inspect_available else []},
        {'mode': 'candidate', 'available': bool(candidate_available),
         'enforcement_version': None,
         'verified_capabilities': ['candidate.edit'] if candidate_available else []},
        {'mode': 'operational', 'available': False,
         'enforcement_version': None, 'verified_capabilities': [],
         'unavailable_reason': '本番変更は目的別の操作・承認・復旧契約で扱う'},
    ]


def _target(resource_id, adapter_id, enabled, online, capabilities,
            inspect_available, candidate_available):
    return {
        'resource_id': resource_id,
        'adapter_id': adapter_id,
        # 識別名のみ。接続先アドレス・鍵パス等の実値は出さない。
        'endpoint_identity': resource_id,
        'enabled': bool(enabled),
        'online': online,
        'capabilities': capabilities,
        'environments': _environments(inspect_available, candidate_available),
    }


def build_target_descriptors(status, workspaces=(), isolated=None):
    """remote_status 相当の dict から対象一覧を組み立てる。

    status は RemoteService.status() の戻り値（秘密を含まない）。
    workspaces は登録済みローカルワークスペース名の列。
    isolated は隔離した実行の状態（IsolatedExec.status）。
    """
    status = status or {}
    targets = []
    for name in workspaces or ():
        targets.append(_target(
            'workspace:' + str(name), 'local_workspace', True, True,
            [_cap('source.list', True), _cap('source.search', True),
             _cap('source.read', True), _cap('candidate.edit', True),
             _isolated_cap(isolated),
             _absent('exec.test')],
            True, True))
    ssh_enabled = bool(status.get('ssh_enabled'))
    for name in status.get('ssh_targets') or ():
        reason = None if ssh_enabled else 'SSH方式が無効（/remote の「SSH接続」で変える）'
        targets.append(_target(
            'ssh:' + str(name), 'ssh', ssh_enabled, None,
            [_cap('source.list', ssh_enabled, reason),
             _cap('source.search', ssh_enabled, reason),
             _cap('source.read', ssh_enabled, reason),
             _cap('candidate.edit', ssh_enabled, reason),
             _cap('fixed_operation', ssh_enabled, reason),
             _absent('exec.inspect'),
             _absent('exec.test')],
            ssh_enabled, ssh_enabled))
    agent_enabled = bool(status.get('agent_enabled'))
    for agent in status.get('agents') or ():
        if not isinstance(agent, dict) or agent.get('error'):
            continue
        online = bool(agent.get('online'))
        usable = agent_enabled and online
        if not agent_enabled:
            reason = 'エージェント方式が無効（/remote の「エージェント」で変える）'
        elif not online:
            reason = '常駐エージェントが未接続'
        else:
            reason = None
        name = agent.get('name') or agent.get('agent_id') or 'agent'
        targets.append(_target(
            'agent:' + str(name), 'agent', agent_enabled, online,
            [_cap('source.list', usable, reason),
             _cap('source.search', usable, reason),
             _cap('source.read', usable, reason),
             _cap('candidate.edit', usable, reason),
             _cap('fixed_operation', usable, reason),
             _absent('exec.inspect'),
             _absent('exec.test')],
            usable, usable))
    github_enabled = bool(status.get('github_enabled'))
    for name in status.get('github_sources') or ():
        reason = None if github_enabled else 'GitHub方式が無効（/remote の「GitHub」で変える）'
        targets.append(_target(
            'github:' + str(name), 'github', github_enabled, None,
            [_cap('source.list', github_enabled, reason),
             _cap('source.read', github_enabled, reason),
             _cap('git.fetch', github_enabled, reason),
             # GitHub自体はホスト実行器ではない（確定設計 §1）。
             _absent('exec.inspect', 'GitHubは実行環境ではない'),
             _absent('exec.test', 'GitHubは実行環境ではない')],
            github_enabled, False))
    return targets
