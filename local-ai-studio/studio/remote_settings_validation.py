"""remote設定の検証・表示整形（R-02機能分割）。

保存・読込の基盤は remote_settings.RemoteSettingsStore が持ち、
ここは許可ネットワーク判定と、SSH／エージェント／GitHub設定の
検証・要約だけを行う。ファイルへは書かない。
"""
import ipaddress
import re

from .github_source import GitHubSourceConfig
from .retention import (DEFAULT_AUDIT_RETENTION_DAYS,
                        DEFAULT_COPY_RETENTION_DAYS,
                        DEFAULT_WORKTREE_RETENTION_DAYS,
                        validate_retention_days)
from .ssh_executor import SshTargetConfig, validate_test_profiles

# 登録名（ターゲット名・ソース名）は識別子として安全な文字だけに限る。
_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
# プロキシ経由を示すヘッダー。付いていたら localhost 直接とはみなさない。
_FORWARDED_HEADERS = ('x-forwarded-for', 'x-forwarded-host', 'forwarded',
                      'x-real-ip')
_TOP_KEYS = {'allow_isolated_exec', 'allow_web_search', 'allow_ssh', 'ssh_targets', 'agent', 'allow_github_source',
             'github_sources', 'config_allowed_networks',
             'audit_retention_days', 'worktree_retention_days',
             'candidate_copy_retention_days'}
# 設定変更を許可する送信元の初期値。このPC自身だけ。設置先のLAN・VPNは
# 環境ごとに違い、推測した範囲を開けると他人のPCを許可しかねないため、
# config.local.json の development.remote.config_allowed_networks へ
# 利用者が明示したときだけ許可する。
DEFAULT_ALLOWED_NETWORKS = ['localhost']
_AGENT_KEYS = {'enabled', 'lease_seconds', 'db_path'}
_GITHUB_KEYS = {'repository_root', 'worktree_root', 'branch', 'remote',
                'base_sha', 'base_branch', 'enabled',
                'allow_check_execution', 'allow_github_write',
                'github_repo', 'test_profiles',
                'verification_record_path', 'exit_record_path',
                'git_timeout_seconds', 'worktree_retention_days'}


class SettingsError(ValueError):
    """設定入力・保存に関する明示エラー（UI にそのまま表示する）。"""


def is_loopback_host(host):
    """クライアントホストがループバックかどうかを判定する。"""
    if not host or not isinstance(host, str):
        return False
    lowered = host.strip().lower().strip('[]')
    if lowered == 'localhost':
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def validate_allowed_networks(value):
    """config_allowed_networks を検証する。公開網は設定ミスとして拒否する。"""
    if value is None:
        return list(DEFAULT_ALLOWED_NETWORKS)
    if not isinstance(value, list) or not value or len(value) > 16:
        raise SettingsError(
            'config_allowed_networks は1〜16件のリストで指定してください')
    out = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise SettingsError(f'許可ネットワークが不正です: {entry!r}')
        entry = entry.strip()
        if entry.lower() == 'localhost':
            out.append('localhost')
            continue
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            raise SettingsError(
                f'許可ネットワークが不正です（CIDR形式）: {entry!r}') from None
        # 公開インターネットを含む範囲は、設定変更の入口を広げすぎるため
        # ローカルconfigでも許可しない。private/loopback/link-localのみ。
        if not (network.is_private or network.is_loopback
                or network.is_link_local):
            raise SettingsError(
                f'公開ネットワークは許可範囲にできません: {entry!r}')
        out.append(str(network))
    return out


def is_allowed_client(client_host, allowed_networks=None):
    """直接接続の送信元IPが許可ネットワーク内かどうかを判定する。"""
    if not client_host or not isinstance(client_host, str):
        return False
    networks = validate_allowed_networks(allowed_networks)
    host = client_host.strip().lower().strip('[]')
    if host == 'localhost':
        return 'localhost' in networks or is_loopback_host(host)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    for entry in networks:
        if entry == 'localhost':
            if ip.is_loopback:
                return True
        elif ip in ipaddress.ip_network(entry):
            return True
    return False


