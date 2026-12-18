"""固定操作の検査実行・差分収集・後片付け（対象PC側、R-02機能分割）。

worktree作成・ファイル適用は fixed_operations.FixedOperations が持ち、
ここは検査コマンドの実行と停止、差分収集、期限切れworktreeの
後片付けをmixinとして提供する。配布時は zipapp へ同梱する。
"""
import subprocess, threading, time
from pathlib import Path, PurePosixPath
try:
    from .agent_common import (  # noqa: F401
        MAX_DIFF_CHARS, MAX_LOG_BYTES, MAX_LOG_CHARS, OPERATIONS, OpError,
        SHELL_NAMES, _clean_env, _err, _ok, _sha256_bytes, is_secret_name)
    from . import process_tree as _ptree
except ImportError:
    from agent_common import (  # noqa: F401
        MAX_DIFF_CHARS, MAX_LOG_BYTES, MAX_LOG_CHARS, OPERATIONS, OpError,
        SHELL_NAMES, _clean_env, _err, _ok, _sha256_bytes, is_secret_name)
    import process_tree as _ptree


class FixedOperationsChecksMixin:
    """FixedOperationsへ組み込む検査・後片付け系メソッド群（状態は持たない）。"""

    # §4.5 検査実行・停止（設定内の固定argvプロファイルのみ、任意コマンド拒否）
    def run_checks(self, args, cancel_event=None):
        """設定内の固定argvプロファイルだけを実行する。コマンド指定は拒否。

        POSIXではプロセスグループで起動し、停止時はグループ全体へ
        SIGTERM→猶予→SIGKILL。出力は読み捨てつつ末尾だけ保持する。
        """
        if any(k in args for k in ('command', 'argv', 'cmd', 'shell')):
            raise OpError('rejected', 'arbitrary commands are not accepted; use a profile')
        worktree_id, root, name, _ = self._worktree(args)
        profile_name = str(args.get('profile') or args.get('test_profile') or '')
        profile = self.test_profiles.get(profile_name)
        if profile is None:  # 未定義は「合格」ではなく unavailable
            raise OpError('unavailable', 'unknown test profile: ' + profile_name)
        if isinstance(profile, list): profile = {'argv': profile}
        argv = profile.get('argv')
        if (not isinstance(argv, list) or not argv
                or not all(isinstance(a, str) and a for a in argv)):
            raise OpError('unavailable', 'test profile has no fixed argv: ' + profile_name)
        if Path(argv[0]).name.lower() in SHELL_NAMES:
            raise OpError('rejected', 'shell profiles are not permitted')
        timeout = max(1.0, min(float(profile.get('timeout_seconds')
                                     or self.operation_timeout),
                               self.operation_timeout, 3600.0))
        started = time.monotonic()
        try:
            # Windows は Job Object、POSIX はプロセスグループで起動し、
            # キャンセル/タイムアウトの両経路でツリーごと止める。
            proc, guard = _ptree.spawn_with_tree_guard(
                argv, {'cwd': str(root), 'env': _clean_env(), 'shell': False,
                       'stdout': subprocess.PIPE,
                       'stderr': subprocess.STDOUT, 'bufsize': 0})
        except OSError as exc:
            raise OpError('unavailable', 'cannot run profile: %s' % exc)
        except _ptree.JobObjectError as exc:
            raise OpError('unavailable', 'cannot run profile: %s' % exc)
        proc._agent_guard = guard
        sink = {'tail': bytearray(), 'total': 0}
        reader = threading.Thread(target=self._drain_output, args=(proc.stdout, sink),
                                  daemon=True)
        reader.start()
        with self._running_lock: self._running[worktree_id] = proc
        timed_out = cancelled = False
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True; self._stop_process(proc); break
                if time.monotonic() - started > timeout:
                    timed_out = True; self._stop_process(proc); break
                time.sleep(0.05)
            else:  # 本体終了後もグループに子が残っていれば片付ける
                if self._group_alive(proc): self._stop_process(proc)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._stop_process(proc, grace_seconds=0.5); proc.wait(timeout=10)
        finally:
            with self._running_lock: self._running.pop(worktree_id, None)
            reader.join(timeout=2)  # パイプを握る子がいても無限に待たない
            try:
                if proc.stdout is not None: proc.stdout.close()
            except Exception: pass
            guard.close()  # Job ハンドル後始末（残った孫も止まる）
        log = bytes(sink['tail']).decode('utf-8', errors='replace')
        data = {'worktree_id': worktree_id, 'workspace': name, 'profile': profile_name,
                'exit_code': proc.returncode, 'timed_out': timed_out,
                'duration_seconds': round(time.monotonic() - started, 3),
                'cancelled': cancelled, 'process_tree': guard.info(),
                'log_excerpt': log[-MAX_LOG_CHARS:],
                'log_truncated': sink['total'] > len(sink['tail'])
                or len(log) > MAX_LOG_CHARS}
        if cancelled:
            return _err('run_checks', 'cancelled', 'checks cancelled') | {'data': data}
        if timed_out:
            return _err('run_checks', 'timeout', 'checks timed out') | {'data': data}
        if proc.returncode != 0:
            return _err('run_checks', 'execution_failed', 'checks failed with exit code %s'
                        % proc.returncode) | {'data': data}
        return _ok('run_checks', data)

    @staticmethod
    def _drain_output(stream, sink):
        """出力を読み捨てつつ末尾 MAX_LOG_BYTES だけ保持する（上限付き）。"""
        if stream is None: return
        read = getattr(stream, 'read1', None) or stream.read
        try:
            while True:
                chunk = read(8192)
                if not chunk: break
                if isinstance(chunk, str): chunk = chunk.encode('utf-8', errors='replace')
                sink['total'] += len(chunk); sink['tail'].extend(chunk)
                overflow = len(sink['tail']) - MAX_LOG_BYTES
                if overflow > 0: del sink['tail'][:overflow]
        except (OSError, ValueError):
            pass

    @staticmethod
    def _group_alive(proc):
        guard = getattr(proc, '_agent_guard', None)
        return bool(guard and guard.tree_alive(proc))

    @classmethod
    def _stop_process(cls, proc, grace_seconds=3.0):
        """ツリー停止。Windows は Job Object、POSIX はグループ全体。

        Job Object が使えなかった場合は terminate_only へ倒れており、
        その旨は guard.warning（run_checks 結果の process_tree）に出る。
        """
        guard = getattr(proc, '_agent_guard', None)
        if guard is not None:
            guard.stop(proc, grace_seconds=grace_seconds)
            return
        try:
            proc.terminate(); proc.wait(timeout=max(0.5, grace_seconds))
        except Exception:
            try: proc.kill(); proc.wait(timeout=5)
            except Exception: pass

    def cancel_checks(self, args):
        worktree_id = str(args.get('worktree_id') or '')
        with self._running_lock: proc = self._running.get(worktree_id)
        if proc is None or proc.poll() is not None:
            return {'worktree_id': worktree_id, 'stopped': False, 'reason': 'not_running'}
        self._stop_process(proc)
        return {'worktree_id': worktree_id, 'stopped': True}

    # §4.6 差分回収・worktree削除・操作ディスパッチ（未知操作は拒否）
    def collect_diff(self, args):
        worktree_id, root, name, _ = self._worktree(args)
        changed, paths = [], []
        # -z 形式で解析する。非-z形式は日本語ファイル名を8進
        # エスケープして引用符で囲むため、パスが実ファイルと
        # 一致せず差分取得から漏れていた。
        for status, path, orig in self._porcelain_z(root)[:500]:
            if any(is_secret_name(p) for p in PurePosixPath(path).parts): continue
            entry = {'status': status, 'path': path}
            if orig:
                entry['orig_path'] = orig
            changed.append(entry); paths.append(path)
            # rename/copy は旧パスも pathspec に入れないと
            # 差分が新規追加としてしか出ない。
            if orig and not any(is_secret_name(p)
                                for p in PurePosixPath(orig).parts):
                paths.append(orig)
        diff = (self._git(root, 'diff', '--no-ext-diff', 'HEAD', '--', *paths, timeout=120)
                if paths else '')
        # 差分はoffsetで続きを取得できる。応答上限で末尾を失わない。
        offset = args.get('offset', 0)
        limit = args.get('limit', MAX_DIFF_CHARS)
        if type(offset) is not int or offset < 0:
            raise OpError('rejected', 'offset must be a non-negative int')
        if type(limit) is not int or not 1 <= limit <= MAX_DIFF_CHARS:
            raise OpError('rejected', 'limit must be an int in 1..%d'
                          % MAX_DIFF_CHARS)
        page = diff[offset:offset + limit]
        next_offset = offset + len(page)
        return {'worktree_id': worktree_id, 'workspace': name,
                'head': self._git(root, 'rev-parse', 'HEAD').strip(), 'changed': changed,
                'diff': page, 'diff_offset': offset,
                'diff_next_offset': (next_offset
                                     if next_offset < len(diff) else None),
                'diff_total_chars': len(diff),
                'diff_truncated': next_offset < len(diff),
                'diff_sha256': _sha256_bytes(diff.encode('utf-8'))}

    def cleanup_expired_worktrees(self, now=None, exclude_ids=()):
        """保持期限を過ぎたworktreeだけを自動削除する（既定7日）。

        対象は登録表に作成時刻（created_at）があり、期限を超過し、
        検査実行中でなく、変更が残っていないものだけ。削除は
        forceなしの git worktree remove で、dirty なら git が拒否
        して残る。作成時刻不明・配置先外・symlink・ワークスペース
        不明のものは触らない。結果は removed / skipped（理由付き）。
        """
        now = time.time() if now is None else now
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            raise OpError('rejected', 'now must be epoch seconds')
        with self._running_lock:
            running = {wid for wid, proc in self._running.items()
                       if proc.poll() is None}
        registry = self._load_registry()
        removed, skipped, changed = [], [], False
        for worktree_id in sorted(registry):
            entry = registry[worktree_id]
            created = entry.get('created_at')
            if isinstance(created, bool) \
                    or not isinstance(created, (int, float)):
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'created_at_unknown'})
                continue
            if now - created <= self.worktree_retention_days * 86400:
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'within_retention'})
                continue
            if worktree_id in running or worktree_id in set(exclude_ids):
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'active'})
                continue
            path = Path(entry['path'])
            ws_root = self.workspaces.get(entry.get('workspace'))
            if path.is_symlink() or not path.is_dir() \
                    or self.worktree_root.resolve() not in path.resolve().parents \
                    or ws_root is None or not ws_root.is_dir():
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'unavailable'})
                continue
            try:
                # forceなし: 変更が残っていれば git が拒否して残る。
                self._git(ws_root, 'worktree', 'remove', str(path),
                          timeout=300)
            except Exception as exc:
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'remove_failed',
                                'detail': str(exc)[-500:]})
                continue
            if path.exists():
                skipped.append({'worktree_id': worktree_id,
                                'reason': 'remove_failed',
                                'detail': 'still exists after remove'})
                continue
            removed.append(worktree_id)
            del registry[worktree_id]
            changed = True
        if changed:
            self._save_registry(registry)
        return {'removed': removed, 'skipped': skipped,
                'retention_days': self.worktree_retention_days}

    def remove_worktree(self, args):
        worktree_id, path, name, ws_root = self._worktree(args)
        if ws_root is None or not ws_root.is_dir():
            raise OpError('unavailable', 'workspace root missing for worktree')
        git_args = ['worktree', 'remove'] + (['--force'] if args.get('force') else [])
        self._git(ws_root, *(git_args + [str(path)]), timeout=300)
        registry = self._load_registry(); registry.pop(worktree_id, None)
        self._save_registry(registry)
        return {'worktree_id': worktree_id, 'workspace': name, 'removed': True}
