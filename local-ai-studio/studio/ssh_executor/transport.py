"""sshプロセスの実行手段（transport）。

役割: argv配列でsshを起動し、標準入出力をやり取りするだけの層。
シェルを経由しないことが安全上の要点。差し替え可能にしてあるのは
実SSHなしでテストするためであり、実行可否の判定はここでは行わない。
"""
import subprocess
import threading
from dataclasses import dataclass

@dataclass
class TransportResult:
    exit_code: int
    stdout: bytes = b''
    stderr: bytes = b''


class TransportTimeout(Exception):
    """The transport exceeded its deadline; the operation did not finish."""


class TransportError(Exception):
    """Connection-level failure (unreachable, reset, ssh not found, ...)."""


class SubprocessTransport:
    """Default transport: run ssh as an argv array, never through a shell."""

    def __init__(self):
        # cancel_checks が run_checks と並行して走るため、実行中プロセスは
        # 単一スロットではなく集合で保持する（上書きで見失わない）。
        self._procs = set()
        self._lock = threading.Lock()

    def __call__(self, argv, stdin_bytes, timeout):
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except OSError as e:
            raise TransportError('Could not start ssh: %s' % e)
        with self._lock:
            self._procs.add(proc)
        try:
            stdout, stderr = proc.communicate(input=stdin_bytes,
                                              timeout=timeout)
        except subprocess.TimeoutExpired:
            # タイムアウト時はsshプロセスを確実に終了させる。リモート側
            # 検査の停止は cancel_checks を別途呼ぶ（設計4.8）。
            proc.kill()
            stdout, stderr = proc.communicate()
            raise TransportTimeout('ssh timed out after %ss' % timeout)
        finally:
            with self._lock:
                self._procs.discard(proc)
        return TransportResult(proc.returncode, stdout, stderr)

    def cancel(self):
        with self._lock:
            procs = list(self._procs)
        cancelled = False
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                cancelled = True
        return cancelled