def require_allowed_client(client_host, headers=None, allowed_networks=None):
    """設定変更を許可ネットワークからの直接アクセスだけに制限する。

    送信元IPは直接接続のもので判定し、X-Forwarded-For は信頼しない
    （偽装できるため）。転送ヘッダーが付いている場合はプロキシ経由と
    みなして拒否する。これにより外部公開ゲートウェイ経由では、送信元が
    localhost に見えても設定変更できない。
    """
    headers = headers or {}
    lowered = {str(k).lower() for k in headers}
    if lowered & set(_FORWARDED_HEADERS):
        raise SettingsError(
            '設定変更は許可ネットワークからの直接アクセス、または'
            'adminロールでログインした場合のみ許可されます'
            '（プロキシ経由の未ログイン・operator/chatでは変更できません）')
    if not is_allowed_client(client_host, allowed_networks):
        raise SettingsError(
            '設定変更は許可ネットワーク（localhost / LAN / VPN）からの'
            '直接アクセス、またはadminロールでログインした場合のみ許可されます')


def require_loopback(client_host, headers=None):
    """後方互換: localhost のみに絞った判定。"""
    require_allowed_client(client_host, headers, ['localhost'])


def _check_name(name, label):
    if not isinstance(name, str) or not _NAME.match(name):
        raise SettingsError(
            f'{label}名が不正です（英数字と ._- のみ、64文字まで）: {name!r}')
    return name


def _check_bool(value, label):
    if not isinstance(value, bool):
        raise SettingsError(f'{label} は true / false で指定してください')
    return value


def _check_retention(value, label, default):
    try:
        return validate_retention_days(value, label, default=default)
    except ValueError as e:
        raise SettingsError(str(e)) from None


def _validate_ssh_target(name, data):
    """SSHターゲット1件を検証し、config保存用の正規化dictを返す。"""
    if not isinstance(data, dict):
        raise SettingsError(f'SSHターゲット {name} はオブジェクトで指定してください')
    # 鍵パスはバックスラッシュ区切りのまま保存すると \.ssh の \ が
    # 消える経路があったため、Windowsでも有効な / 区切りへ正規化する。
    # UI側でも同じ変換をするが、API直接入力でも壊れないようここでも行う。
    if isinstance(data.get('key_file'), str):
        data = {**data, 'key_file': data['key_file'].replace('\\', '/')}
    # 検証は既存の SshTargetConfig に任せる（ホスト形式・LAN限定・
    # ポート・パス・テストプロファイルまで一括で見る）。鍵の中身は読まない。
    try:
        cfg = SshTargetConfig.from_dict(name, data)
    except ValueError as e:
        raise SettingsError(f'SSHターゲット {name}: {e}') from None
    out = {
        'host': cfg.host,
        'port': cfg.port,
        'user': cfg.user,
        'key_file': cfg.key_path,
        'project_root': cfg.remote_root,
        'worktree_root': cfg.worktree_root,
        'allowed': cfg.allowed,
        'allow_public_host': cfg.allow_public_host,
        'agent_mode': cfg.agent_mode,
        'test_profiles': cfg.test_profiles,
    }
    # 任意項目は指定されたときだけ残し、configを不必要に膨らませない。
    for key in ('connect_timeout_seconds', 'operation_timeout_seconds',
                'known_hosts_path'):
        if data.get(key) is not None:
            out[key] = getattr(cfg, key)
    # worktree保持日数の個別指定がある場合だけ残す。無ければ全体設定
    # （remote.worktree_retention_days、既定7日）が効く。不正値は
    # SshTargetConfig.from_dict の検証で既に弾かれている。
    if data.get('worktree_retention_days') is not None:
        out['worktree_retention_days'] = cfg.worktree_retention_days
    return out


