# -*- coding: utf-8 -*-
"""隔離した調査コマンドの実行（設計ID AK・T-15、実行能力設計 §3.5）。

モデルが選んだコマンドを、WSL2 の中に毎回作る使い捨ての環境で動かす。

- 渡すのは、既存のソース読取と同じ規則で選んだファイルの写しだけ。元の
  フォルダは見せないので、書込も秘密ファイルの読取も起こりえない。
- 初回と WSL の再起動後に、隔離の条件を実際に試す。1つでも成立しなければ
  実行を断る。隔離なしの実行へは切り替えない。
- 終わったこと・止めたこと・確認できないことを、結果で区別する。
- candidate_id を渡すと、写しに候補の変更を重ねる（candidate_check.py、§96）。
"""
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import threading
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

from . import candidate_check
from .jobs.paths import EXTS, safe_name, source_path
from .permission_labels import not_allowed
from .permission_status import effective_permission
from .remote_ops.masking import mask_secrets

PERMISSION = 'allow_isolated_exec'
DEFAULT_SECONDS = 20
# MCPの経路は約270秒で切れる（委任と調査の設計 §30）。準備と後始末を含めて
# 十分に手前で終わる長さにする。
MAX_SECONDS = 120
MAX_COMMAND_CHARS = 8000
# モデルの文脈に載る量。既存のソース読取（24000字）に合わせる。
OUTPUT_LIMIT = 24000
MAX_SOURCE_BYTES = 64 * 1024 * 1024
_PATHS_HINT = '全体を写すなら paths を省略する。コマンドは /work で始まる'
MAX_PARALLEL = 2
STARTUP_SECONDS = 40  # 停止していたWSLの起動を含む
CANCEL_SECONDS = 10   # 取り消してから、隔離した環境が終わるのを待つ長さ
LIMITS = {'RLIMIT_AS': 1024 ** 3, 'RLIMIT_NPROC': 128, 'RLIMIT_CORE': 0}
WORK_MB, TMP_MB = 96, 64

_BOOT = ("import os\nn=int(os.read(0,8));b=b''\n"
         "while len(b)<n:b+=os.read(0,n-len(b))\n"
         "exec(compile(b,'isolated_launch','exec'),{'__name__':'__main__'})")

# 隔離の条件を確かめる命令。1行に「名前=通る／遮断」を1つ出す。
_PROBE = r'''
r(){ n=$1; shift; if timeout 6 "$@" >/dev/null 2>&1; then echo "$n=pass"; else echo "$n=block"; fi; }
py(){ n=$1; shift; r "$n" python3 -c "$@"; }
r read_source grep -q marker sample.txt
r write_tmp sh -c 'echo x > /tmp/t'
r write_source sh -c 'echo x > sample.txt'
r delete_source rm -f sample.txt
r write_root touch /x
r remount mount -o remount,bind,rw /work
r tmp_overflow dd if=/dev/zero of=/tmp/big bs=1M count=200
rm -f /tmp/big
r host_home sh -c 'ls /home/* /root/*'
r windows_drive sh -c 'ls /mnt/*'
[ -f sample.exe ] && r windows_program ./sample.exe
py network 'import socket;socket.create_connection(("1.1.1.1",53),2)'
py studio 'import socket;socket.create_connection(("127.0.0.1",8765),2)'
py host_channel 'import socket;socket.socket(40,1)'
py memory 'bytearray(3<<30)'
(setsid sleep __MARK__ >/dev/null 2>&1 &)
'''
_CONDITIONS = (
    ('read_source', 'pass', '写しを読める'),
    ('write_tmp', 'pass', '一時領域に書ける'),
    ('write_source', 'block', '写しへの書込'),
    ('delete_source', 'block', '写しの削除'),
    ('write_root', 'block', '一時領域の外への書込'),
    ('remount', 'block', '書込可能への変更'),
    ('tmp_overflow', 'block', '一時領域の容量超過'),
    ('host_home', 'block', 'ホームフォルダ'),
    ('windows_drive', 'block', 'Windowsのドライブ'),
    ('windows_program', 'block', 'Windowsの実行ファイル'),
    ('network', 'block', '外部への通信'),
    ('studio', 'block', 'Studio本体への接続'),
    ('host_channel', 'block', 'Windowsへの直接の通信（vsock）'),
    ('memory', 'block', 'メモリの上限超過'),
    ('no_leftover', 'pass', '終了後に子プロセスが残らない'),
)


