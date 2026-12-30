# -*- coding: utf-8 -*-
"""使用状況確認と再起動（MCP studio_status / studio_restart）。

前提:
- 再起動対象は scope で選ぶ。app（既定）= 本体（uvicorn）のみで
  ゲートウェイとOllamaは維持。gateway = MCPゲートウェイのみで
  本体は維持（実行中ジョブは止まらないが、MCP接続自体が切れる）。
  all = 本体とゲートウェイの両方。Ollamaはどの scope でも触らない。
- 再起動は固定操作のみ。任意コマンド・任意引数は受け付けない。
  応答を返してから、切り離したヘルパー（tools/restart_studio.py）が
  ポート解放を待って start-studio / start-mcp-gateway 相当を起動し、
  疎通確認まで行う。gateway を含む場合は応答がクライアントへ
  届く前に接続が切れないよう、ヘルパー側でも猶予を置く。
- ローカル設定 development.allow_mcp_restart が有効な場合のみ許可する。
  配布configの既定は false で、実機固有の有効化は config.local.json 側。
"""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .permission_status import effective_permission
from .remote_ops.masking import mask_secrets
from .tool_lanes import spawn
from .version import APP_VERSION

# 再起動監査ログ (mcp-restart.log) のサイズ上限。超えたら .1 へ退避し
# 1世代だけ残す。追記のみで無限に育たないようにするため。
AUDIT_MAX_BYTES = 1024 * 1024


def _iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


