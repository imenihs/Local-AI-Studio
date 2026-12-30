# -*- coding: utf-8 -*-
"""長い調査コマンドを裏で動かし、番号で状態を見て、止める（§3.7、設計ID AK-01）。

動かす所・写し・隔離・出力のマスクは isolated_exec.py と同じ。ここが持つのは、
番号と記録、途中までの出力、取消だけ。

- 記録（DB）には、対象・命令の先頭・終わり方を残す。出力は残さない。ソースの
  写しが、別の場所に長く残るため。出力はメモリに持ち、直近の分だけ読める。
- Studio が止まると、隔離した環境も標準入力が閉じて終わる。起動時に、動いて
  いた記録を「中断」にする。成功とも、続いているとも扱わない。
- 見えるのは、頼んだ本人の分だけ（§76）。他人の番号は「無い」と返す。
"""
import contextvars
import json
import threading
import time
import uuid
from contextlib import closing

from . import work_link
from .capability_principals import current_owner_scope
from .remote_ops.masking import mask_secrets
from .request_trace import current as current_request_number

DEFAULT_LONG_SECONDS = 1800
MAX_LONG_SECONDS = 7200
# 1つの出力（標準出力・標準エラー）を、メモリに持つ量と、1回に返す量。
KEEP_BYTES = 1_000_000
PAGE_CHARS = 24000
TAIL_CHARS = 4000
# チャットのツール結果は8000字で切られる。ほかの項目の分を残した長さ。
CHAT_CHARS = 5000
KEEP_OUTPUTS = 10
STREAMS = ('stdout', 'stderr')
MISSING = 'Unknown execution_id'
_COLUMNS = ('id', 'owner_id', 'workspace', 'candidate_id', 'command', 'status',
            'exit_code', 'limit_seconds', 'seconds', 'note',
            'http_request_id', 'created', 'finished')
STATUS_NOTES = {
    'interrupted': 'Studio が止まったため中断した。結果は分からない。必要なら、'
                   'もう一度始める',
    'cancelled': '頼まれて止めた。出力は途中まで',
}


MCP_NOTE = ('Started in the background. Read the state and output with '
            'get_isolated_command, stop it with cancel_isolated_command')
CHAT_NOTE = '裏で始めた。状態と出力は get_execution_result で読む'


def with_hint(result):
    """短い実行が時間で止まったら、長く動かす方法を添える。"""
    if result.get('status') == 'time_limit':
        result['note'] = result.get('note', '') + \
            '。長くかかる処理は background を true にして動かす'
    return result


def wants_background(args):
    value = args.get('background', False)
    if not isinstance(value, bool):
        raise ValueError('background は true か false で指定してください')
    return value


def long_limit(config):
    """裏で動かす命令の、時間の上限。開発ジョブ1件の上限と同じにする。"""
    dev = config.get('development') if isinstance(config, dict) else None
    value = (dev or {}).get('job_timeout_seconds', DEFAULT_LONG_SECONDS)
    return max(1, min(MAX_LONG_SECONDS, value)) if type(value) is int \
        else DEFAULT_LONG_SECONDS


def _tail(raw):
    """動いている間に見せる、最後の完全な行まで。"""
    text = raw.decode('utf-8', 'replace')
    text = mask_secrets(text[:text.rfind('\n') + 1])
    # 終わりの印がまだ来ていない鍵は、マスクの対象にならない。そこから先は
    # 見せない。
    begin = text.rfind('-----BEGIN ')
    if begin >= 0 and '-----END ' not in text[begin:]:
        text = text[:begin]
    return text[-TAIL_CHARS:]


def _label(workspace, command):
    return '調査コマンド（%s）: %s' % (
        workspace, mask_secrets(' '.join(command.split()))[:80])