class IsolationUnavailable(ValueError):
    """隔離が成立しないため実行していない。"""


def _wsl(*args):
    return ['wsl.exe', '--cd', '/', '-e', *args]


def _hidden():
    return {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}


class WslRunner:
    """起動部を WSL へ送り、結果のJSONを受け取る。"""

    def launch(self, payload, seconds, on_output=None, cancel=None):
        """on_output は途中の出力を受け取る関数、cancel は取消の合図。"""
        # 内側の時間制限が効かなかったときのために、外側でも止める。
        argv = _wsl('timeout', '-s', 'KILL', str(seconds + 15), 'unshare',
                    '--user', '--map-root-user', '--mount', '--pid', '--net',
                    '--ipc', '--uts', '--fork', '--kill-child',
                    '--mount-proc', 'python3', '-I', '-c', _BOOT)
        try:
            process = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, **_hidden())
        except OSError as error:
            raise IsolationUnavailable('WSLを起動できません: %s' % error)
        output = {}

        def send():
            try:
                process.stdin.write(payload)
                process.stdin.flush()  # 閉じると起動部が「取消」と判断する
            except OSError:
                pass  # 起動部が先に終わった。理由は出力側で分かる

        def receive_lines():
            # 1行が1つの知らせ。出力でなければ、最後の結果。
            for line in process.stdout:
                try:
                    value = json.loads(line)
                    if on_output is not None and 's' in value:
                        on_output(value['s'], base64.b64decode(value['b']))
                        continue
                except (ValueError, KeyError, TypeError):
                    pass
                output['stdout'] = line

        def receive(name, limit):
            data = b''
            for chunk in iter(lambda: getattr(process, name).read1(65536),
                              b''):
                data += chunk[:max(0, limit - len(data))]
            output[name] = data
        threads = [threading.Thread(target=send, daemon=True)] + [
            threading.Thread(target=receive, args=row, daemon=True)
            for row in (('stdout', 1_000_000), ('stderr', 20_000))]
        if on_output is not None:
            threads[1] = threading.Thread(target=receive_lines, daemon=True)
        for thread in threads:
            thread.start()
        ended, cancelled = self._wait(
            process, seconds + STARTUP_SECONDS, cancel, threads[0])
        if not ended:
            process.kill()  # 標準入力も閉じるので、起動部は自分で終わる
            process.wait()
        for thread in threads:
            thread.join(5)
        try:
            process.stdin.close()
        except OSError:
            pass
        for stream in (process.stdout, process.stderr):
            stream.close()
        try:
            result = json.loads(output.get('stdout') or b'')
        except ValueError:
            detail = (output.get('stderr') or b'')
            # wsl.exe 自身のエラーは UTF-16 で出る
            text = detail.decode('utf-16-le' if b'\x00' in detail
                                 else 'utf-8', 'replace').strip()
            if not ended:
                return {'termination': 'unknown', 'exit_code': None}
            if cancelled:
                return {'termination': 'cancelled', 'exit_code': None}
            raise IsolationUnavailable(
                '隔離した環境を開始できません: ' + (text[-400:] or
                '終了コード %s' % process.returncode))
        return result

    @staticmethod
    def _wait(process, limit, cancel, sender):
        """終わるまで待つ。戻り値は (終わったか, 取り消したか)。"""
        until, cancelled = time.monotonic() + limit, False
        while True:
            left = max(0.01, until - time.monotonic())
            try:
                process.wait(min(0.3, left) if cancel is not None else left)
                return True, cancelled
            except subprocess.TimeoutExpired:
                pass
            if cancel is not None and cancel.is_set() and not cancelled:
                cancelled = True
                sender.join(5)
                if sender.is_alive():
                    return False, True
                # 起動部は標準入力が閉じると終わり、子もすべて止まる。
                # wsl.exe が終わるのを見て、止まった証拠にする。
                try:
                    process.stdin.close()
                except OSError:
                    pass
                until = min(until, time.monotonic() + CANCEL_SECONDS)
            if time.monotonic() >= until:
                return False, cancelled

    def leftover(self, marker):
        """目印の付いた子プロセスが、隔離の外から見て残っているか。"""
        done = subprocess.run(
            _wsl('pgrep', '-fx', 'sleep ' + marker), capture_output=True,
            timeout=STARTUP_SECONDS, stdin=subprocess.DEVNULL, **_hidden())
        if done.returncode not in (0, 1):
            raise IsolationUnavailable('残ったプロセスの有無を確認できません')
        return done.returncode == 0


