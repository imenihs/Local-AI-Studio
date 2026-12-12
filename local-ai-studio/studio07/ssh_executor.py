"""SSH Execution/Source Adapter (design 4: A方式).

Connects to a LAN target PC over SSH and runs only the fixed operations of
``remote_ops`` through the agent script in ``remote_agent``. There is no
arbitrary shell anywhere in this path:

- The ssh argv is built from validated config values only; user/job input
  never enters a shell string. The remote command is the fixed literal
  ``python3 -`` (stdin mode) or absent (forced-command mode, where the
  target's ``authorized_keys`` pins the agent script).
- The request JSON travels on stdin, embedded with ``repr()`` escaping in
  stdin mode, so file contents cannot break out into code.
- Key authentication only, strict host-key checking, forwarding disabled.
  The private key *content* is never read or logged; only its path is
  passed to ssh with ``-i``.
- ``allowed`` defaults to False (explicit local opt-in, like the double
  opt-in of test_runner.py) and the host must be on the LAN unless
  ``allow_public_host`` is set in local config.
- The base commit SHA observed by ``repo_state`` is pinned; ``apply_files``
  (and ``create_worktree``) with a different SHA is refused locally before
  anything is sent, and the agent re-checks it on the target.
- Timeout, cancellation and connection loss are explicit result statuses;
  an operation that did not run is never reported as success.

The transport is injectable (a callable) so tests need no real SSH.

日本語メモ: LAN内対象PCへのSSH接続アダプタ。任意シェル禁止・鍵認証のみ・
LAN限定・明示許可（allowed）が前提。基準SHAを固定し、不一致の適用は
送信前に拒否する。秘密鍵の中身は読まない・ログに出さない。
"""
import ipaddress
import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .remote_agent import REMOTE_AGENT_SCRIPT
from .remote_ops import (AuditLog, ErrorKind, FilePayload, OpRequest,
                         OpResult, OpStatus, Operation, RemoteOpError,
                         mask_secrets, plan_for_requests, standard_plan,
                         validate_job_id, validate_profile_name, validate_sha)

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

    Plain hostnames without a dot (``officekeep-pc``) and mDNS/LAN suffixes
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

    def __post_init__(self):
        # 設定値の検証は構築時に全部行い、不正な接続先では実行させない。
        if not isinstance(self.host, str) or not _HOST.match(self.host) \
                or self.host.startswith('-'):
            raise ValueError('Invalid SSH host: %r' % (self.host,))
        if not self.allow_public_host and not is_lan_host(self.host):
            raise ValueError(
                'SSH target is not on the LAN (%s); set allow_public_host '
                'in local config to permit it explicitly' % self.host)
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

    def agent_config(self):
        """Config handed to the remote agent (no credentials, ever)."""
        return {'remote_root': self.remote_root,
                'worktree_root': self.worktree_root,
                'test_profiles': self.test_profiles}

    @classmethod
    def from_dict(cls, name, data):
        """Build from a config.json-style dict (design 4.7 field names)."""
        if not isinstance(data, dict):
            raise ValueError('SSH target config must be an object')
        known = {'host', 'port', 'user', 'key_file', 'key_path',
                 'project_root', 'remote_root', 'worktree_root', 'allowed',
                 'allow_public_host', 'connect_timeout_seconds',
                 'operation_timeout_seconds', 'known_hosts_path',
                 'agent_mode', 'test_profiles'}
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
                   test_profiles=data.get('test_profiles') or {})


@dataclass
class TransportResult:
    exit_code: int
    stdout: bytes = b''
    stderr: bytes = b''


class TransportTimeout(Exception):
    """The transport exceeded its deadline; the operation did not finish."""


class TransportError(Exception):
    """Connection-level failure (unreachable, reset, ssh not found, ...)."""