class StudioControl:
    """本体の使用状況と再起動可否・実行を担う。

    spawn/exit はテストで差し替え可能にし、実プロセスを落とさずに
    検証できるようにする。本番では切り離しプロセス起動と os._exit。
    """

    def __init__(self, base, config, jobs, workflows, gpu_lock=None,
                 spawn=None, exit_process=None, delay_seconds=1.0):
        self.base = Path(base)
        self.config = config
        self.jobs = jobs
        self.workflows = workflows
        self.gpu_lock = gpu_lock
        self.started_at = time.time()
        self._spawn = spawn or self._spawn_helper
        self._exit = exit_process or os._exit
        self._delay = delay_seconds
        self._restart_scheduled = False
        self._restart_lock = threading.Lock()

    # --- 設定・状態 ---
    def restart_enabled(self):
        return effective_permission(
            self.config.get('development') or {}, 'allow_mcp_restart')

    def _active(self):
        job_ids = sorted(getattr(self.jobs, 'active', {}) or {})
        workflow_ids = sorted(getattr(self.workflows, 'active', {}) or {})
        return job_ids, workflow_ids

    def _active_commands(self):
        runs = getattr(self.jobs, 'isolated_runs', None)
        return runs.running() if runs is not None else 0

    def _recent_errors(self, limit=5):
        # 直近の失敗・中断ジョブだけを要約する。本文やパッチは含めない。
        # エラー文は秘密を伏せてから出す。取得自体に失敗した場合は
        # 「エラーなし」と区別できるよう理由を添えて返す。
        errors = []
        try:
            rows = self.jobs.list(limit=30)
        except Exception as exc:
            return errors, mask_secrets(f'{type(exc).__name__}: {exc}')[:300]
        for row in rows:
            if row.get('status') in ('failed', 'interrupted'):
                errors.append({
                    'id': row.get('id'),
                    'status': row.get('status'),
                    'stage': row.get('stage'),
                    'error': mask_secrets(row.get('error') or '')[:300],
                    'updated': _iso(row['updated']) if row.get('updated') else None,
                })
            if len(errors) >= limit:
                break
        return errors, None

    def _log_files(self, limit=10):
        # ログの所在と肥大をstatusで追えるよう、名前・サイズ・更新時刻
        # だけを出す。本文と絶対パスは含めない。読めない場合は理由を出す。
        log_dir = self.base.parent / 'runtime' / 'logs'
        info = {'dir': 'runtime/logs', 'files': []}
        try:
            entries = []
            for path in log_dir.glob('*.log*'):
                if not path.is_file():
                    continue
                stat = path.stat()
                entries.append({'name': path.name,
                                'size_bytes': stat.st_size,
                                'modified': _iso(stat.st_mtime)})
        except OSError as exc:
            info['error'] = mask_secrets(f'{type(exc).__name__}: {exc}')[:300]
            return info
        entries.sort(key=lambda e: e['modified'], reverse=True)
        info['files'] = entries[:limit]
        return info

    def status(self):
        job_ids, workflow_ids = self._active()
        reasons = []
        if not self.restart_enabled():
            reasons.append('development.allow_mcp_restart が無効'
                           '（config.local.json で有効化が必要）')
        if job_ids:
            reasons.append(f'実行中ジョブが{len(job_ids)}件ある')
        if workflow_ids:
            reasons.append(f'実行中の開発計画が{len(workflow_ids)}件ある')
        commands = self._active_commands()
        if commands:
            reasons.append(f'裏で動く調査コマンドが{commands}件ある')
        if self._restart_scheduled:
            reasons.append('再起動が既に予約されている')
        recent_errors, recent_errors_unavailable = self._recent_errors()
        return {
            'running': True,
            'version': APP_VERSION,
            'pid': os.getpid(),
            'started_at': _iso(self.started_at),
            'uptime_seconds': round(time.time() - self.started_at, 1),
            'active_jobs': len(job_ids),
            'active_job_ids': job_ids,
            'active_workflows': len(workflow_ids),
            'active_workflow_ids': workflow_ids,
            'active_isolated_commands': commands,
            'gpu_locked': (self.gpu_lock.locked()
                           if self.gpu_lock is not None else None),
            'recent_errors': recent_errors,
            # None以外なら recent_errors は「取得失敗」であって
            # 「直近エラーなし」ではない。
            'recent_errors_unavailable': recent_errors_unavailable,
            'logs': self._log_files(),
            'mcp_restart_enabled': self.restart_enabled(),
            'restart_allowed': not reasons,
            'restart_blocked_reasons': reasons,
            'restart_scope': 'scope で選択（既定 app）: app=本体のみ、'
                             'gateway=MCPゲートウェイのみ、all=両方。'
                             'Ollamaはどの scope でも維持',
            'restart_scopes': ['app', 'gateway', 'all'],
        }

    # --- 再起動 ---
    def _audit(self, record):
        # 再起動の記録は必須。記録できない場合は再起動しない（安全側）。
        log_dir = self.base.parent / 'runtime' / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        # reason等の自由文に秘密が混ざっても平文で残さない。
        masked = {key: (mask_secrets(value) if isinstance(value, str)
                        else value)
                  for key, value in record.items()}
        line = json.dumps({'ts': _iso(time.time()), **masked},
                          ensure_ascii=False)
        path = log_dir / 'mcp-restart.log'
        try:
            if path.is_file() and path.stat().st_size > AUDIT_MAX_BYTES:
                # 1世代だけ残して退避する。退避失敗で監査自体は止めない。
                os.replace(path, log_dir / 'mcp-restart.log.1')
        except OSError:
            pass
        with path.open('a', encoding='utf-8') as f:
            f.write(line + '\n')

    def gateway_port(self):
        port = (self.config.get('remote') or {}).get('gateway_port', 18766)
        return port if isinstance(port, int) and 1 <= port <= 65535 else 18766

    def _spawn_helper(self, scope='app'):
        helper = self.base / 'tools' / 'restart_studio.py'
        command = [sys.executable, '-B', str(helper),
                   '--studio', str(self.base),
                   '--old-pid', str(os.getpid()),
                   '--scope', scope,
                   '--gateway-port', str(self.gateway_port())]
        kwargs = {'cwd': str(self.base), 'stdin': subprocess.DEVNULL,
                  'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL,
                  'close_fds': True}
        if os.name == 'nt':
            # 親（本体）が終了してもヘルパーが残るよう切り離す。
            kwargs['creationflags'] = (subprocess.DETACHED_PROCESS
                                       | subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            kwargs['start_new_session'] = True
        return subprocess.Popen(command, **kwargs).pid

    async def _restart_after_response(self, scope='app'):
        # 応答がゲートウェイへ届く時間を確保してから終了する。
        await asyncio.sleep(self._delay)
        try:
            self._spawn(scope)
        except Exception:
            # ヘルパーを起動できない場合は何も落とさない。
            # 落としたまま復帰できない状態を避けるため。
            self._restart_scheduled = False
            try:
                self._audit({'event': 'restart_helper_spawn_failed',
                             'scope': scope})
            except Exception:
                pass
            return
        if scope == 'gateway':
            # 本体は維持する。予約フラグを戻して次回も受け付ける。
            self._restart_scheduled = False
            return
        self._exit(0)

    SCOPES = ('app', 'gateway', 'all')

    def request_restart(self, force=False, reason=None, scope='app'):
        if scope not in self.SCOPES:
            raise ValueError("scope must be one of 'app', 'gateway', 'all'")
        if not isinstance(force, bool):
            raise ValueError('force must be a boolean')
        if reason is not None and (not isinstance(reason, str)
                                   or len(reason) > 500):
            raise ValueError('reason must be a string of at most 500 characters')
        if not self.restart_enabled():
            raise ValueError('MCP restart disabled locally; enable '
                             'development.allow_mcp_restart in local config')
        if self._restart_scheduled:
            raise ValueError('Restart already scheduled')
        job_ids, workflow_ids = self._active()
        commands = self._active_commands()
        active = len(job_ids) + len(workflow_ids) + commands
        # gateway のみなら本体は維持され実行中ジョブは止まらない。
        # 中断ガードは本体を含む scope の場合だけ効かせる。
        interrupts = scope in ('app', 'all')
        if interrupts and active and not force:
            raise ValueError(
                f'実行中のジョブ/開発計画/調査コマンドが{active}件あるため再起動を拒否した。'
                '完了を待つか、force=true と reason を指定すること')
        if interrupts and active and force and not (reason or '').strip():
            raise ValueError('force=true で実行中ジョブを中断する場合は '
                             'reason が必須')
        self._audit({'event': 'restart_requested', 'scope': scope,
                     'force': force,
                     'reason': reason, 'active_jobs': job_ids,
                     'active_workflows': workflow_ids,
                     'active_isolated_commands': commands,
                     'version': APP_VERSION})
        # 確認と予約の間に別の要求が入らないようにする（§73で要求は並行する）。
        with self._restart_lock:
            if self._restart_scheduled:
                raise ValueError('Restart already scheduled')
            self._restart_scheduled = True
        try:
            spawn(lambda: self._restart_after_response(scope))
        except RuntimeError:
            self._restart_scheduled = False
            raise ValueError('Restart requires a running event loop')
        scope_text = {
            'app': '本体（uvicorn）のみ再起動。MCPゲートウェイとOllamaは維持',
            'gateway': 'MCPゲートウェイのみ再起動。本体とOllamaは維持'
                       '（実行中ジョブは止まらないがMCP接続は切れる）',
            'all': '本体とMCPゲートウェイを再起動。Ollamaは維持'
                   '（MCP接続は切れる）',
        }[scope]
        if scope == 'app':
            verify = ('数秒〜1分後に studio_status または '
                      'get_development_health を呼び、started_at が更新され '
                      'version が返ることを確認する。応答しない場合は '
                      'runtime/logs/studio-YYYY-MM-DD.log と '
                      'runtime/logs/mcp-restart.log を確認する')
        else:
            # ゲートウェイが落ちるとこの応答以降の接続は切れる。
            # 復帰確認は再接続してから行う必要がある。
            verify = ('この応答の後、MCP接続は切断される。数十秒待って'
                      '再接続し、studio_status または '
                      'get_development_health が返ることを確認する'
                      + ('（started_at が更新されていること）'
                         if scope == 'all' else
                         '（本体の started_at は変わらない）')
                      + '。応答しない場合は runtime/logs/mcp-restart.log と '
                        'runtime/mcp-gateway/logs/gateway-YYYY-MM-DD.log '
                        'を確認する')
        return {
            'restart_scheduled': True,
            'scope': scope,
            'scope_description': scope_text,
            'force': force,
            'interrupted_jobs': job_ids if (force and interrupts) else [],
            'interrupted_workflows': (workflow_ids
                                      if (force and interrupts) else []),
            'connection_will_drop': scope in ('gateway', 'all'),
            'verify': verify,
        }
