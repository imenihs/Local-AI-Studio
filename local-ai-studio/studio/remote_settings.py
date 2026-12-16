"""Web UI から remote 設定（SSH / エージェント / GitHub）を管理するための基盤。

従来、権限設定はローカル config の手編集のみだった。手編集が面倒という
要望に応え、Web UI から設定できるようにする。ただし安全性は落とさない:

- 設定変更 API は許可ネットワーク（初期値: localhost + LAN
  192.168.1.0/24 + OpenVPN 10.8.0.0/24）からの直接アクセス、または
  admin ユーザセッション（プロキシ経由含む）の場合だけ許可する
  （admin 判定は integration.py の共通ゲート）。許可範囲はローカルconfigの
  development.remote.config_allowed_networks でのみ変更でき、Web UIからは
  変更できない。送信元IPは直接接続のもので判定し、X-Forwarded-For は
  信頼しない（プロキシ経由を示すヘッダー付きは許可ネットワークとして
  数えない）。
- 既存の Bearer 認証ミドルウェアもそのまま通る（許可ネットワーク限定は追加の壁）。
- 変更前に UI で内容確認（confirm=true 必須）、変更後は監査ログへ記録する。
  監査ログには有効化フラグと登録名だけを書き、鍵パス・トークン等の
  秘密情報は記録しない。
- SSH 秘密鍵はパスだけを扱い、中身は読まない・受け取らない。
- 入力は保存前にすべて検証する（ホスト形式・ポート・パス・テスト
  プロファイル等）。不正値は明示エラーで、部分保存はしない。
- 保存先は常に config.local.json（git管理外のユーザ設定）だけ。
  配布 config.json は読み取り専用として扱い、実行時に一切書き換えない
  （ユーザ設定と配布既定値を分離し、設定保存が git 追跡ファイルを汚して
  pull を塞いだり、注入された値が配布物へ混ざったりするのを防ぐ）。
  既存の config.local.json を壊さないよう、ディスク上の現在値を読み直して
  development.remote だけを差し替え、バックアップを作ってから原子的に
  書き込む。config.json 側にだけ定義され UI で削除された SSH対象 /
  GitHubソースは、config.local.json 側に墓標（null）を書いて深いマージで
  復活しないようにする（config.json は触らない）。
  書き込み先が config.local.json 以外になる経路はコード上持たず、
  シンボリックリンク越しの書き込みも拒否する。
"""
import copy
import ipaddress
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from .github_source import GitHubSourceConfig
from .retention import (DEFAULT_AUDIT_RETENTION_DAYS,
                        DEFAULT_WORKTREE_RETENTION_DAYS, append_daily_jsonl,
                        validate_retention_days)
from .ssh_executor import SshTargetConfig, validate_test_profiles

# 登録名（ターゲット名・ソース名）は識別子として安全な文字だけに限る。
_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
# プロキシ経由を示すヘッダー。付いていたら localhost 直接とはみなさない。
_FORWARDED_HEADERS = ('x-forwarded-for', 'x-forwarded-host', 'forwarded',
                      'x-real-ip')
_TOP_KEYS = {'allow_ssh', 'ssh_targets', 'agent', 'allow_github_source',
             'github_sources', 'config_allowed_networks',
             'audit_retention_days', 'worktree_retention_days'}
# 設定変更を許可する送信元の初期値。localhost + 自宅LAN + OpenVPN既定網。
DEFAULT_ALLOWED_NETWORKS = ['localhost', '192.168.1.0/24', '10.8.0.0/24']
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
        'config_allowed_networks': validate_allowed_networks(
            payload.get('config_allowed_networks')),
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
        'allow_ssh': bool(remote.get('allow_ssh')),
        'ssh_targets': sorted(remote.get('ssh_targets') or {}),
        'agent_enabled': bool(agent.get('enabled')),
        'allow_github_source': bool(remote.get('allow_github_source')),
        'github_sources': sorted(remote.get('github_sources') or {}),
        'audit_retention_days': remote.get('audit_retention_days'),
        'worktree_retention_days': remote.get('worktree_retention_days'),
    }


