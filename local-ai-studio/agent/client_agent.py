#!/usr/bin/env python3
"""C方式クライアントエージェント（対象PC側、標準ライブラリのみ）。

配布は zipapp（client_agent.pyz 1ファイル）で、本体 client_agent.py と
機能分割した process_tree.py（プロセスツリー停止）/ resident.py
（常駐登録・ログ・二重起動防止）を同梱する。配置バンドル生成は
サーバー側 studio/agent_bundle.py が行う。

設計書 docs/設計/確定設計/外部プロジェクト開発方式.md §5 に対応。専用フォルダへ配置し、
OS環境・PATH・システムPythonは変更しない。対象PCから外向きHTTPS polling
のみで受信ポートは開けない。実行は固定操作 OPERATIONS のみ（任意シェル不可、
run_checks は設定内の固定argvプロファイルのみ）。許可ルート外・秘密ファイル・
シンボリックリンク脱出は拒否し、変更は独立git worktree内のみ。実行済み操作ID
と結果を state/ に記録して再実行を防ぎ、実行中落下は unknown として報告する。
状態/登録表が破損したら退避して明示エラーで止める。認証失敗（403）では
pollingを止め、通信断は指数バックオフする。更新は確認のみ（自動更新しない）。

設定（JSON）: server_url（https必須、httpはloopbackのみ）、agent_id、token、
workspaces {名前: 絶対パス} / allowed_roots [絶対パス]（許可リスト）、
worktree_root・state_dir（既定は設定ファイル隣の worktrees/・state/）、
test_profiles {名前: {"argv": [...], "timeout_seconds": 秒}}、
allowed_extensions、instruction_files、poll_interval_seconds、
heartbeat_interval_seconds、operation_timeout_seconds、update_check_url、
worktree_retention_days（既定7。期限切れで変更の残っていないworktreeだけを
起動時と作成時に自動削除する。実行中・dirty・作成時刻不明は残す）。
結果dictはサーバー側と共通: {"operation","ok","data","error":{"kind","message"}|None}
常駐化は install/uninstall/start/stop/status/run サブコマンド
（Windows タスクスケジューラ / Linux systemd user、管理者権限不要）。
"""
import argparse, hashlib, json, os, platform, re, shutil, signal, subprocess
import sys, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path, PurePosixPath
try:
    # パッケージとして読まれる場合（テスト・サーバー側）。
    from . import process_tree as _ptree
    from . import resident as _resident
    from .agent_common import *  # noqa: F401,F403  既存import互換の再輸出
    from .agent_common import (  # noqa: F401
        _atomic_write, _check_corrupt_marker, _clean_env, _corrupt_message,
        _err, _is_auth_error, _log_auth_stop, _ok, _quarantine_corrupt,
        _sha256_bytes)
    from .fixed_operations import FixedOperations  # noqa: F401
except ImportError:
    # zipapp（.pyz）内や agent/ 直下からスクリプト実行される場合。
    import process_tree as _ptree
    import resident as _resident
    from agent_common import *  # noqa: F401,F403
    from agent_common import (  # noqa: F401
        _atomic_write, _check_corrupt_marker, _clean_env, _corrupt_message,
        _err, _is_auth_error, _log_auth_stop, _ok, _quarantine_corrupt,
        _sha256_bytes)
    from fixed_operations import FixedOperations  # noqa: F401
# ソースを読むだけの操作。受け取られたら、記録を残さない。
READ_OPERATIONS = ('read_instructions', 'list_files', 'read_files',
                   'read_file_page', 'search_text')
