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
"""
import argparse
import re
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

# ログファイル名の日付部分。保持期限の判定に使う。
_DATE_RE = re.compile(r'-(\d{4}-\d{2}-\d{2})\.log$')
DEFAULT_RETENTION_DAYS = 14


def now_stamp(moment=None):
    """ローカル日時を ISO 形式 (秒精度、UTCオフセット付き) で返す。"""
    return (moment or datetime.now().astimezone()).isoformat(timespec='seconds')


class DailyLog:
    """日次分割・追記専用のログ書き込み先。スレッドセーフ。"""

    def __init__(self, log_dir, name, retention_days=DEFAULT_RETENTION_DAYS):
        if retention_days < 1:
            raise ValueError('retention_days must be >= 1')
        self.log_dir = Path(log_dir)
        self.name = name
        self.retention_days = retention_days
        self._lock = threading.Lock()
        self._handle = None
        self._current_date = None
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

    def write(self, stream, line, moment=None):
        """1行を日時付きで追記する。日付が変わればファイルを切り替える。"""
        moment = moment or datetime.now().astimezone()
        with self._lock:
            if self._current_date != moment.date():
                if self._handle is not None:
                    self._handle.close()
                self._current_date = moment.date()
                # 追記モードで開く。前回起動分を上書きしない。
                self._handle = self.current_path.open('a', encoding='utf-8')
                self.prune(today=moment.date())
            self._handle.write(f'{now_stamp(moment)} [{stream}] {line}\n')
            self._handle.flush()

    def close(self):
        with self._lock:
            if self._handle is not None:
                self._handle.close()
                self._handle = None
                self._current_date = None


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


def run(log_dir, name, command, retention_days=DEFAULT_RETENTION_DAYS, cwd=None):
    """command を実行し、出力を日時付き日次ログへ記録して終了コードを返す。"""
    log = DailyLog(log_dir, name, retention_days)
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
               retention_days=args.retention_days, cwd=args.cwd)


if __name__ == '__main__':
    sys.exit(main())