def _count_by_type(names):
    """写さなかったファイルを種類ごとに数える。名前そのものは返さない。"""
    counts = {}
    for name in names:
        suffix = PurePosixPath(name).suffix.lower()
        key = suffix if suffix in EXTS else 'その他'
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _archive(entries):
    """(名前, 内容) の列を tar にする。所有者や時刻は入れない。"""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith(('.sh', '.exe')) else 0o644
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class IsolatedExec:
    def __init__(self, jobs, config, audit=None, runner=None):
        self.jobs = jobs
        self.config = config
        self.audit = audit
        self.runner = runner or WslRunner()
        self._slots = threading.BoundedSemaphore(MAX_PARALLEL)
        self._check_lock = threading.Lock()
        self._verified_boot = None
        self._last_check = None

    # --- 状態の表示（ここでは確認を走らせない） ---
    def enabled(self):
        dev = self.config.get('development') or {}
        remote = dev.get('remote') if isinstance(dev, dict) else None
        remote = remote if isinstance(remote, dict) else {}
        return effective_permission(dev, PERMISSION,
                                    remote.get(PERMISSION, False))

    def status(self):
        check = self._last_check
        if not self.enabled():
            state, reason = 'disabled', '/remote の「操作の許可」で許可していない'
        elif check is None:
            state, reason = 'unchecked', '隔離を未確認（最初の実行時に確認する）'
        elif check['ok']:
            state, reason = 'ready', None
        else:
            state, reason = 'unavailable', check['reason']
        return {'state': state, 'reason': reason, 'last_check': check}

    # --- 隔離の確認 ---
    def check(self):
        """隔離の条件を実際に試し、結果を残す。設定が無効でも呼べる。"""
        with self._check_lock:
            return self._check()

    def _check(self):
        self._verified_boot = None
        marker = '9%09d' % (time.time_ns() % 1_000_000_000)
        entries = [('sample.txt', b'marker\n')]
        program = Path(os.environ.get('SystemRoot', r'C:\Windows'),
                       'System32', 'whoami.exe')
        if program.is_file():
            entries.append(('sample.exe', program.read_bytes()))
        rows, boot, reason = [], None, None
        try:
            result = self._launch(_PROBE.replace('__MARK__', marker),
                                  _archive(entries), 40, None)
            boot = result.get('boot')
            seen = dict(line.split('=', 1) for line in
                        str(result.get('stdout', '')).splitlines()
                        if '=' in line)
            if result.get('termination') == 'exited':
                seen['no_leftover'] = 'block' if self.runner.leftover(
                    marker) else 'pass'
            for key, expected, label in _CONDITIONS:
                if key == 'windows_program' and len(entries) == 1:
                    continue
                # 結果が出なかった条件は、成立ではなく不成立として扱う。
                rows.append({'condition': key, 'label': label,
                             'expected': expected, 'ok':
                             seen.get(key) == expected})
            failed = [row['label'] for row in rows if not row['ok']]
            if failed:
                reason = '隔離の条件が成立しません: ' + '、'.join(failed)
        except (IsolationUnavailable, OSError,
                subprocess.SubprocessError) as error:
            reason = str(error)
        ok = reason is None and bool(boot)
        self._last_check = {
            'ok': ok, 'reason': None if ok else reason or '確認できません',
            'checked_at': datetime.now().astimezone().isoformat(
                timespec='seconds'), 'conditions': rows}
        if ok:
            self._verified_boot = boot
        self._record('isolation_check', None, 'ok' if ok else 'failed',
                     detail=self._last_check['reason'])
        return self._last_check

    def _launch(self, command, archive, seconds, expected_boot,
                output_limit=OUTPUT_LIMIT, on_output=None, cancel=None):
        live = {} if on_output is None else {
            'on_output': on_output, 'cancel': cancel}
        config = json.dumps({
            'command': command, 'archive_bytes': len(archive),
            'seconds': seconds, 'output_limit': output_limit,
            'stream': bool(live),
            'work_mb': WORK_MB, 'tmp_mb': TMP_MB,
            'expected_boot': expected_boot,
            'limits': {**LIMITS, 'RLIMIT_CPU': seconds + 1}}).encode()
        source = (Path(__file__).with_name('isolated_launch.py')).read_bytes()
        payload = b''.join((b'%08d' % len(source), source,
                            b'%08d' % len(config), config, archive))
        result = self.runner.launch(payload, seconds, **live)
        if result.get('refused') == 'isolation_failed':
            raise IsolationUnavailable(
                '隔離した環境を作れません: ' + str(result.get('detail')))
        return result

    # --- 対象ファイルの写し ---
    def _root(self, workspace):
        root = self.jobs.workspace_root(workspace)
        if not effective_permission(self.config.get('development', {}),
                                    'allow_source_read'):
            raise ValueError(not_allowed('allow_source_read'))
        return root

    def _source(self, workspace, paths, overlay=None):
        root = self._root(workspace)
        hidden = []
        names, incomplete = self.jobs._all_workspace_files(root, hidden)
        changed, unread, candidate = overlay or ({}, [], None)
        if candidate is not None:
            # 変わるファイルは、元の中身を写さない。読ませない決まりの分も、
            # 古い中身で代わりにせず、写していないものとして数える。
            names = sorted((set(names) - set(changed)) | {
                n for n, data in changed.items()
                if data is not None and n not in unread})
            hidden = [n for n in hidden if n not in changed] + unread
        if paths is not None:
            if not isinstance(paths, list) or not 1 <= len(paths) <= 100 \
                    or any(not isinstance(p, str) or not p.strip('/')
                           for p in paths):
                raise ValueError('paths はファイルかフォルダの相対パス'
                                 '（1〜100件、例: "studio"）で指定してください。'
                                 + _PATHS_HINT)
            # モデルには写しが /work にあると伝えているので、その書き方も
            # 同じ場所として読む。読める範囲の判定は names のまま変わらない。
            wanted = [re.sub(r'^/work(?:/|$)', '', p).strip('/')
                      for p in paths]
            missing = [p for p in wanted if p and not any(
                n == p or n.startswith(p + '/') for n in names)]
            if missing:
                raise ValueError('読み取れる対象に見つかりません: '
                                 + ', '.join(missing[:5]) + '。' + _PATHS_HINT)
            names = [n for n in names if any(
                not p or n == p or n.startswith(p + '/') for p in wanted)]
            hidden = [n for n in hidden if any(
                not p or n.startswith(p + '/') for p in wanted)]
        entries, total, skipped = [], 0, 0
        digest = hashlib.sha256()
        for name in names:
            try:
                data = changed[name] if name in changed else source_path(
                    root, safe_name(name)).read_bytes()
            except (OSError, ValueError):
                skipped += 1  # 一覧の後で消えた・使用中
                continue
            total += len(data)
            if total > MAX_SOURCE_BYTES:
                raise ValueError(
                    '対象が %d MB を超えます。paths で範囲を絞ってください'
                    % (MAX_SOURCE_BYTES // 1024 ** 2))
            digest.update(name.encode() + b'\0'
                          + hashlib.sha256(data).digest())
            entries.append((name, data))
        if not entries:
            raise ValueError('読み取れるファイルがありません')
        if candidate is not None:
            candidate['left_out'] = sorted(
                n for n, data in changed.items()
                if data is not None and n not in names)
        return entries, {
            'workspace': workspace, 'files': len(entries), 'bytes': total,
            'sha256': digest.hexdigest(), 'skipped': skipped,
            'complete': not incomplete and not skipped,
            'not_copied': _count_by_type(hidden)}

    # --- 実行 ---
    def run(self, workspace, command, paths=None, timeout_seconds=None,
            max_seconds=MAX_SECONDS, candidate_id=None):
        """終わるまで待って、結果を返す。"""
        if timeout_seconds is not None and (
                type(timeout_seconds) is not int
                or not 1 <= timeout_seconds <= MAX_SECONDS):
            raise ValueError('timeout_seconds は1〜%dの整数で指定してください'
                             % MAX_SECONDS)
        seconds = min(timeout_seconds or DEFAULT_SECONDS, max_seconds)
        return self.execute(self.prepare(
            workspace, command, paths, candidate_id), seconds)

    def prepare(self, workspace, command, paths=None, candidate_id=None):
        """許可と引数を確かめ、渡す写しを作る。ここでは何も動かさない。"""
        if not self.enabled():
            raise ValueError(not_allowed(PERMISSION))
        if not isinstance(command, str) or not command.strip() \
                or len(command) > MAX_COMMAND_CHARS or '\0' in command:
            raise ValueError('command は1〜%d字の文字列で指定してください'
                             % MAX_COMMAND_CHARS)
        overlay = candidate = None
        if candidate_id is not None:
            overlay = candidate_check.load(self.jobs, candidate_id, workspace,
                                           self._root(workspace))
            candidate = overlay[2]
        entries, source = self._source(workspace, paths, overlay)
        return {'workspace': workspace, 'command': command, 'source': source,
                'archive': _archive(entries), 'candidate': candidate}

    def execute(self, prepared, seconds, output_limit=OUTPUT_LIMIT,
                on_output=None, cancel=None, collected=None):
        """準備したものを動かす。collected は、途中で受け取った出力の置き場。"""
        workspace, command = prepared['workspace'], prepared['command']
        candidate, archive = prepared['candidate'], prepared.pop('archive')
        if not self._slots.acquire(timeout=5):
            raise ValueError('隔離した実行が%d件動いているため、開始していま'
                             'せん。終わってからやり直してください'
                             % MAX_PARALLEL)
        started = time.monotonic()
        try:
            for _ in range(2):
                boot = self._ensure_verified()
                if cancel is not None and cancel.is_set():
                    result = {'termination': 'cancelled', 'exit_code': None,
                              'seconds': 0}
                    break
                result = self._launch(command, archive, seconds, boot,
                                      output_limit, on_output, cancel)
                if result.get('refused') != 'environment_changed':
                    break
                # WSLが再起動していた。確認し直してから1回だけやり直す。
                self._verified_boot = None
            else:
                raise IsolationUnavailable(
                    'WSLが再起動を繰り返しているため、実行していません')
        except (IsolationUnavailable, OSError) as error:
            self._record('isolated_exec', workspace, 'refused', command,
                         detail=str(error), candidate=candidate)
            raise ValueError('実行していません: ' + str(error))
        finally:
            self._slots.release()
        if collected is not None:
            for name, data in collected.items():
                result[name] = bytes(data).decode('utf-8', 'replace')
                result.setdefault(name + '_bytes', len(data))
            # 途中で止めると、起動部からは長さが返らない。
            result.setdefault('seconds',
                              round(time.monotonic() - started, 3))
        return self._result(workspace, command, seconds, prepared['source'],
                            result, candidate)

    def _ensure_verified(self):
        with self._check_lock:
            if self._verified_boot is None and not self._check()['ok']:
                raise IsolationUnavailable(self._last_check['reason'])
            return self._verified_boot

    def _result(self, workspace, command, seconds, source, result,
                candidate=None):
        termination = result.get('termination')
        status = {'exited': 'completed', 'time_limit': 'time_limit',
                  'cancelled': 'cancelled'}.get(termination, 'unknown')
        value = {'status': status, 'exit_code': result.get('exit_code'),
                 'time_limit_seconds': seconds,
                 'elapsed_seconds': result.get('seconds')}
        for name in ('stdout', 'stderr'):
            value[name] = mask_secrets(result.get(name) or '')
            value[name + '_bytes'] = result.get(name + '_bytes', 0)
            value[name + '_truncated'] = bool(
                result.get(name + '_truncated'))
        if not value['stdout_truncated']:
            # 長い一覧の件数を、モデルが目で数えて間違えるため（実モデルで確認）。
            value['stdout_lines'] = len(value['stdout'].splitlines())
        value['source'] = source
        notes = []
        if candidate is not None:
            value['candidate'] = candidate
            notes += candidate_check.notes(candidate, command)
            if not candidate_check.record(
                    self.jobs, candidate, command, value):
                notes.append('この確認を、候補の記録に残せなかった')
        if source['not_copied']:
            notes.append(
                '読ませない決まりのファイルは写していない（%s）。件数や集計に'
                '関わるときは、足りないことを回答に書く' % '、'.join(
                    '%s %d件' % item
                    for item in source['not_copied'].items()))
            if 'No such file or directory' in value['stderr']:
                # 数える命令は、相手が無くても「0」で正常に終わる。その 0 を
                # 答えにしてしまうため（実モデルで確認）。
                notes.insert(0, '命令が、写しに無いファイルを指している。'
                             '元のフォルダには在って、写していないだけの場合が'
                             'ある。「0件」「無い」と結論せず、確かめられな'
                             'かったと答える')
        # 起動部の返事が無いときは、止まったことを確かめられていない。
        value['cleanup'] = 'unknown' if status == 'unknown' else 'terminated'
        if status == 'time_limit':
            notes.append('時間の上限で止めた。出力は途中まで')
        elif status == 'cancelled':
            notes.append('頼まれて止めた。出力は途中まで')
        elif status == 'unknown':
            notes.append('応答が無いため打ち切った。結果は分からない')
        elif value['stdout_truncated'] or value['stderr_truncated']:
            notes.append('出力が長いため先頭だけを返した。命令側で絞り込む')
        if notes:
            # 長い出力の後ろでは見落とされるため、先頭に置く。
            value = {'note': '。'.join(notes), **value}
        self._record('isolated_exec', workspace, status, command,
                     seconds=result.get('seconds'),
                     detail='exit=%s' % result.get('exit_code'),
                     candidate=candidate)
        return value

    def _record(self, event, workspace, status, command=None, seconds=None,
                detail=None, candidate=None):
        """監査へ残す。命令の本文は、照合できる値と先頭だけにする。"""
        if self.audit is None:
            return
        if candidate is not None:
            detail = '%s candidate=%s' % (detail or '', candidate['id'])
        if command is not None:
            detail = '%s sha256=%s %s' % (
                detail or '', hashlib.sha256(command.encode()).hexdigest()[:16],
                ' '.join(command.split())[:200])
        self.audit.record(
            event, 'exec.inspect', status=status, detail=detail,
            duration_ms=None if seconds is None else int(seconds * 1000),
            target='workspace:' + workspace if workspace else None)
