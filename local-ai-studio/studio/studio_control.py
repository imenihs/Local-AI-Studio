# -*- coding: utf-8 -*-
"""使用状況確認と本体再起動（MCP studio_status / studio_restart）。

前提:
- MCPはゲートウェイ経由で呼ばれるため、再起動対象は本体（uvicorn）
  のみで、ゲートウェイ自体は維持する。ゲートウェイの再起動は対象外。
- 再起動は固定操作のみ。任意コマンド・任意引数は受け付けない。
  応答を返してから、切り離したヘルパー（tools/restart_studio.py）が
  ポート解放を待って start-studio 相当を起動し、疎通確認まで行う。
- ローカル設定 development.allow_mcp_restart が有効な場合のみ許可する。
  配布configの既定は false で、実機固有の有効化は config.local.json 側。
"""
import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from .version import APP_VERSION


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

    # --- 設定・状態 ---
    def restart_enabled(self):
        return bool((self.config.get('development') or {})
                    .get('allow_mcp_restart', False))

    def _active(self):
        job_ids = sorted(getattr(self.jobs, 'active', {}) or {})
        workflow_ids = sorted(getattr(self.workflows, 'active', {}) or {})
        return job_ids, workflow_ids

    def _recent_errors(self, limit=5):
        # 直近の失敗・中断ジョブだけを要約する。本文やパッチは含めない。
        errors = []
        try:
            rows = self.jobs.list(limit=30)
        except Exception:
            return errors
        for row in rows:
            if row.get('status') in ('failed', 'interrupted'):
                errors.append({
                    'id': row.get('id'),
                    'status': row.get('status'),
                    'stage': row.get('stage'),
                    'error': (row.get('error') or '')[:300],
                    'updated': _iso(row['updated']) if row.get('updated') else None,
                })
            if len(errors) >= limit:
                break
        return errors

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
        if self._restart_scheduled:
            reasons.append('再起動が既に予約されている')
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
            'gpu_locked': (self.gpu_lock.locked()
                           if self.gpu_lock is not None else None),
            'recent_errors': self._recent_errors(),
            'mcp_restart_enabled': self.restart_enabled(),
            'restart_allowed': not reasons,
            'restart_blocked_reasons': reasons,
            'restart_scope': '本体（uvicorn）のみ。MCPゲートウェイとOllamaは維持し、'
                             'ゲートウェイ自体の再起動は対象外',
        }

    # --- 再起動 ---
    def _audit(self, record):
        # 再起動の記録は必須。記録できない場合は再起動しない（安全側）。
        log_dir = self.base.parent / 'runtime' / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps({'ts': _iso(time.time()), **record},
                          ensure_ascii=False)
        with (log_dir / 'mcp-restart.log').open('a', encoding='utf-8') as f:
            f.write(line + '\n')

    def _spawn_helper(self):
        helper = self.base / 'tools' / 'restart_studio.py'
        command = [sys.executable, '-B', str(helper),
                   '--studio', str(self.base),
                   '--old-pid', str(os.getpid())]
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

    async def _restart_after_response(self):
        # 応答がゲートウェイへ届く時間を確保してから終了する。
        await asyncio.sleep(self._delay)
        try:
            self._spawn()
        except Exception:
            # ヘルパーを起動できない場合は本体を落とさない。
            # 落としたまま復帰できない状態を避けるため。
            self._restart_scheduled = False
            try:
                self._audit({'event': 'restart_helper_spawn_failed'})
            except Exception:
                pass
            return
        self._exit(0)

    def request_restart(self, force=False, reason=None):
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
        active = len(job_ids) + len(workflow_ids)
        if active and not force:
            raise ValueError(
                f'実行中のジョブ/開発計画が{active}件あるため再起動を拒否した。'
                '完了を待つか、force=true と reason を指定すること')
        if active and force and not (reason or '').strip():
            raise ValueError('force=true で実行中ジョブを中断する場合は '
                             'reason が必須')
        self._audit({'event': 'restart_requested', 'force': force,
                     'reason': reason, 'active_jobs': job_ids,
                     'active_workflows': workflow_ids,
                     'version': APP_VERSION})
        self._restart_scheduled = True
        try:
            asyncio.get_running_loop().create_task(
                self._restart_after_response())
        except RuntimeError:
            self._restart_scheduled = False
            raise ValueError('Restart requires a running event loop')
        return {
            'restart_scheduled': True,
            'scope': '本体（uvicorn）のみ再起動。MCPゲートウェイとOllamaは維持',
            'force': force,
            'interrupted_jobs': job_ids if force else [],
            'interrupted_workflows': workflow_ids if force else [],
            'verify': '数秒〜1分後に studio_status または '
                      'get_development_health を呼び、started_at が更新され '
                      'version が返ることを確認する。応答しない場合は '
                      'runtime/logs/studio-YYYY-MM-DD.log と '
                      'runtime/logs/mcp-restart.log を確認する',
        }
