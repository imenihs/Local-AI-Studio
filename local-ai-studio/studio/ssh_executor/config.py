"""SSH接続先の設定と、その検証。

役割: ローカル設定由来の接続先（ホスト/ユーザー/鍵パス/ルート）と
固定テストプロファイルを、構築時点で全部検証する。不正な接続先では
実行に進ませないことが安全上の要点。LAN限定判定もここに置き、
名前解決に頼らない純粋な判定を保つ（解決結果は差し替えられ得るため）。
ホスト名の解決結果そのものの検証（DNSリバインディング検出）は
接続直前に host_resolution / executor が行う。設定保存時に解決
しないのは、オフラインでも設定を保存できるようにするため。
秘密鍵の中身は扱わず、パスだけを持つ。
"""
import ipaddress
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from ..remote_ops import validate_profile_name
from ..retention import (DEFAULT_WORKTREE_RETENTION_DAYS,
                         validate_retention_days)

_HOST = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$')
_USER = re.compile(r'^[A-Za-z_][A-Za-z0-9_-]{0,63}$')
_LOCAL_SUFFIXES = ('.local', '.lan', '.home', '.home.arpa', '.internal')
_LAN_NETWORKS = [ipaddress.ip_network(cidr) for cidr in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',  # RFC1918
    '127.0.0.0/8', '169.254.0.0/16',                   # loopback/link-local
    '::1/128', 'fe80::/10', 'fc00::/7')]
_SHELLS = {'sh', 'bash', 'zsh', 'fish', 'cmd', 'cmd.exe', 'powershell',
           'powershell.exe', 'pwsh', 'pwsh.exe'}


def is_lan_host(host):
    """True for private/loopback/link-local IPs and local hostnames.

    Plain hostnames without a dot (``my-pc``) and mDNS/LAN suffixes
    count as local. Public IPs and public FQDNs do not. Names are never
    resolved here: resolution could be redirected, and the check must be a
    pure function of the local config value.
    """
    if not isinstance(host, str) or not host:
        return False
    lowered = host.lower()
    if lowered in ('localhost', '::1'):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        # ip.is_private は文書用TEST-NET等も含むため、LAN範囲を明示する。
        return any(ip in net for net in _LAN_NETWORKS)
    if '.' not in host:
        return True
    return lowered.endswith(_LOCAL_SUFFIXES)


def _validate_remote_root(value, field_name):
    # リモート側の絶対POSIXパスのみ。シェルメタ文字や..は設定ミスとして拒否。
    if (not isinstance(value, str) or not value.startswith('/')
            or len(value) > 400 or any(c in value for c in '\x00\n\r;|&$`\'"\\')
            or '..' in PurePosixPath(value).parts or value == '/'):
        raise ValueError('%s must be an absolute POSIX path on the target'
                         % field_name)
    return str(PurePosixPath(value))


def validate_test_profiles(profiles):
    """Validate locally configured fixed test profiles (argv lists only).

    Mirrors test_runner._validate_profile: a job selects a profile by name
    and can never supply command text.
    """
    if profiles is None:
        return {}
    if not isinstance(profiles, dict):
        raise ValueError('test_profiles must be an object')
    checked = {}
    for name, profile in profiles.items():
        validate_profile_name(name)
        if not isinstance(profile, dict) or set(profile) - {'commands',
                                                            'timeout_seconds'}:
            raise ValueError('Invalid test profile: ' + name)
        commands = profile.get('commands')
        if not isinstance(commands, list) or not 1 <= len(commands) <= 10:
            raise ValueError('Test profile %s needs 1-10 fixed commands' % name)
        for argv in commands:
            if (not isinstance(argv, list) or not 1 <= len(argv) <= 20
                    or any(not isinstance(a, str) or not a or len(a) > 500
                           or '\x00' in a or '\n' in a for a in argv)):
                raise ValueError('Invalid command in test profile %s' % name)
            exe = argv[0].replace('\\', '/')
            if PurePosixPath(exe).name.lower() in _SHELLS:
                raise ValueError('Shell interpreters are not allowed in '
                                 'test profile %s' % name)
            if exe.startswith('/') or ':' in exe.split('/')[0] \
                    or '..' in PurePosixPath(exe).parts:
                raise ValueError('Executable must be a plain name or '
                                 'worktree-relative in test profile %s' % name)
        timeout = profile.get('timeout_seconds', 180)
        if type(timeout) is not int or not 10 <= timeout <= 1800:
            raise ValueError('Invalid timeout_seconds in test profile %s' % name)
        checked[name] = {'commands': [list(c) for c in commands],
                         'timeout_seconds': timeout}
    return checked