class IsolatedRuns:
    def __init__(self, executor, db, retention_days=None, clock=time.time):
        self.executor = executor
        self.db = db
        self.retention_days = retention_days
        self.clock = clock
        self._lock = threading.Lock()
        self._live = {}
        with closing(db()) as c:
            c.execute(
                'CREATE TABLE IF NOT EXISTS isolated_runs('
                'id TEXT PRIMARY KEY,owner_id TEXT,workspace TEXT NOT NULL,'
                'candidate_id TEXT,command TEXT NOT NULL,status TEXT NOT NULL,'
                'exit_code INTEGER,limit_seconds INTEGER,seconds REAL,'
                'note TEXT,http_request_id TEXT,created REAL NOT NULL,'
                'finished REAL)')
            c.execute("UPDATE isolated_runs SET status='interrupted',"
                      "finished=?,note=? WHERE status='running'",
                      (clock(), STATUS_NOTES['interrupted']))
            c.commit()

    # --- 始める ---
    def start(self, scope, workspace, command, paths=None,
              timeout_seconds=None, candidate_id=None, note=MCP_NOTE):
        """確かめられる誤りはその場で断り、始めたら番号を返す。"""
        limit = long_limit(self.executor.config)
        if timeout_seconds is not None and (
                type(timeout_seconds) is not int
                or not 1 <= timeout_seconds <= limit):
            raise ValueError('裏で動かすときの timeout_seconds は1〜%dの整数で'
                             '指定してください' % limit)
        seconds = timeout_seconds or limit
        prepared = self.executor.prepare(
            workspace, command, paths, candidate_id)
        with self._lock:
            # 1件に絞る。長い処理が実行の枠を埋めて、短い調査が待たされない
            # ようにするため。
            busy = [k for k, r in self._live.items() if r['status'] == 'running']
            if busy:
                raise ValueError(
                    '裏で動く調査コマンドは1件ずつです。execution_id=%s が'
                    '終わるのを待つか、止めてからやり直してください'
                    % (busy[0] if self._row(busy[0], scope) else '（別の人の分）'))
            run_id = uuid.uuid4().hex
            live = {'status': 'running', 'cancel': threading.Event(),
                    'raw': {name: bytearray() for name in STREAMS},
                    'started': self.clock(), 'value': None}
            self._live[run_id] = live
        try:
            with closing(self.db()) as c:
                self._prune(c)
                c.execute(
                    'INSERT INTO isolated_runs(id,owner_id,workspace,'
                    'candidate_id,command,status,limit_seconds,'
                    'http_request_id,created) VALUES(?,?,?,?,?,?,?,?,?)',
                    (run_id, scope.new_owner_id, workspace, candidate_id,
                     mask_secrets(' '.join(command.split()))[:200], 'running',
                     seconds, current_request_number(), live['started']))
                c.commit()
            work_link.created('command', run_id)
            # 通信番号と、頼んだ主体を、裏の実行にも引き継ぐ（§85）。
            threading.Thread(
                target=contextvars.copy_context().run,
                args=(self._work, run_id, live, prepared, seconds),
                daemon=True, name='isolated-run').start()
        except BaseException:
            with self._lock:
                self._live.pop(run_id, None)
            raise
        return {'execution_id': run_id, 'status': 'running',
                'label': _label(workspace, command),
                'time_limit_seconds': seconds, 'note': note}

    def _work(self, run_id, live, prepared, seconds):
        def receive(name, data):
            kept = live['raw'][name]
            kept += data[:max(0, KEEP_BYTES - len(kept))]
        try:
            value = self.executor.execute(
                prepared, seconds, output_limit=KEEP_BYTES,
                on_output=receive, cancel=live['cancel'],
                collected=live['raw'])
            status = value['status']
        except Exception as error:
            # 始められなかった・隔離が成立しない。実行した扱いにしない。
            value = {'error': mask_secrets(
                str(error) or type(error).__name__)[:1000]}
            status = 'refused'
        note = value.get('error') or value.get('note')
        try:
            self._finish(run_id, status, value, note)
        finally:
            with self._lock:
                live.update(value=value, status=status)
                live['raw'] = None
                done = [k for k, r in self._live.items()
                        if r['status'] != 'running']
                for key in done[:-KEEP_OUTPUTS]:
                    del self._live[key]

    def _finish(self, run_id, status, value, note):
        with closing(self.db()) as c:
            c.execute(
                'UPDATE isolated_runs SET status=?,exit_code=?,seconds=?,'
                'note=?,finished=? WHERE id=?',
                (status, value.get('exit_code'), value.get('elapsed_seconds'),
                 (note or '')[:1000] or None, self.clock(), run_id))
            c.commit()

    def _prune(self, c):
        """監査ログと同じ日数で消す。日数を読めないときは消さない。"""
        if self.retention_days is None:
            return
        try:
            cutoff = self.clock() - self.retention_days() * 86400
        except Exception:
            return
        c.execute("DELETE FROM isolated_runs WHERE status<>'running' "
                  'AND finished<?', (cutoff,))

    # --- 見る ---
    def _row(self, run_id, scope):
        if not isinstance(run_id, str):
            return None
        with closing(self.db()) as c:
            row = c.execute('SELECT %s FROM isolated_runs WHERE id=?'
                            % ','.join(_COLUMNS), (run_id,)).fetchone()
        row = dict(zip(_COLUMNS, row)) if row else None
        return row if row and scope.can_access(row['owner_id']) else None

    def own(self, run_id, scope):
        row = self._row(run_id, scope)
        if row is None:
            raise ValueError(MISSING)
        return row

    def workspace_of(self, run_id, scope=None):
        """番号で指した記録の対象。無い番号と他人の番号は None。"""
        row = self._row(run_id, scope or current_owner_scope())
        return row['workspace'] if row else None

    def _summary(self, row):
        value = {'execution_id': row['id'], **{
            key: row[key] for key in _COLUMNS[2:] if key != 'finished'}}
        if row['status'] == 'running':
            value['elapsed_seconds'] = round(self.clock() - row['created'], 1)
        else:
            value['elapsed_seconds'] = row['seconds']
            value['finished'] = row['finished']
        value.pop('seconds')
        value['label'] = _label(row['workspace'], row['command'])
        if row['status'] == 'refused':
            value['error'] = value.pop('note')
        return value

    def brief(self, scope, run_id):
        """終わったことの知らせに使う分だけ。"""
        row = self.own(run_id, scope)
        value = {'execution_id': run_id, 'status': row['status'],
                 'label': _label(row['workspace'], row['command'])}
        if row['status'] == 'completed' and row['exit_code']:
            value['error'] = '終了コード %d' % row['exit_code']
        elif row['status'] == 'refused':
            value['error'] = row['note']
        return value

    def list(self, scope, limit=20, hidden=None):
        """新しい順。止めた対象の行は除く（§86）。"""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit must be an integer 1-100')
        with closing(self.db()) as c:
            rows = [dict(zip(_COLUMNS, row)) for row in c.execute(
                'SELECT %s FROM isolated_runs ORDER BY created DESC LIMIT 1000'
                % ','.join(_COLUMNS))]
        rows = [r for r in rows if scope.can_access(r['owner_id']) and not (
            hidden and hidden(['workspace:' + r['workspace']]))]
        return {'total': len(rows),
                'runs': [self._summary(r) for r in rows[:limit]]}

    def get(self, scope, run_id, offset=0, stream='stdout', chat=False):
        row = self.own(run_id, scope)
        if stream not in STREAMS:
            raise ValueError('stream は stdout か stderr で指定してください')
        if type(offset) is not int or offset < 0:
            raise ValueError('offset は0以上の整数で指定してください')
        value = self._summary(row)
        with self._lock:
            live = self._live.get(run_id)
            raw = {name: bytes(live['raw'][name]) for name in STREAMS} \
                if live and live['raw'] is not None else None
            result = live['value'] if live else None
        if raw is not None:
            value['status'] = 'running'
            value.update({name + '_tail': _tail(raw[name])
                          for name in STREAMS})
            value.update({name + '_bytes': len(raw[name])
                          for name in STREAMS})
            if live['cancel'].is_set():
                value['cancel_requested'] = True
            return value
        if result is None or result.get('error'):
            value['output_available'] = False
            return value
        # 終わった後は、短い実行と同じ項目に、続きの位置を足して返す。
        whole = result[stream]
        page = whole[offset:offset + PAGE_CHARS]
        while chat and len(json.dumps(page, ensure_ascii=False)) > CHAT_CHARS:
            page = page[:len(page) * 3 // 4]
        end = offset + len(page)
        value.update({key: item for key, item in result.items()
                      if key not in STREAMS and key != 'stdout_lines'})
        value.update(output_available=True, stream=stream, offset=offset,
                     total_chars=len(whole),
                     next_offset=end if end < len(whole) else None)
        value[stream] = page
        if stream == 'stdout' and 'stdout_lines' in result:
            value['stdout_lines'] = result['stdout_lines']
        if stream == 'stdout' and result['stderr']:
            value['stderr'] = result['stderr'][:1000 if chat else 2000]
        return value

    # --- 止める ---
    def cancel(self, scope, run_id, wait_seconds=12):
        """止めるよう伝え、終わった証拠が出るまで少し待つ。"""
        self.own(run_id, scope)
        with self._lock:
            live = self._live.get(run_id)
            running = bool(live) and live['status'] == 'running'
            if running:
                live['cancel'].set()
        if not running:
            return {**self.get(scope, run_id), 'cancelled': False}
        until = time.monotonic() + wait_seconds
        while live['status'] == 'running' and time.monotonic() < until:
            time.sleep(0.05)
        found = self._summary(self.own(run_id, scope))
        return {**found, 'cancelled': found['status'] == 'cancelled',
                'cancel_requested': True}

    def running(self, scope=None):
        """動いている数。scope を渡すと、その人が頼んだ分だけ。"""
        with self._lock:
            found = [k for k, r in self._live.items()
                     if r['status'] == 'running']
        return len(found) if scope is None else sum(
            self._row(key, scope) is not None for key in found)
