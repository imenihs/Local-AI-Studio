# -*- coding: utf-8 -*-
"""バックアップの管理API・状態表示・定期実行（担当Y, 2026-12-16）。

作成・検証・保持期限 prune の実体は studio/backup.py（担当V）。
ここではその入口だけを担う:

- 保存先・保持・間隔・容量の上限は config.local.json の backup に持ち、
  画面（PUT /api/v1/admin/backup/settings）から変えられる。
  未指定・不正なら明示エラーにし、既定の場所へ勝手に書かない。
  設定は状態取得・実行のたびに読み直すため、保存先の変更に
  再起動は不要（定期実行は最大60秒で新しい設定を拾う）。
- 状態表示と手動作成は設定変更と同じゲート（admin ユーザ
  セッション、または許可ネットワーク直接アクセス）だけに開く。
  バックアップには config.local.json が含まれるため、保存先パスを
  含む状態も operator/chat・中継キーセッションへは出さない。
- 定期実行はアプリ内スレッド1本。手動作成と同一ロックで直列化し、
  二重実行は 409 / スキップにする。失敗してもスレッドは止めず、
  次回は間隔後（即時リトライでディスクを叩き続けない）。
  直近の成否は状態表示に残す（再起動で消える。永続記録は
  バックアップ自体の manifest が担う）。
"""
import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

from . import backup as backup_core
from .capability_registry import require_operation_switch
from .remote_settings import (RemoteSettingsStore, SettingsError,
                              require_allowed_client)
from .user_auth import is_admin_session

DEFAULT_INTERVAL_HOURS = 24
_POLL_SECONDS = 60.0
_KNOWN_KEYS = {'destination', 'retention_days', 'keep_min',
               'schedule_interval_hours', 'max_total_gb'}
_NOT_CONFIGURED = (
    'バックアップ保存先が未指定です。システム設定の「バックアップ」で、'
    'アプリの外のフォルダを D:/backups/local-ai-studio のような絶対パスで'
    '指定してください（config.local.json の backup に保存されます。'
    '未指定のままでは作成しません）')


class BackupConfigError(ValueError):
    """保存先未指定・設定不正の明示エラー（code 付きで UI へ出す）。"""

    def __init__(self, message, code='BACKUP_CONFIG_INVALID'):
        super().__init__(message)
        self.code = code


class BackupRunningError(RuntimeError):
    """手動・定期が重なった場合。二重作成はしない。"""


def _int_setting(raw, key, default, low, high):
    value = raw.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise BackupConfigError(
            f'backup.{key} は {low}〜{high} の整数で指定してください'
            f'（現在値: {value!r}）')
    return value


def parse_backup_config(config, base):
    """設定 dict から実効バックアップ設定を返す。不正は明示エラー。

    destination 未指定だけは code=BACKUP_NOT_CONFIGURED で区別する
    （UI が「未設定」と「設定ミス」を出し分けられるように）。
    """
    raw = (config or {}).get('backup')
    if raw is None:
        raise BackupConfigError(_NOT_CONFIGURED, 'BACKUP_NOT_CONFIGURED')
    if not isinstance(raw, dict):
        raise BackupConfigError('backup はオブジェクトで指定してください')
    unknown = sorted(set(raw) - _KNOWN_KEYS)
    if unknown:
        # 打ち間違い（destinaton 等）を黙って無視すると未指定扱いに
        # 見えて原因が分からないため、キー名を出して止める。
        raise BackupConfigError(
            f'backup の未知のキーです: {", ".join(unknown)}'
            f'（使えるのは {", ".join(sorted(_KNOWN_KEYS))}）')
    dest = raw.get('destination')
    if dest is None or (isinstance(dest, str) and not dest.strip()):
        raise BackupConfigError(_NOT_CONFIGURED, 'BACKUP_NOT_CONFIGURED')
    if not isinstance(dest, str):
        raise BackupConfigError('backup.destination は文字列で指定してください')
    dest_path = Path(dest.strip())
    if not dest_path.is_absolute():
        # 相対パスは起動時の作業フォルダで意味が変わるため受けない。
        raise BackupConfigError(
            'backup.destination は絶対パスで指定してください'
            f'（現在値: {dest!r}）')
    base_path = Path(base)
    if dest_path.resolve() == base_path.resolve() or \
            dest_path.resolve().is_relative_to(base_path.resolve()):
        raise BackupConfigError(
            'backup.destination はアプリフォルダの外を指定してください')
    if dest_path.exists() and not dest_path.is_dir():
        raise BackupConfigError(
            f'backup.destination がフォルダではありません: {dest_path}')
    return {
        'destination': dest_path,
        'retention_days': _int_setting(
            raw, 'retention_days', backup_core.DEFAULT_RETENTION_DAYS,
            1, 3650),
        'keep_min': _int_setting(
            raw, 'keep_min', backup_core.DEFAULT_KEEP_MIN, 1, 1000),
        'schedule_interval_hours': _int_setting(
            raw, 'schedule_interval_hours', DEFAULT_INTERVAL_HOURS,
            0, 8760),
        'max_total_gb': _int_setting(
            raw, 'max_total_gb', backup_core.DEFAULT_MAX_TOTAL_GB,
            1, 100000),
    }


