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
  ``allow_public_host`` is set in local config. Hostnames are resolved
  before connecting: a resolution outside the LAN/VPN range, or one
  that changed since the first verified resolution, is refused (DNS
  rebinding), and ssh is pinned to the verified address via
  ``Hostname``/``HostKeyAlias``. IP literals skip resolution.
- The base commit SHA observed by ``repo_state`` is pinned; ``apply_files``
  (and ``create_worktree``) with a different SHA is refused locally before
  anything is sent, and the agent re-checks it on the target.
- Timeout, cancellation and connection loss are explicit result statuses;
  an operation that did not run is never reported as success.

The transport is injectable (a callable) so tests need no real SSH.

日本語メモ: LAN内対象PCへのSSH接続アダプタ。任意シェル禁止・鍵認証のみ・
LAN限定・明示許可（allowed）が前提。基準SHAを固定し、不一致の適用は
送信前に拒否する。秘密鍵の中身は読まない・ログに出さない。

階層整理メモ: 実装は機能別サブモジュール（config / failures / transport /
invocation / executor）に分割し、本モジュールは従来の公開APIを
再exportする入口として残す。既存の import パスはそのまま使える。
"""
import os

from ..remote_agent import REMOTE_AGENT_SCRIPT
from .config import (_HOST, _LAN_NETWORKS, _LOCAL_SUFFIXES, _SHELLS, _USER,
                     SshTargetConfig, _validate_remote_root, is_lan_host,
                     validate_test_profiles)
from .executor import SshExecutor
from .failures import _SSH_FAILURE_PATTERNS, classify_ssh_failure
from .host_resolution import (check_resolved_addresses, is_ip_literal,
                              resolve_addresses)
from .transport import (SubprocessTransport, TransportError, TransportResult,
                        TransportTimeout)

_IS_WINDOWS = os.name == 'nt'   # 鍵権限チェックはPOSIXのみ（WindowsはACL管理）

__all__ = [
    'REMOTE_AGENT_SCRIPT', 'SshExecutor', 'SshTargetConfig',
    'SubprocessTransport', 'TransportError', 'TransportResult',
    'TransportTimeout', 'check_resolved_addresses', 'classify_ssh_failure',
    'is_ip_literal', 'is_lan_host', 'resolve_addresses',
    'validate_test_profiles',
]