class SubprocessTransport:
    """Default transport: run ssh as an argv array, never through a shell."""

    def __init__(self):
        self._proc = None
        self._lock = threading.Lock()

    def __call__(self, argv, stdin_bytes, timeout):
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except OSError as e:
            raise TransportError('Could not start ssh: %s' % e)
        with self._lock:
            self._proc = proc
        try:
            stdout, stderr = proc.communicate(input=stdin_bytes,
                                              timeout=timeout)
        except subprocess.TimeoutExpired:
            # タイムアウト時はsshプロセスを確実に終了させる。リモート側
            # 検査の停止は cancel_checks を別途呼ぶ（設計4.8）。
            proc.kill()
            stdout, stderr = proc.communicate()
            raise TransportTimeout('ssh timed out after %ss' % timeout)
        finally:
            with self._lock:
                self._proc = None
        return TransportResult(proc.returncode, stdout, stderr)

    def cancel(self):
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()
            return True
        return False


class SshExecutor:
    """Source + Execution adapter over SSH for one configured target."""

    def __init__(self, config, transport=None, audit=None):
        if not isinstance(config, SshTargetConfig):
            raise ValueError('config must be an SshTargetConfig')
        self.config = config
        self.transport = transport if transport is not None \
            else SubprocessTransport()
        self.audit = audit if audit is not None else AuditLog()
        self._base_sha = None       # repo_stateで固定した基準SHA
        self._cancelled = threading.Event()
        self._lock = threading.Lock()   # 同一ターゲットへの並行操作禁止

    @property
    def pinned_base_sha(self):
        return self._base_sha

    def pin_base_sha(self, sha):
        """Pin the base SHA explicitly (e.g. chosen by the supervisor)."""
        self._base_sha = validate_sha(sha)
        return self._base_sha

    def cancel(self):
        """Cancel the in-flight operation, if any (best effort)."""
        self._cancelled.set()
        cancel = getattr(self.transport, 'cancel', None)
        return bool(cancel and cancel())

    # --- ssh invocation ---------------------------------------------------
    def build_ssh_argv(self):
        cfg = self.config
        argv = ['ssh',
                '-p', str(cfg.port),
                '-i', cfg.key_path,          # パスのみ渡す。中身は読まない
                '-o', 'BatchMode=yes',       # 対話認証を一切しない
                '-o', 'IdentitiesOnly=yes',
                '-o', 'PasswordAuthentication=no',
                '-o', 'KbdInteractiveAuthentication=no',
                '-o', 'StrictHostKeyChecking=yes',  # 初回自動受入をしない
                '-o', 'ConnectTimeout=%d' % cfg.connect_timeout_seconds,
                '-o', 'ForwardAgent=no',
                '-o', 'ForwardX11=no',
                '-o', 'ClearAllForwardings=yes',
                '-o', 'ServerAliveInterval=15',
                '-o', 'ServerAliveCountMax=4']
        if cfg.known_hosts_path:
            argv += ['-o', 'UserKnownHostsFile=' + cfg.known_hosts_path]
        argv.append('%s@%s' % (cfg.user, cfg.host))
        if cfg.agent_mode == 'stdin':
            # 固定リテラルのみ。ユーザー入力はリモートコマンドに入らない。
            argv += ['python3', '-']
        return argv

    def build_stdin(self, request):
        request_json = json.dumps(request.to_dict(), ensure_ascii=False)
        if self.config.agent_mode == 'forced_command':
            return request_json.encode('utf-8')
        # repr()でエスケープした文字列リテラルとして埋め込むため、
        # ファイル内容がコードとして解釈されることはない。
        payload = ('AGENT_CONFIG_JSON = %r\nREQUEST_JSON = %r\n'
                   % (json.dumps(self.config.agent_config(),
                                 ensure_ascii=False), request_json))
        return (payload + REMOTE_AGENT_SCRIPT).encode('utf-8')

    # --- core execution -----------------------------------------------------
    def execute(self, request):
        """Run one fixed operation; always returns an OpResult.

        Refusals (not allowed, invalid arguments, base-SHA mismatch) happen
        before anything is sent and are audited as such.
        """
        if not isinstance(request, OpRequest):
            raise ValueError('request must be an OpRequest')
        with self._lock:
            return self._execute_locked(request)

    def _refuse(self, request, message, kind=ErrorKind.REFUSED):
        self.audit.refused(request, message, target=self.config.name)
        return OpResult.refused(request.operation, message, kind)

    def _execute_locked(self, request):
        try:
            request.validate()
        except RemoteOpError as e:
            return self._refuse(request, str(e), e.kind)
        if not self.config.allowed:
            # 明示許可が無いターゲットには接続すらしない（初期値False）。
            return self._refuse(
                request, 'SSH target %r is not allowed in local config '
                '(allowed=false)' % self.config.name)
        base_error = self._check_base_pin(request)
        if base_error:
            return self._refuse(request, base_error, ErrorKind.BASE_MISMATCH)
        if self._cancelled.is_set():
            self._cancelled.clear()
            self.audit.refused(request, 'cancelled before start',
                               target=self.config.name)
            return OpResult(operation=request.operation,
                            status=OpStatus.CANCELLED,
                            error_kind=ErrorKind.CANCELLED,
                            error_message='Cancelled before start')
        self.audit.started(request, target=self.config.name)
        started = time.monotonic()
        try:
            outcome = self.transport(self.build_ssh_argv(),
                                     self.build_stdin(request),
                                     self.config.operation_timeout_seconds)
        except TransportTimeout as e:
            result = OpResult(operation=request.operation,
                              status=OpStatus.TIMEOUT,
                              error_kind=ErrorKind.TIMEOUT,
                              error_message=str(e))
            return self._finish(request, result, started)
        except TransportError as e:
            result = OpResult(operation=request.operation,
                              status=OpStatus.FAILED,
                              error_kind=ErrorKind.UNREACHABLE,
                              error_message=str(e))
            return self._finish(request, result, started)
        result = self._parse_outcome(request, outcome)
        if self._cancelled.is_set():
            self._cancelled.clear()
            if not result.succeeded:
                result.status = OpStatus.CANCELLED
                result.error_kind = ErrorKind.CANCELLED
        return self._finish(request, result, started)

    def _check_base_pin(self, request):
        # 基準SHA固定: repo_stateで見たHEADと違う基準への適用・作成を拒否。
        if request.operation in (Operation.APPLY_FILES,
                                 Operation.CREATE_WORKTREE):
            if self._base_sha is None:
                return ('Base SHA is not pinned yet; run repo_state (or '
                        'pin_base_sha) before %s' % request.operation.value)
            if request.base_sha != self._base_sha:
                return ('Base SHA mismatch: pinned %s, requested %s'
                        % (self._base_sha, request.base_sha))
        return None

    def _parse_outcome(self, request, outcome):
        stdout = outcome.stdout.decode('utf-8', 'replace') \
            if isinstance(outcome.stdout, (bytes, bytearray)) \
            else str(outcome.stdout or '')
        stderr = outcome.stderr.decode('utf-8', 'replace') \
            if isinstance(outcome.stderr, (bytes, bytearray)) \
            else str(outcome.stderr or '')
        line = stdout.strip().splitlines()[-1] if stdout.strip() else ''
        try:
            data = json.loads(line)
        except ValueError:
            data = None
        if not isinstance(data, dict) or 'status' not in data:
            # 応答が読めない＝実施結果不明。成功扱いには決してしない。
            kind = ErrorKind.PROTOCOL
            if outcome.exit_code == 255:
                kind = ErrorKind.AUTH if 'permission denied' in stderr.lower() \
                    or 'host key' in stderr.lower() else ErrorKind.UNREACHABLE
            return OpResult(operation=request.operation,
                            status=OpStatus.FAILED,
                            exit_code=outcome.exit_code, error_kind=kind,
                            error_message='No valid agent response (ssh exit '
                            '%s)' % outcome.exit_code,
                            log=mask_secrets(stderr))
        if data.get('operation') != request.operation.value:
            # 固定操作以外への応答・取り違えは拒否として扱う。
            return OpResult(operation=request.operation,
                            status=OpStatus.REFUSED,
                            exit_code=outcome.exit_code,
                            error_kind=ErrorKind.PROTOCOL,
                            error_message='Agent replied for unexpected '
                            'operation: %r' % (data.get('operation'),),
                            log=mask_secrets(stderr))
        try:
            result = OpResult.from_dict(data)
        except RemoteOpError as e:
            return OpResult(operation=request.operation,
                            status=OpStatus.FAILED,
                            exit_code=outcome.exit_code,
                            error_kind=ErrorKind.PROTOCOL,
                            error_message=str(e), log=mask_secrets(stderr))
        if result.exit_code is None:
            result.exit_code = outcome.exit_code
        return result

    def _finish(self, request, result, started):
        if result.duration_ms is None:
            result.duration_ms = int((time.monotonic() - started) * 1000)
        if request.operation is Operation.REPO_STATE and result.succeeded \
                and result.target_sha:
            # 以後のcreate/applyはこのSHAに束縛される。
            self._base_sha = result.target_sha
        self.audit.finished(request, result, target=self.config.name)
        return result

    # --- dry run ------------------------------------------------------------
    def dry_run(self, requests):
        """Plan only; sends nothing and needs no ``allowed`` opt-in."""
        return plan_for_requests(requests, target=self.config.name)

    def standard_plan(self, job_id, files, profile=None, base_sha=None,
                      remove_worktree=False):
        return standard_plan(job_id, files, profile=profile,
                             base_sha=base_sha or self._base_sha,
                             target=self.config.name,
                             remove_worktree=remove_worktree)

    # --- fixed-operation convenience wrappers --------------------------------
    def probe(self, job_id=None):
        return self.execute(OpRequest(Operation.PROBE, job_id=job_id))

    def repo_state(self, job_id=None):
        return self.execute(OpRequest(Operation.REPO_STATE, job_id=job_id))

    def read_instructions(self, paths, job_id=None):
        return self.execute(OpRequest(Operation.READ_INSTRUCTIONS,
                                      job_id=job_id,
                                      params={'paths': list(paths)}))

    def list_files(self, directory=None, job_id=None):
        params = {'directory': directory} if directory else {}
        return self.execute(OpRequest(Operation.LIST_FILES, job_id=job_id,
                                      params=params))

    def read_files(self, paths, job_id=None):
        return self.execute(OpRequest(Operation.READ_FILES, job_id=job_id,
                                      params={'paths': list(paths)}))

    def create_worktree(self, job_id, base_sha=None):
        return self.execute(OpRequest(
            Operation.CREATE_WORKTREE, job_id=validate_job_id(job_id),
            base_sha=base_sha or self._base_sha))

    def apply_files(self, job_id, files, base_sha=None):
        payloads = [f if isinstance(f, FilePayload) else FilePayload(**f)
                    for f in files]
        return self.execute(OpRequest(
            Operation.APPLY_FILES, job_id=validate_job_id(job_id),
            base_sha=base_sha or self._base_sha, files=payloads))

    def run_checks(self, job_id, profile):
        return self.execute(OpRequest(
            Operation.RUN_CHECKS, job_id=validate_job_id(job_id),
            base_sha=self._base_sha,
            params={'profile': validate_profile_name(profile)}))

    def collect_diff(self, job_id):
        return self.execute(OpRequest(Operation.COLLECT_DIFF,
                                      job_id=validate_job_id(job_id),
                                      base_sha=self._base_sha))

    def remove_worktree(self, job_id):
        return self.execute(OpRequest(Operation.REMOVE_WORKTREE,
                                      job_id=validate_job_id(job_id),
                                      base_sha=self._base_sha))

    def cancel_checks(self, job_id):
        return self.execute(OpRequest(Operation.CANCEL_CHECKS,
                                      job_id=validate_job_id(job_id),
                                      base_sha=self._base_sha))