# §5 操作記録（冪等性・再起動復旧。実行済み/不明な操作は再実行しない）
class AgentState:
    """操作IDごとの実行記録。冪等性と再起動復旧の要。

    started のまま残った操作は完了不明なので再実行せず unknown と報告する。
    ファイル破損時は空として読まず、退避＋明示エラーで起動を止める。
    """
    def __init__(self, state_dir):
        self.dir = Path(state_dir).expanduser()
        self.path, self._lock = self.dir / 'agent_state.json', threading.Lock()
        self._data = {'operations': {}}
        _check_corrupt_marker(self.path, 'エージェント状態ファイル')
        if not self.path.exists(): return
        try:
            loaded = json.loads(self.path.read_text(encoding='utf-8'))
        except ValueError:
            _quarantine_corrupt(self.path, 'エージェント状態ファイル')
        except OSError as exc:
            raise StateCorruptError(_corrupt_message(
                'エージェント状態ファイル', '読めません (%s): %s' % (self.path, exc))) from exc
        operations = loaded.get('operations') if isinstance(loaded, dict) else None
        valid = isinstance(operations, dict) and all(
            isinstance(e, dict) and e.get('status') in ('started', 'completed', 'unknown')
            and (e.get('result') is None or isinstance(e.get('result'), dict))
            for e in operations.values())
        if not valid: _quarantine_corrupt(self.path, 'エージェント状態ファイル')
        self._data = loaded

    def _save_locked(self):
        _atomic_write(self.path, json.dumps(self._data, ensure_ascii=False).encode('utf-8'))

    def get(self, operation_id):
        with self._lock:
            entry = self._data['operations'].get(str(operation_id))
            return dict(entry) if entry else None

    def record_started(self, operation_id, job_id, operation):
        with self._lock:
            self._data['operations'][str(operation_id)] = {
                'status': 'started', 'job_id': job_id, 'operation': operation,
                'started_at': time.time(), 'result': None, 'acked': False}
            self._save_locked()

    def record_result(self, operation_id, result, status='completed'):
        with self._lock:
            entry = self._data['operations'].setdefault(
                str(operation_id), {'job_id': None, 'operation': None})
            entry.update({'status': status, 'result': result,
                          'finished_at': time.time(), 'acked': False})
            self._save_locked()

    def mark_acked(self, operation_id):
        with self._lock:
            entry = self._data['operations'].get(str(operation_id))
            if not entry: return
            if entry.get('operation') in READ_OPERATIONS:
                # Studio が受け取った読取は、やり直しても害が無い。読んだ
                # ソースの写しを、ここに溜めない（実行能力設計 §131）。
                del self._data['operations'][str(operation_id)]
            else:
                entry['acked'] = True
            self._save_locked()

    def unacked_results(self):
        """結果送信が確認できていない操作（再送用。再実行はしない）。"""
        with self._lock:
            return [(op_id, dict(e)) for op_id, e in self._data['operations'].items()
                    if e.get('result') is not None and not e.get('acked')]

    def reconcile(self):
        """起動時照合: started のままの操作を unknown に確定する。"""
        unknown = []
        with self._lock:
            for op_id, entry in self._data['operations'].items():
                if entry.get('status') == 'started':
                    entry.update({'status': 'unknown', 'finished_at': time.time(),
                                  'result': _err(entry.get('operation') or 'unknown',
                                                 'unknown', 'agent restarted during '
                                                 'execution; not re-executed')})
                    unknown.append(op_id)
            if unknown: self._save_locked()
        return unknown
