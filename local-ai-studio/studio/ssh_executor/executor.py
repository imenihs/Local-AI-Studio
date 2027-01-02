"""SSH経由の固定操作実行（オーケストレーション）。

役割: 検証・明示許可・基準SHA固定・監査・transport実行・結果確定の
順序を守って1操作を実行する。拒否は送信前に行い、監査の開始記録が
書けない操作は実行しない（fail-closed）。argv構築や応答解釈の詳細は
invocation、接続先検証は config、プロセス実行は transport に分離し、
ここは「いつ・何を許して実行するか」だけに集中する。
"""
import threading
import time

from ..remote_ops import (AuditLog, ErrorKind, FilePayload, OpRequest,
                          OpResult, OpStatus, Operation, RemoteOpError,
                          mask_secrets, plan_for_requests, standard_plan,
                          validate_job_id, validate_profile_name, validate_sha)
from .config import SshTargetConfig
from .host_resolution import (check_resolved_addresses, is_ip_literal,
                              resolve_addresses)
from .invocation import build_ssh_argv as _build_ssh_argv
from .invocation import build_stdin as _build_stdin
from .invocation import check_key_files as _check_key_files_impl
from .invocation import parse_outcome as _parse_outcome_impl
from .transport import SubprocessTransport, TransportError, TransportTimeout


