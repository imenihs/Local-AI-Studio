"""対象PC側エージェント断片: 検査プロファイル検証と排他・停止制御。

役割:
- テストプロファイルは設定側の固定argv列のみを受け付け、ジョブは
  名前しか選べない。シェルやworktree外の実行ファイルは拒否する。
- 同一jobの検査二重実行をO_EXCLロックファイルで拒否し、所有
  プロセスが消えたロックだけをstaleとして掃除する。掃除の競合で
  他者の新しいロックを消さないよう、同一ファイルであることを
  確認してから消す。
- 検査プロセスの停止はSIGTERM→猶予→SIGKILLと上げ、実際に消えた
  かを確認して返す。TERM無視でも無限に待たず、消滅を確認できて
  いないのに成功とは言わない。PID再利用時は別プロセスを殺さない。

注意: Agentのメソッドとして連結される断片であり、単体実行用
ではない。script.py が固定順序で連結する。
"""

CHECK_CONTROL = r'''    def _validate_profile(self, name, dest):
        # プロファイルは設定側の固定argv列のみ。ジョブは名前しか選べない。
        profile = self.profiles.get(name)
        if not isinstance(profile, dict):
            raise Refused("Test profile not configured: " + str(name))
        commands = profile.get("commands")
        if not isinstance(commands, list) or not 1 <= len(commands) <= 10:
            raise Refused("Test profile needs 1-10 fixed commands")
        timeout = profile.get("timeout_seconds", 180)
        if type(timeout) is not int or not 10 <= timeout <= 1800:
            raise Refused("Invalid profile timeout_seconds")
        checked = []
        for argv in commands:
            if (not isinstance(argv, list) or not 1 <= len(argv) <= 20
                    or any(not isinstance(a, str) or not a or len(a) > 500
                           or "\x00" in a or "\n" in a for a in argv)):
                raise Refused("Profile commands must be argv lists")
            exe = argv[0].replace("\\", "/")
            if Path(exe).name.lower() in SHELLS:
                raise Refused("Shell interpreters are not allowed in profiles")
            if exe.startswith("/") or ":" in exe.split("/")[0] or ".." in Path(exe).parts:
                raise Refused("Executable must be a plain name or worktree-relative")
            if "/" in exe:
                resolved = resolve_within(dest, exe)
                if not resolved.is_file():
                    raise Refused("Profile executable not in worktree: " + argv[0],
                                  "remote_error")
                argv = [str(resolved), *argv[1:]]
            checked.append(list(argv))
        return checked, timeout

    # --- 検査の排他・停止 ---------------------------------------------------
    def _pid_file(self, job_id):
        return self.worktree_root / (".las-check-" + job_id + ".json")

    def _lock_file(self, job_id):
        return self.worktree_root / (".las-check-" + job_id + ".lock")

    @staticmethod
    def _read_json_file(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return None
        return data if isinstance(data, dict) else None

    def _lock_is_stale(self, lock_file):
        # 所有プロセスが消えた（またはPID再利用）ロックは stale。
        info = self._read_json_file(lock_file)
        pid = info.get("pid") if info else None
        if isinstance(pid, int) and pid > 0:
            return not pid_matches(pid, info.get("start_time"))
        try:
            age = time.time() - lock_file.stat().st_mtime
        except OSError:
            return True
        # 壊れたロックは書込途中かもしれないため、古いものだけ掃除する。
        return age > LOCK_STALE_SECONDS

    def _acquire_check_lock(self, job_id):
        # 同一jobの run_checks 二重実行を O_EXCL ロックファイルで拒否する。
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        lock_file = self._lock_file(job_id)
        payload = json.dumps({"pid": os.getpid(),
                              "start_time": proc_start_time(os.getpid()),
                              "started": time.time()})
        for _ in range(3):
            try:
                fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                             0o600)
            except FileExistsError:
                try:
                    before = lock_file.stat()
                except OSError:
                    continue
                if not self._lock_is_stale(lock_file):
                    raise Refused("Checks already running for this job_id")
                # stale 掃除の競合で他者の新しいロックを消さないよう、
                # 同一ファイル（inode・更新時刻）であることを確認する。
                try:
                    after = lock_file.stat()
                    if (after.st_ino, after.st_mtime_ns) == \
                            (before.st_ino, before.st_mtime_ns):
                        lock_file.unlink()
                except OSError:
                    pass
                continue
            except OSError as e:
                raise Refused("Could not create check lock: %s" % e,
                              "remote_error")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
            except OSError as e:
                lock_file.unlink(missing_ok=True)
                raise Refused("Could not write check lock: %s" % e,
                              "remote_error")
            return lock_file
        raise Refused("Checks already running for this job_id")

    def _release_check_lock(self, lock_file):
        info = self._read_json_file(lock_file)
        if info is None or info.get("pid") == os.getpid():
            lock_file.unlink(missing_ok=True)

    def _check_lock_owner_alive(self, job_id):
        lock_file = self._lock_file(job_id)
        return lock_file.is_file() and not self._lock_is_stale(lock_file)

    @staticmethod
    def _signal_group(pid, sig):
        # Windowsにはkillpg/getpgidが無く、SIGKILLも無い。
        # その場合は単体プロセスへのos.kill(SIGTERM=強制終了)へ落とす。
        if hasattr(os, "killpg") and hasattr(os, "getpgid"):
            try:
                os.killpg(os.getpgid(pid), sig)
                return True
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            os.kill(pid, sig)
            return True
        except (ProcessLookupError, PermissionError, OSError):
            return False

    @classmethod
    def _kill_group(cls, pid, term_grace=None, kill_grace=None):
        # SIGTERM → 猶予 → SIGKILL と上げ、実際に消えたかを確認して返す。
        # TERM無視プロセスでも無限に待たない（猶予は上限付き）。
        if term_grace is None:
            term_grace = TERM_GRACE_SECONDS
        if kill_grace is None:
            kill_grace = KILL_GRACE_SECONDS
        if not pid_alive(pid):
            return True
        cls._signal_group(pid, signal.SIGTERM)
        deadline = time.monotonic() + term_grace
        while time.monotonic() < deadline:
            if not pid_alive(pid):
                return True
            time.sleep(0.05)
        if not pid_alive(pid):
            return True
        cls._signal_group(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        deadline = time.monotonic() + kill_grace
        while time.monotonic() < deadline:
            if not pid_alive(pid):
                return True
            time.sleep(0.05)
        return not pid_alive(pid)

    def _terminate_proc(self, proc):
        # 自分の子プロセスを TERM→猶予→KILL で止め、出力を回収する。
        # communicate は常に上限付きで、TERM無視でも無限に待たない。
        self._signal_group(proc.pid, signal.SIGTERM)
        try:
            out, _ = proc.communicate(timeout=TERM_GRACE_SECONDS)
            return out
        except subprocess.TimeoutExpired:
            pass
        self._signal_group(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        try:
            out, _ = proc.communicate(timeout=KILL_GRACE_SECONDS)
            return out
        except subprocess.TimeoutExpired:
            return b""  # D状態等。結果はtimeoutとして返し、待たない

    def _stop_checks(self, job_id):
        # 実行中検査を止める。戻り値 (state, pid):
        # none/stale=止めるもの無し, stopped=消滅確認済み, failed=止まらない
        pid_file = self._pid_file(job_id)
        if not pid_file.is_file():
            return "none", None
        info = self._read_json_file(pid_file)
        pid = info.get("pid") if info else None
        if not isinstance(pid, int) or pid <= 0:
            pid_file.unlink(missing_ok=True)
            return "stale", None
        if not pid_matches(pid, info.get("start_time")):
            # 既に終了済み（またはPID再利用）。別プロセスは殺さない。
            pid_file.unlink(missing_ok=True)
            return "stale", pid
        if not self._kill_group(pid):
            return "failed", pid  # pidファイルは残し、再試行可能にする
        pid_file.unlink(missing_ok=True)
        return "stopped", pid

'''