def _validate_github_source(name, data):
    """GitHubソース1件を検証し、config保存用の正規化dictを返す。"""
    if not isinstance(data, dict):
        raise SettingsError(f'GitHubソース {name} はオブジェクトで指定してください')
    unknown = set(data) - _GITHUB_KEYS
    if unknown:
        raise SettingsError(
            f'GitHubソース {name}: 未知の設定項目です: '
            + ', '.join(sorted(unknown)))
    for key in ('repository_root', 'worktree_root', 'branch'):
        if not data.get(key):
            raise SettingsError(f'GitHubソース {name}: {key} が必要です')
    try:
        cfg = GitHubSourceConfig(
            repository_root=data['repository_root'],
            worktree_root=data['worktree_root'],
            branch=data['branch'],
            remote=data.get('remote') or 'origin',
            base_sha=data.get('base_sha') or None,
            enabled=_check_bool(data.get('enabled', True),
                                f'GitHubソース {name} の enabled'),
            allow_check_execution=_check_bool(
                data.get('allow_check_execution', False),
                f'GitHubソース {name} の allow_check_execution'),
            test_profiles=data.get('test_profiles') or {},
            verification_record_path=data.get('verification_record_path'),
            git_timeout_seconds=data.get('git_timeout_seconds', 120),
            worktree_retention_days=validate_retention_days(
                data.get('worktree_retention_days'),
                'worktree_retention_days',
                default=DEFAULT_WORKTREE_RETENTION_DAYS),
            base_branch=data.get('base_branch') or 'main',
            allow_github_write=_check_bool(
                data.get('allow_github_write', False),
                f'GitHubソース {name} の allow_github_write'),
            github_repo=data.get('github_repo') or None,
            exit_record_path=data.get('exit_record_path'))
    except SettingsError:
        raise
    except Exception as e:  # GitHubSourceError 等をUI向けエラーへ寄せる
        raise SettingsError(f'GitHubソース {name}: {e}') from None
    out = {
        'repository_root': str(cfg.repository_root),
        'worktree_root': str(cfg.worktree_root),
        'branch': cfg.branch,
        'remote': cfg.remote,
        'enabled': cfg.enabled,
        'allow_check_execution': cfg.allow_check_execution,
        # 固定作業ブランチ1本の出口実行。書き込み許可は初期無効で、
        # 有効化はこの設定画面（許可ネットワーク）かローカルconfigのみ。
        'base_branch': cfg.base_branch,
        'allow_github_write': cfg.allow_github_write,
        'test_profiles': cfg.test_profiles,
    }
    if cfg.github_repo:
        out['github_repo'] = cfg.github_repo
    if data.get('exit_record_path'):
        out['exit_record_path'] = str(cfg.exit_record_path)
    if cfg.base_sha:
        out['base_sha'] = cfg.base_sha
    if data.get('verification_record_path'):
        out['verification_record_path'] = str(cfg.verification_record_path)
    if data.get('git_timeout_seconds') is not None:
        out['git_timeout_seconds'] = cfg.git_timeout_seconds
    # 個別指定がある場合だけ残す。無ければ全体設定
    # （remote.worktree_retention_days）が効く。
    if data.get('worktree_retention_days') is not None:
        out['worktree_retention_days'] = cfg.worktree_retention_days
    return out