def save_backup_settings(base, payload):
    """画面からの設定を検証して config.local.json へ保存する。

    バックアップは設定とチャットの中身を含む。画面から外部の共有フォルダへ
    出力先を変えられると持ち出しの経路になるため、新しい保存先はこのPCの
    ドライブ（D:/... など）だけを受ける。共有フォルダは手元の設定ファイルで
    指定し、画面ではその値を保ったまま他の項目だけを変えられる。
    """
    if not isinstance(payload, dict):
        raise BackupConfigError('設定はオブジェクトで指定してください')
    store = RemoteSettingsStore(base)
    current = store.load_merged_config().get('backup')
    current = current if isinstance(current, dict) else {}
    merged = {**current, **payload}
    parse_backup_config({'backup': merged}, base)
    destination = Path(merged['destination']).resolve()
    # 画面へは区切り文字などをそろえた形で返しているので、文字列では比べない。
    before = current.get('destination')
    same = isinstance(before, str) and before.strip() and \
        Path(before).resolve() == destination
    if not same and destination.drive.startswith('\\\\'):
        raise BackupConfigError(
            '共有フォルダは画面から指定できません。このPCのドライブを'
            '指定するか、config.local.json で指定してください')
    return store.save_section('backup', merged)


def _backup_entry(path, index, settings):
    """一覧1件分。作成時刻はフォルダ名、期限は作成+保持日数。

    最新 keep_min 件は期限を過ぎても prune 対象外であることを
    protected_by_keep_min で明示する（期限表示だけだと消えるように
    見えるため）。manifest が読めなければ error として残し、
    一覧全体は落とさない。
    """
    stamp = datetime.strptime(path.name[len(backup_core.BACKUP_PREFIX):][:15],
                              '%Y%m%d-%H%M%S')
    entry = {
        'name': path.name,
        'created_at': stamp.isoformat(timespec='seconds'),
        'expires_at': (stamp + timedelta(
            days=settings['retention_days'])).isoformat(timespec='seconds'),
        'protected_by_keep_min': index < settings['keep_min'],
        'files': None,
        'size_bytes': None,
        'error': None,
    }
    try:
        manifest = json.loads(
            (path / 'manifest.json').read_text(encoding='utf-8'))
        files = manifest['files']
        entry['files'] = len(files)
        entry['size_bytes'] = sum(int(f['size']) for f in files)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        entry['error'] = f'manifest を読めません: {exc}'
    return entry


