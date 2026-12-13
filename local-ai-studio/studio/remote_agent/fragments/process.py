"""対象PC側エージェント断片: 子プロセス実行とPID確認の基盤。

役割:
- argv配列のみ・シェル解釈なしの実行（run_argv）と、認証情報を
  子プロセスへ渡さない環境（clean_env）を提供する。gitの対話
  プロンプトも無効化し、認証待ちでハングさせない。
- PIDの生存確認と開始時刻の照合（pid_alive / proc_start_time /
  pid_matches）は、検査プロセスの停止時に「別プロセスを誤って
  殺さない」ための基盤である。PID再利用を検出できるよう、生存
  だけでなく記録時の開始時刻との一致を見る。ゾンビは死んだもの
  として扱う。

注意: 単体実行用ではない。script.py が固定順序で連結する。
"""

PROCESS = r'''def clean_env():
    # 認証情報を子プロセスへ渡さない。gitの対話プロンプトも無効化する。
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME",
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
            "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMDRIVE")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def run_argv(argv, cwd=None, timeout=60):
    # argv配列のみ・シェル解釈なし。固定操作の土台。
    try:
        proc = subprocess.run(argv, cwd=str(cwd) if cwd else None,
                              capture_output=True, timeout=timeout,
                              env=clean_env())
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        err = (e.stderr or b"").decode("utf-8", "replace")
        return None, out, err + "\n<timeout>"
    return (proc.returncode, proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"))


def pid_alive(pid):
    # プロセス存在確認。権限エラーは「存在する」とみなす（安全側）。
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        # Windowsにはシグナル0の生存確認が無いため、プロセスハンドルで見る。
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True  # 確認できない場合は生存扱い（安全側）
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # ゾンビは既に死んでいる（親の回収待ち）。生存扱いにしない。
    try:
        raw = Path("/proc/%d/stat" % pid).read_bytes()
        state = raw[raw.rindex(b")") + 2:].split()[0]
        if state == b"Z":
            return False
    except (OSError, ValueError, IndexError):
        pass
    return True


def proc_start_time(pid):
    # /proc の開始時刻（PID再利用の検出用）。読めなければ None。
    try:
        raw = Path("/proc/%d/stat" % pid).read_bytes()
    except OSError:
        return None
    try:
        # comm は括弧内に空白を含みうるため、最後の ")" 以降で数える。
        fields = raw[raw.rindex(b")") + 2:].split()
        return int(fields[19])  # starttime は全体の22番目フィールド
    except (ValueError, IndexError):
        return None


def pid_matches(pid, start_time):
    # 生存し、かつ記録時の開始時刻と一致する（別プロセスへの誤爆防止）。
    if not pid_alive(pid):
        return False
    if start_time is None:
        return True
    current = proc_start_time(pid)
    return current is None or current == start_time


'''
