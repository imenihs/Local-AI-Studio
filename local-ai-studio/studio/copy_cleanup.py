# -*- coding: utf-8 -*-
"""判断の済んだ候補から、変えていない写しだけを片づける（自律作業設計 §5.2、I-03・U-01）。

候補のフォルダには、変えたファイルのほかに、テストのための元のソースの写しが
入っている。使い終わった写しだけを、決めた日数の後に消す。

- 対象は、反映済み・却下済み・失敗の候補だけ。判断を待つ候補、古い候補、
  中止・中断、反映の途中や記録の読めないものには触らない（U-01）。
- 残すのは、変えたファイルと、フォルダの外側にある差分・記録・バックアップ・
  候補の Git 履歴。継承・差分の表示・反映を元に戻す操作は、消した後も使える。
- 消すと、その候補ではテストを動かせない。始める前に印を書き、テストの開始と
  同じ鍵で確かめるので、動いているテストの下からファイルを消すことはない。
"""
import json
import os
import re
import stat
import sys
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .retention import (DEFAULT_COPY_RETENTION_DAYS, MAX_RETENTION_DAYS,
                        validate_retention_days)

MARK = 'copy-removed.json'
STATE = 'copy-cleanup.json'
SETTING = 'candidate_copy_retention_days'
REMOVED_MESSAGE = ('この候補の写しは、保持日数を過ぎたため片づけました。'
                   'テストは、新しいジョブで作り直してから動かしてください')
_JOB_ID = re.compile(r'^[0-9a-f]{32}$')
_DAY = 86400


def copy_removed(base, job_id):
    """この候補の写しを片づけた（または片づけ始めた）か。"""
    return (Path(base) / '.localai-work' / str(job_id) / MARK).is_file()


def _is_link(entry):
    return entry.is_symlink() or entry.is_junction()


def _write_json(path, data):
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding='utf-8')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _kept_names(folder, status):
    """候補で変えたファイルの名前。決められなければ None（何も消さない）。"""
    path = folder / 'manifest.json'
    if not path.exists():
        # 写している途中で失敗した候補。編集はまだ1つも始まっていない。
        return set() if status == 'failed' else None
    try:
        files = json.loads(path.read_text(encoding='utf-8'))['files']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(files, dict) or not files:
        return None
    return {name.casefold() for name in files}


def _remove_tree(folder, prefix, keep, count):
    """keep に無いファイルを消す。フォルダは空になったときだけ消す。"""
    empty = True
    with os.scandir(folder) as found:
        entries = list(found)
    for entry in entries:
        name = prefix + entry.name
        if _is_link(entry):
            # リンクの先は候補の外かもしれない。たどらず、触らない。
            count['left'] += 1
            empty = False
        elif entry.is_dir(follow_symlinks=False):
            if _remove_tree(entry.path, name + '/', keep, count):
                try:
                    os.rmdir(entry.path)
                    continue
                except OSError:
                    count['left'] += 1
            empty = False
        elif name.casefold() in keep:
            empty = False
        else:
            try:
                info = entry.stat(follow_symlinks=False)
                if not info.st_mode & stat.S_IWRITE:
                    os.chmod(entry.path, stat.S_IWRITE)
                os.unlink(entry.path)
                count['files'] += 1
                count['bytes'] += info.st_size
            except OSError:
                count['left'] += 1      # 使用中など。次の回にもう一度試す。
                empty = False
    return empty