@dataclass
class SshTargetConfig:
    """One SSH target, from local config only (design 4.7).

    ``allowed`` is the explicit opt-in and starts False. ``agent_mode`` is
    'stdin' (send the agent script each time) or 'forced_command' (the
    agent is pinned on the target via authorized_keys ``command=`` and
    only the request JSON is sent; recommended for production).
    """

    host: str
    user: str
    key_path: str
    remote_root: str
    name: str = 'ssh-target'
    port: int = 22
    worktree_root: str = None        # default: <remote_root>-worktrees
    allowed: bool = False
    allow_public_host: bool = False
    connect_timeout_seconds: int = 10
    operation_timeout_seconds: int = 600
    known_hosts_path: str = None     # default: ssh's own known_hosts
    agent_mode: str = 'stdin'
    test_profiles: dict = field(default_factory=dict)
    # worktree保持日数。ターゲット個別指定が無ければ全体設定
    # （development.remote.worktree_retention_days）、それも無ければ
    # 既定7日を RemoteService がここへ解決して渡す。呼び出し側の
    # 操作引数では変更できない（固定操作のparamsで指定不可）。
    worktree_retention_days: int = DEFAULT_WORKTREE_RETENTION_DAYS

    def __post_init__(self):
        # 設定値の検証は構築時に全部行い、不正な接続先では実行させない。
        # IP直接指定（IPv6・ゾーン付き含む）はホスト名の形でなくても
        # 許可する。名前解決を挟まないため、接続前の解決検証も不要。
        try:
            ipaddress.ip_address(self.host)
            is_ip = True
        except (ValueError, TypeError):
            is_ip = False
        if not isinstance(self.host, str) or self.host.startswith('-') \
                or (not is_ip and not _HOST.match(self.host)):
            raise ValueError('Invalid SSH host: %r' % (self.host,))
        if not self.allow_public_host and not is_lan_host(self.host):
            raise ValueError(
                'SSH target is not on the LAN (%s); allow addresses '
                'outside the LAN for this target in the SSH section of '
                '/remote' % self.host)
        if not isinstance(self.user, str) or not _USER.match(self.user):
            raise ValueError('Invalid SSH user: %r' % (self.user,))
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError('Invalid SSH port: %r' % (self.port,))
        if not isinstance(self.key_path, str) or not self.key_path \
                or '\x00' in self.key_path or '\n' in self.key_path:
            raise ValueError('key_path (private key file path) is required; '
                             'password authentication is not supported')
        self.remote_root = _validate_remote_root(self.remote_root,
                                                 'remote_root')
        if self.worktree_root is None:
            self.worktree_root = self.remote_root.rstrip('/') + '-worktrees'
        self.worktree_root = _validate_remote_root(self.worktree_root,
                                                   'worktree_root')
        if self.worktree_root == self.remote_root or \
                self.worktree_root.startswith(self.remote_root + '/'):
            # 隔離領域がプロジェクト内にあると既存ツリーを汚すため禁止。
            raise ValueError('worktree_root must be outside remote_root')
        for field_name, value, low, high in (
                ('connect_timeout_seconds', self.connect_timeout_seconds, 1, 120),
                ('operation_timeout_seconds', self.operation_timeout_seconds,
                 10, 3600)):
            if type(value) is not int or not low <= value <= high:
                raise ValueError('Invalid %s: %r' % (field_name, value))
        if self.agent_mode not in ('stdin', 'forced_command'):
            raise ValueError("agent_mode must be 'stdin' or 'forced_command'")
        self.test_profiles = validate_test_profiles(self.test_profiles)
        # 不正な保持日数では実行に進ませない（黙って既定値へ倒すと、
        # 設定したつもりの保持期間と実際の削除範囲が食い違うため）。
        self.worktree_retention_days = validate_retention_days(
            self.worktree_retention_days, 'worktree_retention_days')

    def agent_config(self):
        """Config handed to the remote agent (no credentials, ever)."""
        return {'remote_root': self.remote_root,
                'worktree_root': self.worktree_root,
                'test_profiles': self.test_profiles,
                'worktree_retention_days': self.worktree_retention_days}

    @classmethod
    def from_dict(cls, name, data):
        """Build from a config.json-style dict (design 4.7 field names)."""
        if not isinstance(data, dict):
            raise ValueError('SSH target config must be an object')
        known = {'host', 'port', 'user', 'key_file', 'key_path',
                 'project_root', 'remote_root', 'worktree_root', 'allowed',
                 'allow_public_host', 'connect_timeout_seconds',
                 'operation_timeout_seconds', 'known_hosts_path',
                 'agent_mode', 'test_profiles', 'worktree_retention_days'}
        unknown = set(data) - known
        if unknown:
            raise ValueError('Unknown SSH target config keys: %s'
                             % ', '.join(sorted(unknown)))
        return cls(name=name, host=data.get('host'), user=data.get('user'),
                   key_path=data.get('key_path') or data.get('key_file'),
                   remote_root=data.get('remote_root')
                   or data.get('project_root'),
                   port=data.get('port', 22),
                   worktree_root=data.get('worktree_root'),
                   allowed=bool(data.get('allowed', False)),
                   allow_public_host=bool(data.get('allow_public_host', False)),
                   connect_timeout_seconds=data.get('connect_timeout_seconds', 10),
                   operation_timeout_seconds=data.get(
                       'operation_timeout_seconds', 600),
                   known_hosts_path=data.get('known_hosts_path'),
                   agent_mode=data.get('agent_mode', 'stdin'),
                   test_profiles=data.get('test_profiles') or {},
                   worktree_retention_days=data.get(
                       'worktree_retention_days',
                       DEFAULT_WORKTREE_RETENTION_DAYS))
