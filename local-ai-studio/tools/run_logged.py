"""子プロセスの出力を日時付きで日次ログファイルへ追記するラッパー。

使い方:
    python run_logged.py --log-dir <dir> --name studio [--retention-days 14]
        [--cwd <dir>] -- <command> [args...]

設計理由:
- uvicorn / Ollama / MCPゲートウェイの素の出力には日付が無い行が混ざる
  (uvicornのアクセスログ等) ため、全行にローカル日時を前置して追える
  ようにする。既に日時を含む行にも付くが、形式が揃う方を優先する。
- ファイルは ``<name>-YYYY-MM-DD.log`` の日次分割で、追記のみ。
  起動のたびに上書きして前回ログを消すことはしない。
- 保持日数を過ぎた同名ログは起動時と日付切替時に削除する。
- stdout / stderr は1ファイルにまとめ、[stdout] / [stderr] で区別する。
  障害時に時系列を1本で追えるため。
- 開始・終了マーカー (終了コード含む) も同じ形式で記録する。
- 秘密らしき文字列 (Authorization / Bearer / token=... / 既知の鍵形状 /
  --api-key の次引数等) は書く前に伏せる。アクセスログのクエリに
  トークンが混ざっても平文で残さないための最終防衛線で、完全な
  秘密検出ではない。ジョブIDやSHA等の識別子は壊さない。
- 1行の長さと1ファイルのサイズにも上限を置く。暴走した子プロセスが
  1日でディスクを埋めないよう、上限超えは切断マーカー付きで切り、
  サイズ上限では ``<name>-YYYY-MM-DD.N.log`` へ退避して新規に始める。
"""
import argparse
import re
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

# ログファイル名の日付部分。保持期限の判定に使う。
# サイズ退避分 (<name>-YYYY-MM-DD.N.log) も同じ保持期限で掃除する。
_DATE_RE = re.compile(r'-(\d{4}-\d{2}-\d{2})(?:\.\d+)?\.log$')
DEFAULT_RETENTION_DAYS = 14
# 1行・1ファイルの上限。日次分割だけでは暴走出力を止められないため。
MAX_LINE_CHARS = 8000
DEFAULT_MAX_BYTES = 20 * 1024 * 1024