# §6 pollingクライアント（外向きHTTPS・heartbeat・結果再送・更新確認のみ）
class ClientAgent:
    """pollingループ。transport差し替えでテスト可能にしてある。

    transport(method, path, payload) -> dict が既定のHTTPS送信の代わり。
    認証失敗（401/403）では明示ログを出して停止し、通信断は指数バックオフする。
    """
    def __init__(self, config, transport=None, operations=None):
        self.config = config
        self.server_url = validate_server_url(config.get('server_url'))
        self.agent_id, self.token = config.get('agent_id'), config.get('token')
        if not self.agent_id or not self.token:
            raise ValueError('agent_id and token are required')
        self.operations = operations or FixedOperations(config)
        self.state = AgentState(config['state_dir'])
        self.transport = transport or self._https_transport
        self.poll_interval = float(config.get('poll_interval_seconds') or 5)
        self.heartbeat_interval = float(config.get('heartbeat_interval_seconds') or 30)
        self._stop = threading.Event()
        self.auth_failed = False  # 常駐 run の終了コード判定用

    def _https_transport(self, method, path, payload):
        """外向きHTTPSのみ。証明書検証は無効化しない（urllib既定）。"""
        request = urllib.request.Request(
            self.server_url + path, data=json.dumps(payload or {}).encode('utf-8'),
            method=method, headers={'Content-Type': 'application/json',
                                    'Authorization': 'Bearer ' + str(self.token),
                                    'X-Agent-Id': str(self.agent_id),
                                    'X-Agent-Version': AGENT_VERSION,
                                    'X-Protocol-Version': str(PROTOCOL_VERSION)})
        try:
            timeout = float(self.config.get('http_timeout_seconds') or 35)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):  # トークン失効はリトライで直らない
                raise AuthError('HTTP %s: agent authentication failed' % exc.code) from exc
            raise

    def _send_result(self, job, result):
        response = self.transport('POST', '/api/v1/agent/jobs/%s/result' % job['job_id'],
                                  {'lease_id': job.get('lease_id'), 'result': result})
        self.state.mark_acked(job['operation_id'])
        return response

    def flush_unacked(self):
        """未確認の結果を再送する。操作の再実行は決してしない。"""
        sent = 0
        for operation_id, entry in self.state.unacked_results():
            if not entry.get('job_id'): continue
            try:
                self.transport('POST', '/api/v1/agent/jobs/%s/result' % entry['job_id'],
                               {'lease_id': None, 'result': entry['result']})
                self.state.mark_acked(operation_id); sent += 1
            except Exception as exc:
                if _is_auth_error(exc): raise AuthError(str(exc)) from exc
                break  # 通信できない間は次のpoll周期に回す
        return sent

    def handle_job(self, job):
        """1ジョブを処理する。実行済み・不明な操作は再実行しない。"""
        operation_id, operation = str(job['operation_id']), job['operation']
        entry = self.state.get(operation_id)
        if entry is not None and entry.get('result') is not None:
            self._send_result(job, entry['result'])  # 記録済み結果を返すだけ
            return entry['result']
        if entry is not None and entry.get('status') == 'started':
            result = _err(operation, 'unknown',
                          'previous execution state unknown; not re-executed')
            self.state.record_result(operation_id, result, status='unknown')
            self._send_result(job, result)
            return result
        # 実行前に started を記録する。これが再起動時の二重実行防止になる。
        self.state.record_started(operation_id, job['job_id'], operation)
        cancel_event = threading.Event()
        heartbeat = threading.Thread(target=self._heartbeat_loop,
                                     args=(job, cancel_event), daemon=True)
        try:
            self.transport('POST', '/api/v1/agent/jobs/%s/running' % job['job_id'],
                           {'lease_id': job.get('lease_id')})
        except Exception as exc:
            if _is_auth_error(exc):  # 失効していたら実行を始めない
                cancel_event.set(); raise AuthError(str(exc)) from exc
            pass  # running報告失敗で操作は止めない（lease延長はheartbeatで）
        heartbeat.start()
        try:
            result = self.operations.execute(operation, job.get('args') or {},
                                             cancel_event=cancel_event)
        finally:
            cancel_event.set()  # heartbeat停止の合図を兼ねる
            heartbeat.join(timeout=2)
        self.state.record_result(operation_id, result)
        try:
            self._send_result(job, result)
        except Exception as exc:
            if _is_auth_error(exc): raise AuthError(str(exc)) from exc
            pass  # 未確認として残り、flush_unacked / 再配送で再送される
        return result

    def _heartbeat_loop(self, job, cancel_event):
        """実行中のheartbeat。キャンセル要求を受けたら実行側へ伝える。

        cancel_event は「キャンセル要求」と「heartbeat停止」の両方に使うため、
        実行側が見るのは run_checks のみ（他操作は短時間で終わる前提）。
        認証失敗時は明示ログを出し、pollingと実行中checksを止める。
        """
        while not cancel_event.wait(self.heartbeat_interval):
            try:
                response = self.transport(
                    'POST', '/api/v1/agent/heartbeat',
                    {'job_id': job['job_id'], 'lease_id': job.get('lease_id'),
                     'agent_version': AGENT_VERSION})
            except Exception as exc:
                if _is_auth_error(exc):
                    _log_auth_stop(exc); self.auth_failed = True
                    self._stop.set(); cancel_event.set(); return
                continue
            if response.get('cancel_requested'):
                cancel_event.set(); return

    def run_once(self, wait_seconds=0):
        """1回pollして、ジョブがあれば処理する。処理したら True。"""
        response = self.transport('POST', '/api/v1/agent/poll',
                                  {'wait_seconds': wait_seconds,
                                   'agent_version': AGENT_VERSION})
        if not response.get('job'): return False
        self.handle_job(response['job'])
        return True

    def run_forever(self):
        """常駐ループ。再起動照合→未確認結果の再送→pollを繰り返す。

        認証失敗は明示ログを出して停止し、通信断は指数バックオフで再試行する。
        """
        self.state.reconcile()
        backoff = self.poll_interval
        while not self._stop.is_set():
            try:
                self.flush_unacked()
                handled = self.run_once(wait_seconds=25)
                backoff = self.poll_interval
                if not handled: self._stop.wait(self.poll_interval)
            except Exception as exc:
                if _is_auth_error(exc):
                    _log_auth_stop(exc); self.auth_failed = True
                    self._stop.set(); break
                self._stop.wait(backoff)  # 通信断では指数的に待つ
                backoff = min(backoff * 2, 300)

    def stop(self): self._stop.set()

    def check_update(self, fetcher=None):
        """最新バージョンを確認するだけ。署名なし自動更新はしない。"""
        url = self.config.get('update_check_url')
        result = {'current_version': AGENT_VERSION, 'latest_version': None,
                  'update_available': False, 'auto_update': False,
                  'note': '署名なし自動更新はしない。更新は手動/明示承認のみ。'}
        if not url and fetcher is None:
            result['note'] += ' update_check_url 未設定のため確認不可。'
            return result
        if fetcher is not None:
            payload = fetcher(url)
        else:
            validate_server_url(url.rsplit('/', 1)[0] if '/' in url[8:] else url)
            with urllib.request.urlopen(url, timeout=15) as response:
                payload = json.loads(response.read().decode('utf-8'))
        latest = str(payload.get('latest_version') or '')
        result['latest_version'] = latest or None
        result['update_available'] = (bool(latest)
                                      and _version_tuple(latest) > _version_tuple(AGENT_VERSION))
        return result