class SshExecutor:
    """Source + Execution adapter over SSH for one configured target."""

    def __init__(self, config, transport=None, audit=None, resolver=None):
        if not isinstance(config, SshTargetConfig):
            raise ValueError('config must be an SshTargetConfig')
        self.config = config
        self.transport = transport if transport is not None \
            else SubprocessTransport()
        self.audit = audit if audit is not None else AuditLog()
        # resolver は名前解決の差し替え口（テストで実DNSを使わない）。
        self._resolver = resolver
        self._base_sha = None       # repo_stateで固定した基準SHA
        # 初回検証を通った解決結果の固定。変化したら接続を拒否する
        # （DNSリバインディング検出。host_resolution 参照）。
        self._pinned_addresses = None
        self._resolved_ip = None    # 直近に検証した接続先IP（argv固定用）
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

    @property
    def pinned_addresses(self):
        """検証済み解決結果の固定（未解決・IP直接指定では None）。"""
        return self._pinned_addresses

    # --- ssh invocation（詳細は invocation.py。委譲だけをここに残す） ---
    def build_ssh_argv(self):
        # 直近に検証した解決済みIPがあれば接続先をそれに固定する。
        # 未検証の段階（実行前）では従来通りホスト名のargvを返す。
        return _build_ssh_argv(self.config, self._resolved_ip)

    def _check_host_resolution(self):
        """接続前の名前解決検証。拒否理由 (message, kind) か None。

        IP直接指定は従来通り解決しない。ホスト名は毎回解決し、
        許可範囲外・固定済み集合からの変化・解決失敗を接続前に拒否
        する。検証を通った場合だけ固定と接続先IPを更新する。
        """
        host = self.config.host
        if is_ip_literal(host):
            self._resolved_ip = None
            return None
        try:
            addresses = resolve_addresses(host, self._resolver)
        except OSError as e:
            return ('SSH host %r could not be resolved: %s'
                    % (host, e), ErrorKind.UNREACHABLE)
        error = check_resolved_addresses(
            host, addresses,
            allow_public_host=self.config.allow_public_host,
            pinned=self._pinned_addresses)
        if error:
            return error, ErrorKind.REFUSED
        self._pinned_addresses = frozenset(addresses)
        # 接続先は解決順の先頭に固定する（sshの再解決を挟まない）。
        self._resolved_ip = addresses[0]
        return None

    def build_stdin(self, request):
        # パッケージ入口の REMOTE_AGENT_SCRIPT を参照する（差し替え互換のため）。
        from . import REMOTE_AGENT_SCRIPT
        return _build_stdin(self.config, request, REMOTE_AGENT_SCRIPT)

    # --- core execution -----------------------------------------------------
    def execute(self, request):
        """Run one fixed operation; always returns an OpResult.

        Refusals (not allowed, invalid arguments, base-SHA mismatch) happen
        before anything is sent and are audited as such.
        """
        if not isinstance(request, OpRequest):
            raise ValueError('request must be an OpRequest')
        if request.operation is Operation.CANCEL_CHECKS:
            # 検査停止は実行中 run_checks と同じロックで直列化すると、
            # 検査が終わるまで停止操作自体が送れない。ロックを迂回する。
            return self._execute_inner(request)
        with self._lock:
            return self._execute_inner(request)

    def _refuse(self, request, message, kind=ErrorKind.REFUSED):
        result = OpResult.refused(request.operation, message, kind)
        try:
            self.audit.refused(request, message, target=self.config.name)
        except Exception as e:  # 監査失敗で拒否結果自体を失わない
            result.data['audit_error'] = mask_secrets(str(e))[:500]
        return result

    def _check_key_files(self):
        # 鍵権限チェックの要否はパッケージ入口の _IS_WINDOWS で切り替える
        # （従来モジュール属性の差し替え互換を保つため実行時に読む）。
        from . import _IS_WINDOWS
        return _check_key_files_impl(self.config, _IS_WINDOWS)

    def _execute_inner(self, request):
        try:
            request.validate()
        except RemoteOpError as e:
            return self._refuse(request, str(e), e.kind)
        if not self.config.allowed:
            # 明示許可が無いターゲットには接続すらしない（初期値False）。
            return self._refuse(
                request, 'SSH target %r is not allowed. Allow it '
                'in the SSH section of /remote' % self.config.name)
        base_error = self._check_base_pin(request)
        if base_error:
            return self._refuse(request, base_error, ErrorKind.BASE_MISMATCH)
        key_error = self._check_key_files()
        if key_error:
            # 鍵・known_hosts の設定ミスは接続前に明示して拒否する。
            return self._refuse(request, key_error, ErrorKind.AUTH)
        is_cancel = request.operation is Operation.CANCEL_CHECKS
        if self._cancelled.is_set() and not is_cancel:
            # cancel_checks 自体はキャンセルフラグで止めない（停止操作）。
            self._cancelled.clear()
            result = OpResult(operation=request.operation,
                              status=OpStatus.CANCELLED,
                              error_kind=ErrorKind.CANCELLED,
                              error_message='Cancelled before start')
            try:
                self.audit.refused(request, 'cancelled before start',
                                   target=self.config.name)
            except Exception as e:
                result.data['audit_error'] = mask_secrets(str(e))[:500]
            return result
        resolution_error = self._check_host_resolution()
        if resolution_error:
            # 許可範囲外・解決結果の変化・解決失敗は接続前に拒否する。
            # cancel_checks も例外にしない（誤った相手へ接続しない）。
            message, kind = resolution_error
            return self._refuse(request, message, kind)
        try:
            self.audit.started(request, target=self.config.name)
        except Exception as e:
            # 監査の開始記録が書けない操作は実行しない（fail-closed）。
            # 記録なきリモート実行を残さないため、接続前に拒否する。
            result = OpResult.refused(
                request.operation,
                'Audit log write failed; operation not executed: %s' % e,
                ErrorKind.REFUSED)
            result.data['audit_error'] = mask_secrets(str(e))[:500]
            return result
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
        except Exception as e:
            # 想定外の transport 例外も素通しせず、明示種別の失敗にする。
            result = OpResult(
                operation=request.operation, status=OpStatus.FAILED,
                error_kind=ErrorKind.REMOTE_ERROR,
                error_message='Transport raised unexpected %s: %s'
                % (type(e).__name__, e))
            return self._finish(request, result, started)
        try:
            result = self._parse_outcome(request, outcome)
        except Exception as e:
            result = OpResult(
                operation=request.operation, status=OpStatus.FAILED,
                error_kind=ErrorKind.PROTOCOL,
                error_message='Could not parse agent response (%s: %s)'
                % (type(e).__name__, e))
        if self._cancelled.is_set() and not is_cancel:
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
        return _parse_outcome_impl(request, outcome)

    def _finish(self, request, result, started):
        if result.duration_ms is None:
            result.duration_ms = int((time.monotonic() - started) * 1000)
        if request.operation is Operation.REPO_STATE and result.succeeded \
                and result.target_sha:
            # 以後のcreate/applyはこのSHAに束縛される。
            self._base_sha = result.target_sha
        try:
            self.audit.finished(request, result, target=self.config.name)
        except Exception as e:
            # 終了記録の失敗で実施結果を失わない。data に明示して返す。
            if not isinstance(result.data, dict):
                result.data = {}
            result.data['audit_error'] = mask_secrets(str(e))[:500]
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

    def read_file_page(self, path, offset_bytes=0, limit_bytes=16384,
                       job_id=None):
        return self.execute(OpRequest(
            Operation.READ_FILE_PAGE, job_id=job_id,
            params={'path': path, 'offset_bytes': offset_bytes,
                    'limit_bytes': limit_bytes}))

    def search_text(self, terms, directory=None, max_hits=50, cursor=None,
                    job_id=None):
        params = {'terms': list(terms), 'max_hits': max_hits}
        if directory:
            params['directory'] = directory
        if cursor:
            params['cursor'] = cursor
        return self.execute(OpRequest(Operation.SEARCH_TEXT, job_id=job_id,
                                      params=params))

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

    def cleanup_expired_worktrees(self, job_id=None):
        # 明示的な固定操作。保持日数は設定（個別→全体→既定7日）で
        # 決まり、ここでは指定できない。job_idは現在ジョブとして
        # 除外したい場合だけ渡す。
        return self.execute(OpRequest(
            Operation.CLEANUP_EXPIRED_WORKTREES,
            job_id=validate_job_id(job_id) if job_id is not None else None))

    def cancel_checks(self, job_id):
        return self.execute(OpRequest(Operation.CANCEL_CHECKS,
                                      job_id=validate_job_id(job_id),
                                      base_sha=self._base_sha))