def validate_remote_settings(payload):
    """remote設定全体を検証・正規化する。不正なら何も保存させない。"""
    if not isinstance(payload, dict):
        raise SettingsError('remote設定はオブジェクトで指定してください')
    unknown = set(payload) - _TOP_KEYS
    if unknown:
        raise SettingsError('未知の設定項目です: ' + ', '.join(sorted(unknown)))

    ssh_targets = payload.get('ssh_targets') or {}
    if not isinstance(ssh_targets, dict):
        raise SettingsError('ssh_targets はオブジェクトで指定してください')
    github_sources = payload.get('github_sources') or {}
    if not isinstance(github_sources, dict):
        raise SettingsError('github_sources はオブジェクトで指定してください')
    agent = payload.get('agent') or {}
    if not isinstance(agent, dict):
        raise SettingsError('agent はオブジェクトで指定してください')
    unknown_agent = set(agent) - _AGENT_KEYS
    if unknown_agent:
        raise SettingsError(
            'agent の未知の設定項目です: ' + ', '.join(sorted(unknown_agent)))
    lease = agent.get('lease_seconds', 120)
    if type(lease) is not int or not 10 <= lease <= 3600:
        raise SettingsError('agent.lease_seconds は10〜3600の整数で指定してください')
    # テストプロファイル単体の検証も既存関数を通す（形式の二重定義を避ける）。
    for label, group in (('ssh_targets', ssh_targets),
                         ('github_sources', github_sources)):
        for entry in group.values():
            if isinstance(entry, dict) and entry.get('test_profiles'):
                try:
                    validate_test_profiles(entry['test_profiles'])
                except ValueError as e:
                    raise SettingsError(f'{label}: {e}') from None

    agent_out = {
        'enabled': _check_bool(agent.get('enabled', False), 'agent.enabled'),
        'lease_seconds': lease,
    }
    if agent.get('db_path'):
        if not isinstance(agent['db_path'], str) or '\x00' in agent['db_path']:
            raise SettingsError('agent.db_path が不正です')
        agent_out['db_path'] = agent['db_path']

    return {
        'audit_retention_days': _check_retention(
            payload.get('audit_retention_days'), 'audit_retention_days',
            DEFAULT_AUDIT_RETENTION_DAYS),
        'worktree_retention_days': _check_retention(
            payload.get('worktree_retention_days'), 'worktree_retention_days',
            DEFAULT_WORKTREE_RETENTION_DAYS),
        'candidate_copy_retention_days': _check_retention(
            payload.get('candidate_copy_retention_days'),
            'candidate_copy_retention_days', DEFAULT_COPY_RETENTION_DAYS),
        'config_allowed_networks': validate_allowed_networks(
            payload.get('config_allowed_networks')),
        'allow_isolated_exec': _check_bool(
            payload.get('allow_isolated_exec', False), 'allow_isolated_exec'),
        'allow_web_search': _check_bool(
            payload.get('allow_web_search', False), 'allow_web_search'),
        'allow_ssh': _check_bool(payload.get('allow_ssh', False), 'allow_ssh'),
        'ssh_targets': {
            _check_name(name, 'SSHターゲット'): _validate_ssh_target(name, data)
            for name, data in ssh_targets.items()},
        'agent': agent_out,
        'allow_github_source': _check_bool(
            payload.get('allow_github_source', False), 'allow_github_source'),
        'github_sources': {
            _check_name(name, 'GitHubソース'): _validate_github_source(name, data)
            for name, data in github_sources.items()},
    }


def settings_summary(remote):
    """監査ログ用の要約。鍵パス・トークン等の秘密情報は含めない。"""
    agent = remote.get('agent') or {}
    return {
        'allow_isolated_exec': bool(remote.get('allow_isolated_exec')),
        'allow_web_search': bool(remote.get('allow_web_search')),
        'allow_ssh': bool(remote.get('allow_ssh')),
        'ssh_targets': sorted(remote.get('ssh_targets') or {}),
        'agent_enabled': bool(agent.get('enabled')),
        'allow_github_source': bool(remote.get('allow_github_source')),
        'github_sources': sorted(remote.get('github_sources') or {}),
        'audit_retention_days': remote.get('audit_retention_days'),
        'worktree_retention_days': remote.get('worktree_retention_days'),
        'candidate_copy_retention_days': remote.get(
            'candidate_copy_retention_days'),
    }