# §7 CLI・自己診断（_version_tuple は §6 の更新確認の補助）
def _version_tuple(version):
    return tuple(int(p) if p.isdigit() else 0 for p in re.split(r'[.\-+]', str(version)))

def self_test(config=None):
    """実サーバー不要の自己診断。固定操作を1件ローカル実行して結果を返す。"""
    if config and (config.get('workspaces') or config.get('allowed_roots')):
        return FixedOperations(config).execute('probe', {})
    with tempfile.TemporaryDirectory(prefix='agent-self-test-') as tmp:
        root = Path(tmp) / 'workspace'; root.mkdir()
        (root / 'hello.txt').write_text('hello from self-test\n', encoding='utf-8')
        config = {'workspaces': {'selftest': str(root)},
                  'worktree_root': str(Path(tmp) / 'worktrees'),
                  'state_dir': str(Path(tmp) / 'state')}
        return FixedOperations(config).execute(
            'read_files', {'workspace': 'selftest', 'files': ['hello.txt']})

# §7.1 常駐入口（install/uninstall/start/stop/status/run。固定操作のみ）
RESIDENT_COMMANDS = ('install', 'uninstall', 'start', 'stop', 'status', 'run')


def _entry_path():
    """常駐登録に使う自分の入口（.py / .pyz）の絶対パス。"""
    candidate = Path(sys.argv[0]).expanduser()
    if candidate.suffix.lower() not in ('.py', '.pyz') \
            or not candidate.is_file():
        raise _resident.ResidentError(
            'cannot determine agent entry path from %r; run via '
            'client_agent.pyz or client_agent.py' % (sys.argv[0],))
    return str(candidate.resolve())


def _load_config_or_error(path):
    """設定不在・不正を明示エラーにする（トークン値は出さない）。"""
    if not path:
        raise ValueError('--config is required')
    config_path = Path(path).expanduser()
    if not config_path.is_file():
        raise ValueError('config file not found: %s' % config_path)
    try:
        config = load_config(config_path)
    except (OSError, ValueError) as exc:
        raise ValueError('config file is invalid (%s): %s'
                         % (config_path, exc))
    return validate_agent_config(config), config_path.resolve()


def _resident_manager(config, config_path):
    return _resident.ResidentManager(
        python_exe=_resident.choose_python_exe(),
        entry_path=_entry_path(), config_path=str(config_path),
        state_dir=config['state_dir'])


