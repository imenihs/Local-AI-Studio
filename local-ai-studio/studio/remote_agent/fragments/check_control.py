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

    def _cancel_file(self, job_id):
        return self.worktree_root / (".las-check-" + job_id + ".cancel")

    def _request_cancel(self, job_id):
        # キャンセル要求をプロファイル全体へ永続化する。現在のコマンドが
        # SIGTERM を捕まえて正常終了しても、残りコマンドを実行させない。
        # O_EXCL で作り、事前に置かれた symlink を追従しない。
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self._cancel_file(job_id),
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return  # 既に要求済み（symlink の場合も追従せず要求済み扱い）
        except OSError:
            return  # 記録できなくても現在のプロセス停止は試みる
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"requested_at": time.time()}))
        except OSError:
            pass

    def _cancel_requested(self, job_id):
        return self._cancel_file(job_id).exists()

    def _clear_cancel(self, job_id):
        # 新しい run_checks 開始時に前回の要求を持ち越さない。
        try:
            self._cancel_file(job_id).unlink(missing_ok=True)
        except OSError:
            pass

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
    def _group_alive(pgid):
        # プロセスグループに生存メンバーがいるか。リーダー終了後も
        # 子が残っていれば True（ゾンビだけの場合は消滅扱いに寄せる
        # ため /proc が読める環境では状態も見る）。
        if not pgid or not hasattr(os, "killpg"):
            return False
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return True
        try:
            for entry in os.listdir("/proc"):
                if not entry.isdigit():
                    continue
                try:
                    raw = Path("/proc/%s/stat" % entry).read_bytes()
                    fields = raw[raw.rindex(b")") + 2:].split()
                    # fields[0]=state, fields[2]=pgrp
                    if int(fields[2]) == pgid and fields[0] != b"Z":
                        return True
                except (OSError, ValueError, IndexError):
                    continue
            return False
        except OSError:
            return True

    @staticmethod
    def _signal_group(pid, sig, pgid=None):
        # Windowsにはkillpg/getpgidが無く、SIGKILLも無い。
        # その場合は単体プロセスへのos.kill(SIGTERM=強制終了)へ落とす。
        # pgid は起動時に記録した値を優先する。リーダーが終了すると
        # getpgid(pid) は失敗し、残った子を止められなくなるため。
        if hasattr(os, "killpg"):
            target_pgid = pgid
            if not target_pgid and pid_alive(pid) and hasattr(os, "getpgid"):
                try:
                    target_pgid = os.getpgid(pid)
                except (ProcessLookupError, PermissionError, OSError):
                    target_pgid = None
            if not target_pgid:
                # start_new_session 起動では pgid == リーダー pid。
                target_pgid = pid
            try:
                own_pgid = os.getpgid(0) if hasattr(os, "getpgid") else None
            except OSError:
                own_pgid = None
            if target_pgid and target_pgid != own_pgid:
                try:
                    os.killpg(target_pgid, sig)
                    return True
                except (ProcessLookupError, PermissionError, OSError):
                    pass
        try:
            os.kill(pid, sig)
            return True
        except (ProcessLookupError, PermissionError, OSError):
            return False

    @classmethod
    def _kill_group(cls, pid, term_grace=None, kill_grace=None, pgid=None):
        # SIGTERM → 猶予 → SIGKILL と上げ、実際に消えたかを確認して返す。
        # TERM無視プロセスでも無限に待たない（猶予は上限付き）。
        # リーダーが先に終了していても、記録した pgid のグループに
        # 子が残っていればそれも止める（消滅確認はグループ全体）。
        if term_grace is None:
            term_grace = TERM_GRACE_SECONDS
        if kill_grace is None:
            kill_grace = KILL_GRACE_SECONDS
        effective_pgid = pgid or pid  # start_new_session では pgid == pid

        def alive():
            return pid_alive(pid) or cls._group_alive(effective_pgid)

        if not alive():
            return True
        cls._signal_group(pid, signal.SIGTERM, pgid=effective_pgid)
        deadline = time.monotonic() + term_grace
        while time.monotonic() < deadline:
            if not alive():
                return True
            time.sleep(0.05)
        if not alive():
            return True
        cls._signal_group(pid, getattr(signal, "SIGKILL", signal.SIGTERM),
                          pgid=effective_pgid)
        deadline = time.monotonic() + kill_grace
        while time.monotonic() < deadline:
            if not alive():
                return True
            time.sleep(0.05)
        return not alive()

    def _terminate_proc(self, proc):
        # 自分の子プロセスを TERM→猶予→KILL で止める。出力は読み取り
        # スレッドが上限付きで回収するため、ここでは communicate で
        # パイプを待たない（孫がパイプを握っても無限に待たない）。
        # pgid は start_new_session 起動のため proc.pid と等しい。
        pgid = proc.pid if os.name == "posix" else None
        self._signal_group(proc.pid, signal.SIGTERM, pgid=pgid)
        deadline = time.monotonic() + TERM_GRACE_SECONDS
        try:
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        while self._group_alive(pgid) and time.monotonic() < deadline:
            time.sleep(0.05)
        if proc.poll() is not None and not self._group_alive(pgid):
            return b""
        self._signal_group(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM),
                           pgid=pgid)
        try:
            proc.wait(timeout=KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass  # D状態等。結果はtimeoutとして返し、待たない
        return b""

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
        # 残りコマンドを実行させないよう、停止要求を先に永続化する。
        self._request_cancel(job_id)
        pgid = info.get("pgid")
        if not isinstance(pgid, int) or pgid <= 0:
            pgid = pid  # 旧形式の pid ファイル（pgid == リーダー pid）
        if pid_alive(pid) and not pid_matches(pid, info.get("start_time")):
            # PID再利用。別プロセス（とそのグループ）は殺さない。
            pid_file.unlink(missing_ok=True)
            return "stale", pid
        if not pid_alive(pid) and not self._group_alive(pgid):
            # リーダーもグループの子も既に終了済み。
            pid_file.unlink(missing_ok=True)
            return "stale", pid
        # リーダー終了後でも記録した pgid で残った子を止める。
        killed = self._kill_group(pid, pgid=pgid) if pgid != pid \
            else self._kill_group(pid)
        if not killed:
            return "failed", pid  # pidファイルは残し、再試行可能にする
        pid_file.unlink(missing_ok=True)
        return "stopped", pid

'''