class BackupService:
    """状態取得・手動作成・定期実行を1つのロックで直列化する。"""

    def __init__(self, base, config_provider, now=None,
                 initial_delay_seconds=60.0, poll_seconds=_POLL_SECONDS):
        self.base = Path(base)
        self._config_provider = config_provider
        self._now = now or datetime.now
        self._initial_delay = initial_delay_seconds
        self._poll = poll_seconds
        self._run_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._last_run = None
        self._next_run_at = None
        self._config_signature = None
        self._stop = threading.Event()
        self._thread = None

    def _settings(self):
        return parse_backup_config(self._config_provider(), self.base)

    def status(self):
        """admin 向け状態。未指定・設定不正でも 200 相当の dict で返し、
        configured=False と理由を出す（画面で直し方が分かるように）。"""
        with self._state_lock:
            last_run = dict(self._last_run) if self._last_run else None
            next_run = self._next_run_at
        try:
            settings = self._settings()
        except BackupConfigError as exc:
            return {'configured': False, 'error': str(exc),
                    'code': exc.code, 'backups': [],
                    'last_run': last_run, 'next_run_at': None,
                    'schedule_enabled': False, 'running': False}
        except Exception as exc:  # 設定ファイル自体が壊れている場合
            return {'configured': False,
                    'error': f'設定を読めません: {exc}',
                    'code': 'BACKUP_CONFIG_INVALID', 'backups': [],
                    'last_run': last_run, 'next_run_at': None,
                    'schedule_enabled': False, 'running': False}
        try:
            paths = backup_core.list_backups(settings['destination'])
            incomplete = backup_core.list_incomplete(
                settings['destination'])
        except OSError as exc:
            # 保存先が読めない（接続切れ・権限）場合に 500 の汎用
            # エラーで落とさず、保存先と次アクションを示す（タスクAW）。
            # 設定自体は有効なので destination も返し、画面側で
            # 「未指定」と取り違えないようにする。
            return {'configured': False,
                    'error': f"保存先「{settings['destination']}」の"
                             f'バックアップ一覧を読めません: {exc}。'
                             '保存先の接続と読み取り権限を確認してから、'
                             '状態を再読み込みしてください',
                    'code': 'BACKUP_DESTINATION_UNREADABLE',
                    'destination': str(settings['destination']),
                    'backups': [], 'last_run': last_run,
                    'next_run_at': None, 'schedule_enabled': False,
                    'running': self._run_lock.locked()}
        interval = settings['schedule_interval_hours']
        return {
            'configured': True,
            'error': None,
            'destination': str(settings['destination']),
            'retention_days': settings['retention_days'],
            'keep_min': settings['keep_min'],
            'max_total_gb': settings['max_total_gb'],
            'schedule_interval_hours': interval,
            'schedule_enabled': interval > 0,
            'next_run_at': (next_run.isoformat(timespec='seconds')
                            if interval > 0 and next_run else None),
            'running': self._run_lock.locked(),
            'last_run': last_run,
            'backups': [_backup_entry(p, i, settings)
                        for i, p in enumerate(paths)],
            # 作成中のものは、作りかけの残りとして数えない。
            'incomplete': len(incomplete) - (
                1 if incomplete and self._run_lock.locked() else 0),
        }

    def run_once(self, trigger):
        """バックアップを1回作る。重なったら BackupRunningError。"""
        settings = self._settings()  # 未指定・不正はここで明示エラー
        if not self._run_lock.acquire(blocking=False):
            raise BackupRunningError(
                'バックアップを作成中です。完了してから再度実行してください')
        started = self._now()
        try:
            result = backup_core.create_backup(
                self.base, settings['destination'],
                retention_days=settings['retention_days'],
                keep_min=settings['keep_min'], now=started,
                max_total_gb=settings['max_total_gb'])
        except BaseException as exc:
            self._record(trigger, started, ok=False, error=str(exc),
                         settings=settings)
            raise
        finally:
            self._run_lock.release()
        record = self._record(trigger, started, ok=True, settings=settings,
                              backup_name=Path(result['backup']).name,
                              pruned=result['pruned']
                              + result['pruned_by_quota'])
        return {**result, 'trigger': trigger, 'last_run': record}

    def _record(self, trigger, started, ok, settings, error=None,
                backup_name=None, pruned=None):
        record = {'at': started.isoformat(timespec='seconds'),
                  'trigger': trigger, 'ok': ok, 'error': error,
                  'backup': backup_name, 'pruned': pruned or []}
        interval = settings['schedule_interval_hours']
        with self._state_lock:
            self._last_run = record
            # 手動作成直後に定期が重ならないよう、次回は今回から数える。
            self._next_run_at = (started + timedelta(hours=interval)
                                 if interval > 0 else None)
        return record

    def _plan_next_run(self, settings):
        """設定が変わった直後・起動直後の次回時刻を決める。

        最新バックアップ+間隔が未来ならそこまで待ち、過ぎていれば
        起動直後の混雑を避けて initial_delay 後に1回作る。
        バックアップが1件も無ければ同じく initial_delay 後。
        """
        interval = settings['schedule_interval_hours']
        if interval <= 0:
            return None
        now = self._now()
        paths = backup_core.list_backups(settings['destination'])
        if paths:
            stamp = datetime.strptime(
                paths[0].name[len(backup_core.BACKUP_PREFIX):][:15],
                '%Y%m%d-%H%M%S')
            due = stamp + timedelta(hours=interval)
            if due > now:
                return due
        return now + timedelta(seconds=self._initial_delay)

    def _scheduler_loop(self):
        while not self._stop.is_set():
            try:
                settings = self._settings()
            except Exception:
                # 未指定・設定不正の間は作らない。設定を直せば
                # 次のポーリングで拾う（再起動不要）。
                with self._state_lock:
                    self._next_run_at = None
                    self._config_signature = None
                self._stop.wait(self._poll)
                continue
            signature = (str(settings['destination']),
                         settings['schedule_interval_hours'])
            with self._state_lock:
                if signature != self._config_signature:
                    self._config_signature = signature
                    self._next_run_at = self._plan_next_run(settings)
                next_run = self._next_run_at
            if next_run is None:
                self._stop.wait(self._poll)
                continue
            wait = (next_run - self._now()).total_seconds()
            if wait > 0:
                # 設定変更を拾えるようポーリング間隔で起きる。
                self._stop.wait(min(wait, self._poll))
                continue
            try:
                self.run_once('schedule')
            except BackupRunningError:
                # 手動作成中。終われば手動側が次回をずらすため、
                # ここでは少し待って再判定する。
                self._stop.wait(min(5.0, self._poll))
            except Exception:
                # 失敗は _record 済みで次回も間隔後へ進む。
                # スレッドは止めない（次回に再試行する）。
                pass

    def start(self):
        if self._thread is not None:
            return self
        self._thread = threading.Thread(
            target=self._scheduler_loop, name='backup-scheduler',
            daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


def install_backup(app, base, config_provider, config=None,
                   start_scheduler=True):
    """管理APIを登録し、定期実行スレッドを起動する。"""
    from fastapi import HTTPException, Request
    from fastapi.responses import JSONResponse

    service = BackupService(base, config_provider)

    def require_admin(request):
        # 設定変更（integration._require_allowed_network）と同じゲート。
        principal = getattr(request.state, 'principal', None) or {}
        if is_admin_session(principal):
            return
        if principal.get('kind') in ('gateway_user', 'gateway_key'):
            raise HTTPException(
                403, 'バックアップの表示・作成は、許可ネットワークからの'
                     '直接アクセス、またはadminロールでログインした'
                     '場合のみ許可されます')
        development = (config or {}).get('development')
        remote = development.get('remote') \
            if isinstance(development, dict) else None
        allowed = remote.get('config_allowed_networks') \
            if isinstance(remote, dict) else None
        try:
            require_allowed_client(
                request.client.host if request.client else None,
                request.headers, allowed)
        except SettingsError as exc:
            raise HTTPException(403, str(exc))

    @app.get('/api/v1/admin/backup/status')
    def backup_status(request: Request):
        require_admin(request)
        return service.status()

    @app.post('/api/v1/admin/backup/create')
    def backup_create(request: Request, payload: dict):
        require_admin(request)
        # §59共通判定: 状態表示は診断入口として対象外、作成だけ止める。
        require_operation_switch(config, 'service.backup')
        if not isinstance(payload, dict) \
                or payload.get('confirm') is not True:
            return JSONResponse(
                {'error': '作成前に確認が必要です（confirm=true）',
                 'code': 'BACKUP_CONFIRM_REQUIRED'}, 400)
        try:
            return service.run_once('manual')
        except BackupConfigError as exc:
            return JSONResponse({'error': str(exc), 'code': exc.code}, 400)
        except BackupRunningError as exc:
            return JSONResponse(
                {'error': str(exc), 'code': 'BACKUP_RUNNING'}, 409)
        except Exception as exc:
            return JSONResponse(
                {'error': f'バックアップ作成に失敗しました: {exc}',
                 'code': 'BACKUP_FAILED'}, 500)

    @app.put('/api/v1/admin/backup/settings')
    def backup_settings(request: Request, payload: dict):
        require_admin(request)
        require_operation_switch(config, 'service.backup')
        if payload.get('confirm') is not True:
            return JSONResponse(
                {'error': '設定の保存には確認が必要です（confirm=true）',
                 'code': 'BACKUP_CONFIRM_REQUIRED'}, 400)
        try:
            save_backup_settings(base, payload.get('settings'))
        except (BackupConfigError, SettingsError) as exc:
            return JSONResponse(
                {'error': str(exc), 'code': getattr(
                    exc, 'code', 'BACKUP_CONFIG_INVALID')}, 400)
        principal = getattr(request.state, 'principal', None) or {}
        state = service.status()
        RemoteSettingsStore(base).audit(
            'backup_settings_saved',
            {key: state.get(key) for key in sorted(_KNOWN_KEYS)},
            client='admin:' + principal['username']
            if principal.get('username') else 'allowed_network')
        return state

    if start_scheduler:
        service.start()
    return service