def _run_resident(config, config_path):
    """常駐実行: 二重起動防止・日時付きログ・PID・シグナル後始末。"""
    config_dir = Path(config['_config_dir'])
    log_dir = Path(config.get('log_dir') or (config_dir / 'logs')).expanduser()
    if not log_dir.is_absolute():
        log_dir = config_dir / log_dir
    retention = config.get('log_retention_days',
                           _resident.DEFAULT_LOG_RETENTION_DAYS)
    log = _resident.AgentLog(log_dir, retention_days=retention)
    lock = _resident.SingleInstanceLock(config_path, config['state_dir'])
    lock.acquire()  # 二重起動は AlreadyRunningError で明示的に止める
    agent = None
    old_stdout, old_stderr = sys.stdout, sys.stderr
    try:
        _resident.write_pid_file(config['state_dir'], config_path)
        sys.stdout = sys.stderr = log.writer()
        log.write_line('client agent starting (version %s, agent_id %s, '
                       'config %s)' % (AGENT_VERSION, config['agent_id'],
                                       config_path))
        agent = ClientAgent(config)
        # 停止シグナルで polling を止めて後始末へ進む。
        def _handle_signal(signum, _frame):
            log.write_line('signal %s received; stopping' % signum)
            agent.stop()
        for name in ('SIGTERM', 'SIGINT'):
            sig = getattr(signal, name, None)
            if sig is not None:
                try:
                    signal.signal(sig, _handle_signal)
                except (ValueError, OSError):
                    pass  # メインスレッド以外では設定できない
        agent.run_forever()
        if agent.auth_failed:
            log.write_line('client agent stopped: authentication failed')
            return 1  # 失敗時再起動の対象として非ゼロで終わる
        log.write_line('client agent stopped')
        return 0
    except BaseException as exc:
        log.write_line('client agent failed: %s: %s'
                       % (type(exc).__name__, exc))
        raise
    finally:
        sys.stdout, sys.stderr = old_stdout, old_stderr
        _resident.remove_pid_file(config['state_dir'])
        lock.release()


def _resident_main(command, argv):
    parser = argparse.ArgumentParser(
        description='Local AI Studio client agent resident command')
    parser.add_argument('command', choices=RESIDENT_COMMANDS)
    parser.add_argument('--config', required=True,
                        help='設定ファイル（JSON）のパス')
    parser.add_argument('--force', action='store_true',
                        help='既存の常駐登録が別内容でも置換する（install）')
    args = parser.parse_args([command] + list(argv))
    try:
        config, config_path = _load_config_or_error(args.config)
        if command == 'run':
            return _run_resident(config, config_path)
        manager = _resident_manager(config, config_path)
        if command == 'install':
            result = manager.install(force=args.force)
        elif command == 'uninstall':
            result = manager.uninstall()
        elif command == 'start':
            result = manager.start()
        elif command == 'stop':
            result = manager.stop()
        else:
            result = manager.status()
            log_dir = Path(config.get('log_dir')
                           or (Path(config['_config_dir']) / 'logs'))
            result['log_dir'] = str(log_dir)
    except (ValueError, OSError, _resident.ResidentError) as exc:
        print('エラー: %s' % exc, file=sys.stderr)
        return 1
    # コンソール符号化（Windows cp932等）で落ちないようASCIIで出す。
    # query_detail等に復号不能な文字が混ざってもJSONとして読める。
    print(json.dumps(result, ensure_ascii=True, indent=1))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in RESIDENT_COMMANDS:
        return _resident_main(argv[0], argv[1:])
    parser = argparse.ArgumentParser(description='Local AI Studio client agent (C方式)')
    parser.add_argument('--config', help='設定ファイル（JSON）のパス')
    parser.add_argument('--self-test', action='store_true',
                        help='固定操作を1件ローカル実行して結果を表示する')
    parser.add_argument('--check-update', action='store_true',
                        help='バージョン確認のみ（自動更新はしない）')
    parser.add_argument('--once', action='store_true', help='1回だけpollして終了する')
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config) if args.config else None
    except (OSError, ValueError) as exc:
        print('エラー: 設定ファイルを読めません (%s): %s' % (args.config, exc),
              file=sys.stderr)
        return 1
    if args.self_test:
        result = self_test(config)
        print(json.dumps(result, ensure_ascii=True, indent=1))
        return 0 if result['ok'] else 1
    if config is None: parser.error('--config is required')
    try:
        validate_agent_config(config)
    except ValueError as exc:
        print('エラー: 設定が不正です: %s' % exc, file=sys.stderr)
        return 1
    agent = ClientAgent(config)
    if args.check_update:
        print(json.dumps(agent.check_update(), ensure_ascii=True, indent=1)); return 0
    if args.once:
        agent.state.reconcile(); agent.flush_unacked(); agent.run_once(wait_seconds=0)
        return 0
    # 前面実行も常駐と同じ二重起動防止を通す（常駐と競合させない）。
    config_path = Path(args.config).expanduser().resolve()
    lock = _resident.SingleInstanceLock(config_path, config['state_dir'])
    try:
        lock.acquire()
    except _resident.ResidentError as exc:
        print('エラー: %s' % exc, file=sys.stderr)
        return 1
    try:
        agent.run_forever()
    finally:
        lock.release()
    return 1 if agent.auth_failed else 0

if __name__ == '__main__':
    sys.exit(main())