class RemoteSettingsStore:
    """remote設定の読み書き。保存先は config.local.json のみ。

    配布 config.json は読み取り専用で、ここから書き込む経路は無い。
    保存は既存 local 設定へのマージ＋バックアップ＋原子的置換。
    """

    # ユーザ設定の保存先ファイル名。配布 config.json と混同しないよう固定。
    LOCAL_CONFIG_NAME = 'config.local.json'
    DISTRIBUTED_CONFIG_NAME = 'config.json'

    def __init__(self, base, audit_retention_days=None):
        self.base = Path(base)
        self._lock = threading.Lock()
        # 明示指定が無ければ監査記録時に config から読む。
        self._audit_retention_days = (
            validate_retention_days(audit_retention_days,
                                    'audit_retention_days')
            if audit_retention_days is not None else None)

    @property
    def _local_path(self):
        return self.base / self.LOCAL_CONFIG_NAME

    @property
    def _distributed_path(self):
        return self.base / self.DISTRIBUTED_CONFIG_NAME

    def _read_json(self, path):
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except ValueError as e:
            raise SettingsError(f'{path.name} がJSONとして読めません: {e}') from None
        if not isinstance(data, dict):
            raise SettingsError(f'{path.name} はJSONオブジェクトである必要があります')
        return data

    def current_remote(self, merged_config):
        """現在の有効な remote 設定（表示用。秘密情報は含まない形に整える）。"""
        dev = (merged_config or {}).get('development') or {}
        remote = dev.get('remote') if isinstance(dev, dict) else None
        remote = copy.deepcopy(remote) if isinstance(remote, dict) else {}
        # 墓標(null)が未マージのまま来ても表示・編集対象にしない。
        for group in ('ssh_targets', 'github_sources'):
            entries = remote.get(group)
            if isinstance(entries, dict):
                remote[group] = {k: v for k, v in entries.items()
                                 if v is not None}
        # 表示・編集用に不足キーを補う。既存の未知キーはそのまま見せる。
        remote.setdefault('config_allowed_networks',
                          list(DEFAULT_ALLOWED_NETWORKS))
        remote.setdefault('allow_ssh', False)
        remote.setdefault('ssh_targets', {})
        remote.setdefault('agent', {'enabled': False, 'lease_seconds': 120})
        remote.setdefault('allow_github_source', False)
        remote.setdefault('github_sources', {})
        remote.setdefault('audit_retention_days',
                          DEFAULT_AUDIT_RETENTION_DAYS)
        remote.setdefault('worktree_retention_days',
                          DEFAULT_WORKTREE_RETENTION_DAYS)
        return remote

    def _write_local_json(self, data):
        """config.local.json へバックアップ＋原子的に書き込み、バックアップ名を返す。

        保存先はこの関数で config.local.json に固定する。配布 config.json
        へ書く経路は持たない。config.local.json 自体がシンボリックリンク
        の場合は、リンク先（配布ファイル等）を上書きしないよう拒否する。
        一時ファイルとバックアップは排他作成し、事前に仕込まれた
        シンボリックリンクを辿って別ファイルを書き換えることも防ぐ。
        """
        path = self._local_path
        if path.is_symlink():
            raise SettingsError(
                'config.local.json がシンボリックリンクのため保存できません'
                '（リンクを外して実ファイルにしてください）')
        backup = None
        if path.is_file():
            stamp = time.strftime('%Y%m%d%H%M%S')
            suffix = 0
            while True:
                name = (f'{path.name}.bak-{stamp}' if suffix == 0
                        else f'{path.name}.bak-{stamp}-{suffix}')
                candidate = path.with_name(name)
                try:
                    # 'xb' 排他作成: 既存ファイル/リンクがあれば失敗する。
                    with open(candidate, 'xb') as fh:
                        fh.write(path.read_bytes())
                except FileExistsError:
                    suffix += 1
                    continue
                backup = candidate
                break
        # 書き込み途中の破損を避けるため、一時ファイル経由で置き換える。
        # mkstemp は排他作成なので、仕込まれたリンクを辿らない。
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.base), prefix=path.name + '.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                fh.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return backup.name if backup else None

    def _distributed_remote(self):
        """配布 config.json の development.remote を読むだけ（書き込まない）。

        壊れた配布ファイルは保存前に弾く。ファイルが無ければ空扱い。
        """
        if not self._distributed_path.is_file():
            return {}
        data = self._read_json(self._distributed_path)
        development = data.get('development')
        remote = (development.get('remote')
                  if isinstance(development, dict) else None)
        return remote if isinstance(remote, dict) else {}

    def _with_tombstones(self, remote):
        """保存用 remote に、配布側で削除済み項目の墓標(null)を足す。

        config.json 側にだけ定義され保存内容に無い SSH対象 / GitHub
        ソースは、そのままでは深いマージで復活する。配布ファイルを
        書き換える代わりに、config.local.json 側へ null を書いて
        マージ時に消す（local_config.merge / load_merged_config 参照）。
        戻り値は保存用コピーで、呼び出し側へ返す remote は汚さない。
        """
        stored = copy.deepcopy(remote)
        distributed = self._distributed_remote()
        for group in ('ssh_targets', 'github_sources'):
            entries = distributed.get(group)
            if not isinstance(entries, dict):
                continue
            for name in entries:
                if isinstance(name, str) and name not in stored[group]:
                    stored[group][name] = None
        return stored

    def save(self, payload, preserve_allowed_networks=None):
        """検証済み remote 設定を config.local.json へ保存する。

        配布 config.json は読み取り専用で、ここでは一切書き換えない。
        config_allowed_networks はローカルconfigでのみ変更できるため、
        preserve_allowed_networks が渡された場合は payload の値を無視して
        現在値を保持する（許可範囲をWeb UIから広げさせない）。
        config.local.json が壊れている場合は上書きせず明示エラーにする
        （黙って配布側へ逃がしたり、既存のユーザ設定を消したりしない）。
        """
        remote = validate_remote_settings(payload)
        if preserve_allowed_networks is not None:
            remote['config_allowed_networks'] = validate_allowed_networks(
                preserve_allowed_networks)
        with self._lock:
            # 読み取りを全部終えてから書く。壊れたファイルがあれば
            # 何も書かずに弾く。
            data = self._read_json(self._local_path)
            stored_remote = self._with_tombstones(remote)
            # 既存のユーザ設定（remote 以外）を壊さないよう、
            # development.remote だけを差し替える。
            development = data.get('development')
            if not isinstance(development, dict):
                development = {}
                data['development'] = development
            development['remote'] = stored_remote
            backup = self._write_local_json(data)
        # config_backup は後方互換のため残すが、配布 config.json は
        # もう書き換えないので常に None。
        return {'remote': remote, 'saved_to': self.LOCAL_CONFIG_NAME,
                'backup': backup, 'config_backup': None}

    def load_merged_config(self):
        """config.json + config.local.json を local_config と同じ規則で読む。

        保存直後に再起動なしで反映するため、ディスクから読み直す。
        ssh_targets / github_sources の null は墓標として配布側の
        定義を消す（local_config.merge と同じ規則を保つこと）。
        """
        tombstone_groups = {('development', 'remote', 'ssh_targets'),
                            ('development', 'remote', 'github_sources')}

        def merge(default, override, path=()):
            if isinstance(default, dict) and isinstance(override, dict):
                out = dict(default)
                for key, value in override.items():
                    if value is None and path in tombstone_groups:
                        out.pop(key, None)
                    elif key in default:
                        out[key] = merge(default[key], value, path + (key,))
                    elif path + (key,) in tombstone_groups \
                            and isinstance(value, dict):
                        out[key] = {k: v for k, v in value.items()
                                    if v is not None}
                    else:
                        out[key] = value
                return out
            return override
        config = self._read_json(self._distributed_path)
        if self._local_path.is_file():
            config = merge(config, self._read_json(self._local_path))
        return config

    # --- 監査ログ -----------------------------------------------------------
    def _audit_retention(self):
        """監査ログ保持日数。config が読めなければ既定値で記録を続ける。"""
        if self._audit_retention_days is not None:
            return self._audit_retention_days
        try:
            remote = self.current_remote(self.load_merged_config())
            return validate_retention_days(
                remote.get('audit_retention_days'), 'audit_retention_days',
                default=DEFAULT_AUDIT_RETENTION_DAYS)
        except Exception:
            # 設定が壊れていても監査記録自体は止めない（既定14日）。
            return DEFAULT_AUDIT_RETENTION_DAYS

    def audit(self, action, summary, client='allowed_network'):
        """設定変更を監査ログへ記録する（秘密情報は summary に入れない）。

        日次ファイル（remote-settings-audit-YYYY-MM-DD.jsonl）へ追記し、
        保持期間（既定14日）を過ぎた日次ファイルだけを削除する。
        日付なしの旧形式ファイルは消さず、追記もしない。
        """
        path = self.base.parent / 'runtime' / 'remote-settings-audit.jsonl'
        entry = {'ts': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                 'action': action, 'client': client, 'summary': summary}
        with self._lock:
            append_daily_jsonl(path, entry, self._audit_retention())
        return entry