# --- 秘密マスク ------------------------------------------------------------
# studio/remote_ops/masking.py と同系統のパターンだが、本スクリプトは
# 単体で起動されるため studio パッケージに依存せずここに持つ。
# 値の終端は空白・&・引用符で切り、URLクエリの後続パラメータや
# アクセスログの残りを巻き込まない。既知形状は十分な長さのものだけ伏せ、
# ジョブID・コミットSHA等の識別子は壊さない。
_SECRET_PATTERNS = [
    (re.compile(r'(?i)\b(authorization\s*[:=]\s*)(?:bearer|basic|token)\s+\S+'),
     r'\1<redacted>'),
    (re.compile(r'(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}'), 'Bearer <redacted>'),
    # --api-key VALUE / --auth-token=VALUE のようなCLI引数
    (re.compile(r'(?i)(--[\w-]*(?:api[-_]?key|access[-_]?token|auth[-_]?token|'
                r'token|secret|password|passwd|credential)[\w-]*(?:=|\s+))\S+'),
     r'\1<redacted>'),
    # key=value / key: value (URLクエリ ?token=...&next=... を含む)
    (re.compile(r'(?i)\b(api[-_]?key|access[-_]?token|auth[-_]?token|token|secret|'
                r'password|passwd|credential|private[-_]?key)\b(\s*[:=]\s*)'
                r'("[^"]*"|[^\s&"]+)'),
     r'\1\2<redacted>'),
    # 既知の鍵形状
    (re.compile(r'\bsk-[A-Za-z0-9_-]{16,}\b'), '<redacted>'),
    (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'), '<redacted>'),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), '<redacted>'),
    (re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b'), '<redacted>'),
]


def mask_secrets(text):
    """秘密らしき文字列を伏せる。完全な検出ではなく最終防衛線。"""
    out = str(text)
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def now_stamp(moment=None):
    """ローカル日時を ISO 形式 (秒精度、UTCオフセット付き) で返す。"""
    return (moment or datetime.now().astimezone()).isoformat(timespec='seconds')


class DailyLog:
    """日次分割・追記専用のログ書き込み先。スレッドセーフ。"""

    def __init__(self, log_dir, name, retention_days=DEFAULT_RETENTION_DAYS,
                 max_bytes=DEFAULT_MAX_BYTES, max_line_chars=MAX_LINE_CHARS):
        if retention_days < 1:
            raise ValueError('retention_days must be >= 1')
        if max_bytes < 1:
            raise ValueError('max_bytes must be >= 1')
        if max_line_chars < 1:
            raise ValueError('max_line_chars must be >= 1')
        self.log_dir = Path(log_dir)
        self.name = name
        self.retention_days = retention_days
        self.max_bytes = max_bytes
        self.max_line_chars = max_line_chars
        self._lock = threading.Lock()
        self._handle = None
        self._current_date = None
        self._size = 0  # 現在ファイルのバイト数。書込ごとのstatを避ける。
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.prune()

    def path_for(self, day):
        return self.log_dir / f'{self.name}-{day.isoformat()}.log'

    @property
    def current_path(self):
        return self.path_for(self._current_date or date.today())

    def prune(self, today=None):
        """保持日数を過ぎた同名の日次ログを削除する。

        日付が読めないファイル (旧形式の studio.log 等) は勝手に消さない。
        """
        today = today or date.today()
        cutoff = today - timedelta(days=self.retention_days - 1)
        for path in self.log_dir.glob(f'{self.name}-*.log'):
            match = _DATE_RE.search(path.name)
            if not match:
                continue
            try:
                file_day = date.fromisoformat(match.group(1))
            except ValueError:
                continue
            if file_day < cutoff:
                try:
                    path.unlink()
                except OSError:
                    pass  # 使用中などで消せなくても起動は止めない

    def _open(self, day):
        """当日のファイルを追記モードで開く。前回起動分を上書きしない。"""
        if self._handle is not None:
            self._handle.close()
        self._current_date = day
        self._handle = self.current_path.open('a', encoding='utf-8')
        try:
            self._size = self.current_path.stat().st_size
        except OSError:
            self._size = 0

    def _rotate(self, day):
        """サイズ上限に達した当日分を .N.log へ退避して新規に始める。

        Windowsでは開いたままのファイルはrenameできないため、先に
        ハンドルを閉じる。退避に失敗してもログ自体は止めず、追記を
        続けて次回上限で再試行する (記録を失う方が悪いため)。
        """
        if self._handle is not None:
            self._handle.close()
            self._handle = None
        source = self.path_for(day)
        number = 1
        while (self.log_dir
               / f'{self.name}-{day.isoformat()}.{number}.log').exists():
            number += 1
        target = self.log_dir / f'{self.name}-{day.isoformat()}.{number}.log'
        try:
            source.rename(target)
        except OSError:
            self._open(day)
            self._size = 0  # 次の上限到達まで再試行しない
            return
        self._open(day)
        self.prune(today=day)

    def write(self, stream, line, moment=None):
        """1行を日時付きで追記する。日付が変わればファイルを切り替える。

        書く前に秘密を伏せ、長すぎる行は切断マーカー付きで切る。
        """
        moment = moment or datetime.now().astimezone()
        line = mask_secrets(line)
        if len(line) > self.max_line_chars:
            omitted = len(line) - self.max_line_chars
            line = line[:self.max_line_chars] + f'…<truncated {omitted} chars>'
        text = f'{now_stamp(moment)} [{stream}] {line}\n'
        size = len(text.encode('utf-8'))
        with self._lock:
            if self._current_date != moment.date():
                self._open(moment.date())
                self.prune(today=moment.date())
            elif self._size > 0 and self._size + size > self.max_bytes:
                self._rotate(moment.date())
            self._handle.write(text)
            self._handle.flush()
            self._size += size

    def close(self):
        with self._lock:
            if self._handle is not None:
                self._handle.close()
                self._handle = None
                self._current_date = None
                self._size = 0


def _pump(stream, tag, log):
    """子プロセスの出力を1行ずつ日時付きでログへ流す。"""
    try:
        for raw in iter(stream.readline, b''):
            line = raw.decode('utf-8', errors='replace').rstrip('\r\n')
            log.write(tag, line)
    except (OSError, ValueError):
        pass  # 子プロセス終了時の読み取りエラーは正常終了として扱う
    finally:
        try:
            stream.close()
        except OSError:
            pass


def run(log_dir, name, command, retention_days=DEFAULT_RETENTION_DAYS, cwd=None,
        max_bytes=DEFAULT_MAX_BYTES, max_line_chars=MAX_LINE_CHARS):
    """command を実行し、出力を日時付き日次ログへ記録して終了コードを返す。"""
    log = DailyLog(log_dir, name, retention_days,
                   max_bytes=max_bytes, max_line_chars=max_line_chars)
    log.write('wrapper', f'開始: {" ".join(command)}')
    try:
        process = subprocess.Popen(
            command, cwd=cwd,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        # 起動失敗もログに残す。画面が非表示でも後から追えるように。
        log.write('wrapper', f'起動失敗: {exc}')
        log.close()
        return 1
    threads = [
        threading.Thread(target=_pump, args=(process.stdout, 'stdout', log),
                         daemon=True),
        threading.Thread(target=_pump, args=(process.stderr, 'stderr', log),
                         daemon=True),
    ]
    for thread in threads:
        thread.start()
    try:
        return_code = process.wait()
    except KeyboardInterrupt:
        process.terminate()
        return_code = process.wait()
    for thread in threads:
        thread.join(timeout=5)
    log.write('wrapper', f'終了: exit code {return_code}')
    log.close()
    return return_code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log-dir', required=True)
    parser.add_argument('--name', required=True,
                        help='ログ名。ファイルは <name>-YYYY-MM-DD.log')
    parser.add_argument('--retention-days', type=int,
                        default=DEFAULT_RETENTION_DAYS)
    parser.add_argument('--max-bytes', type=int, default=DEFAULT_MAX_BYTES,
                        help='1ファイルのサイズ上限。超えたら .N.log へ退避')
    parser.add_argument('--max-line-chars', type=int, default=MAX_LINE_CHARS,
                        help='1行の文字数上限。超えたら切断マーカー付きで切る')
    parser.add_argument('--cwd', default=None)
    parser.add_argument('command', nargs=argparse.REMAINDER,
                        help='-- の後に実行コマンド')
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('実行コマンドが指定されていない')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', args.name):
        parser.error('--name は英数字・ハイフン・アンダースコアのみ')
    return run(args.log_dir, args.name, command,
               retention_days=args.retention_days, cwd=args.cwd,
               max_bytes=args.max_bytes, max_line_chars=args.max_line_chars)


if __name__ == '__main__':
    sys.exit(main())