class CopyCleaner:
    """1日1回、期限を過ぎた写しを片づける。"""

    def __init__(self, base, jobs, config_provider, clock=time.time,
                 initial_delay=600.0, interval=_DAY, poll=60.0):
        self.base = Path(base)
        self.jobs = jobs
        self._config = config_provider
        self._clock = clock
        self._interval = interval
        self._poll = poll
        self._first = clock() + initial_delay
        self._run_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._error = None

    def days(self):
        """保存済みの設定から読む。読めなければ例外にし、何も消さない。"""
        remote = ((self._config().get('development') or {})
                  .get('remote') or {})
        return validate_retention_days(remote.get(SETTING), SETTING,
                                       default=DEFAULT_COPY_RETENTION_DAYS)

    def _work(self):
        return self.base / '.localai-work'

    def _last(self):
        try:
            data = json.loads(
                (self._work() / STATE).read_text(encoding='utf-8'))
            return data if isinstance(data, dict) and isinstance(
                data.get('at'), (int, float)) else None
        except (OSError, ValueError):
            return None

    def _next(self, last=None):
        last = last or self._last()
        return max(self._first, last['at'] + self._interval) \
            if last else self._first

    def status(self):
        """画面に出す状態。読めないものがあっても、画面全体は落とさない。"""
        def shown(value):
            return datetime.fromtimestamp(value).astimezone().isoformat(
                timespec='seconds')
        try:
            days, error = self.days(), self._error
        except Exception as exc:
            days, error = None, '設定を読めません: ' + str(exc)[:300]
        last = self._last()
        return {'retention_days': days, 'error': error,
                'running': self._run_lock.locked(),
                'last_run': {**last, 'at': shown(last['at'])}
                if last else None,
                'next_run_at': shown(self._next(last))
                if self._thread is not None and days else None}

    def targets(self, days=None):
        """片づけてよい候補の (番号, 状態)。判断の済んだ時刻から数える。"""
        from .jobs.store import _job_category, promotion_status
        limit = self._clock() - (days or self.days()) * _DAY
        with closing(self.jobs.db()) as c:
            rows = c.execute(
                "SELECT id,status,stage,updated FROM dev_jobs "
                "WHERE status IN ('needs_review','failed') AND updated<? "
                "ORDER BY updated", (limit,)).fetchall()
            rejected = dict(c.execute(
                'SELECT job_id,created FROM dev_job_rejections').fetchall())
        for job_id, status, stage, _updated in rows:
            if not _JOB_ID.match(job_id or ''):
                continue
            folder = self._work() / job_id
            if not (folder / 'candidate').is_dir() or self._done(folder):
                continue
            promoted = promotion_status(self.base, job_id)
            # 途中で止まった反映と、読めない記録は、判断が済んでいない。
            if promoted not in (None, 'promoted', 'rolled_back'):
                continue
            category = _job_category(status, stage, promoted,
                                     job_id in rejected)
            if category not in ('integrated', 'rejected', 'failed'):
                continue
            decided = rejected.get(job_id, 0)
            if promoted == 'promoted':
                try:
                    decided = max(decided, (folder / 'promotion.json')
                                  .stat().st_mtime)
                except OSError:
                    continue
            if decided < limit:
                yield job_id, status

    @staticmethod
    def _done(folder):
        try:
            return json.loads((folder / MARK).read_text(
                encoding='utf-8')).get('complete') is True
        except (OSError, ValueError, AttributeError):
            return False

    def clean(self, job_id, status):
        """1件を片づける。触らなかったときは None を返す。"""
        folder = self._work() / job_id
        candidate = folder / 'candidate'
        if folder.is_symlink() or folder.is_junction() \
                or candidate.is_symlink() or candidate.is_junction():
            return None
        keep = _kept_names(folder, status)
        if keep is None:
            return None
        mark = {'at': self._clock(), 'complete': False}
        # 印を先に書く。テストの開始は、同じ鍵の中でこの印を見る。
        if not self.jobs.chat_agent.claim_copy(
                job_id, lambda: _write_json(folder / MARK, mark)):
            return None
        count = {'files': 0, 'bytes': 0, 'left': 0}
        _remove_tree(candidate, '', keep, count)
        _write_json(folder / MARK,
                    {**mark, **count, 'complete': count['left'] == 0})
        return count

    def run_once(self):
        """期限を過ぎたものを片づけ、結果を残す。重なったら None。"""
        if not self._run_lock.acquire(blocking=False):
            return None
        try:
            days = self.days()
            total = {'at': self._clock(), 'days': days, 'candidates': 0,
                     'files': 0, 'bytes': 0, 'left': 0, 'failed': 0}
            for job_id, status in list(self.targets(days)):
                # 途中で止めても、次の回が続きから始める。
                if self._stop.is_set():
                    break
                try:
                    count = self.clean(job_id, status)
                except OSError:
                    total['failed'] += 1
                    continue
                if count is None:
                    continue
                total['candidates'] += 1
                for key in ('files', 'bytes', 'left'):
                    total[key] += count[key]
            if self._work().is_dir():
                _write_json(self._work() / STATE, total)
            self._error = None
            return total
        except Exception as exc:
            self._error = '%s: %s' % (type(exc).__name__, str(exc)[:300])
            raise
        finally:
            self._run_lock.release()

    def due(self):
        """今、片づける時刻か。日数を短くしたときは、次の日を待たない。"""
        if self._clock() < self._first:
            return False
        last = self._last()
        return self._clock() >= self._next(last) or bool(
            last and self.days() < last.get('days', MAX_RETENTION_DAYS))

    def _loop(self):
        while not self._stop.wait(self._poll):
            try:
                if self.due():
                    done = self.run_once()
                    if done and done['candidates']:
                        print('candidate copies removed: %(candidates)d '
                              'candidates, %(files)d files, %(bytes)d bytes, '
                              '%(left)d left' % done, flush=True)
            except Exception as exc:
                # 片づけの失敗で本体を止めない。理由は画面に出し、間を空ける。
                self._error = '%s: %s' % (type(exc).__name__, str(exc)[:300])
                print('candidate copy cleanup failed: '
                      + type(exc).__name__, file=sys.stderr, flush=True)
                self._stop.wait(3600)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name='candidate-copy-cleanup', daemon=True)
            self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


def install_copy_cleanup(app, base, jobs, config_provider):
    """本体が動いている間だけ片づける。状態は /remote の状態表示に載せる。"""
    cleaner = CopyCleaner(base, jobs, config_provider)
    jobs.remote_service.copies = cleaner

    @app.on_event('startup')
    async def start_copy_cleanup():
        cleaner.start()

    @app.on_event('shutdown')
    async def stop_copy_cleanup():
        cleaner._stop.set()
    return cleaner
