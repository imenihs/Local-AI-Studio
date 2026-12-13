"""対象PC側エージェント断片: 検査の実行とキャンセル操作。

役割:
- run_checks は固定プロファイルをプロセスグループで実行し、
  cancel_checks から一括停止できるようPIDとpgidを記録する
  （worktree内には書かず差分を汚さない）。PIDを記録できない検査は
  止められなくなるため即停止する。タイムアウト時は
  check_control.py の停止手順で確実に止める。
- 出力は読み取りスレッドで読み捨てつつ末尾だけ保持し、無制限に
  メモリへ蓄積しない。
- cancel_checks は要求をキャンセルファイルへ永続化し、現在の
  コマンドがSIGTERMで正常終了しても残りを実行させない。止める
  ものが無い場合を not_executed とし成功とは言わない。コマンド間
  の一瞬（PIDファイルが無い間）も、ロック所有者が生きていれば
  少し待って次のプロセスを止める。

注意: Agentのメソッドとして連結される断片であり、単体実行用
ではない。script.py が固定順序で連結する。
"""

CHECK_OPS = r'''    @staticmethod
    def _drain_check_output(stream, sink):
        # 出力を読み捨てつつ末尾 MAX_LOG_BYTES だけ保持する（上限付き）。
        if stream is None:
            return
        read = getattr(stream, "read1", None) or stream.read
        try:
            while True:
                chunk = read(8192)
                if not chunk:
                    break
                sink["total"] += len(chunk)
                sink["tail"].extend(chunk)
                overflow = len(sink["tail"]) - MAX_LOG_BYTES
                if overflow > 0:
                    del sink["tail"][:overflow]
        except (OSError, ValueError):
            pass

    @staticmethod
    def _check_log_text(argv, sink):
        text = bytes(sink["tail"]).decode("utf-8", "replace")
        if sink["total"] > len(sink["tail"]):
            text = "<output truncated>\n" + text
        return "$ " + " ".join(argv) + "\n" + text

    def op_run_checks(self, req):
        dest = self._require_worktree(req)
        name = (req.get("params") or {}).get("profile")
        if not isinstance(name, str) or not JOB_ID.match(name):
            raise Refused("run_checks requires a profile name", "validation")
        commands, timeout = self._validate_profile(name, dest)
        head = self.head_sha(dest)
        lock_file = self._acquire_check_lock(req["job_id"])
        try:
            # 前回のキャンセル要求を持ち越さない（ロック取得後に消す）。
            self._clear_cancel(req["job_id"])
            return self._run_checks_locked(req, dest, name, commands,
                                           timeout, head)
        finally:
            self._release_check_lock(lock_file)

    def _cancelled_result(self, name, head, logs, exit_code=None):
        return result("run_checks", "cancelled", exit_code=exit_code,
                      target_sha=head, error_kind="cancelled",
                      error_message="Checks cancelled",
                      log="\n".join(logs),
                      data={"profile": name, "commands_run": len(logs)})

    def _run_checks_locked(self, req, dest, name, commands, timeout, head):
        pid_file = self._pid_file(req["job_id"])
        deadline = time.monotonic() + timeout
        logs, last_rc = [], None
        for argv in commands:
            if self._cancel_requested(req["job_id"]):
                return self._cancelled_result(name, head, logs, last_rc)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return result("run_checks", "timeout", target_sha=head,
                              error_kind="timeout",
                              error_message="Test profile timed out",
                              log="\n".join(logs),
                              data={"profile": name, "commands_run": len(logs)})
            # プロセスグループで起動し、cancel_checksから一括停止できる
            # ようPIDとpgidを記録する（worktree内には書かず差分を汚さない）。
            try:
                proc = subprocess.Popen(argv, cwd=str(dest), env=clean_env(),
                                        stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, bufsize=0,
                                        start_new_session=True)
            except OSError as e:
                return result("run_checks", "failed", target_sha=head,
                              error_kind="remote_error",
                              error_message="Could not start %s: %s" % (argv[0], e),
                              log="\n".join(logs), data={"profile": name})
            sink = {"tail": bytearray(), "total": 0}
            reader = threading.Thread(target=self._drain_check_output,
                                      args=(proc.stdout, sink), daemon=True)
            reader.start()
            try:
                # 一時ファイル経由で原子的に書く（途中読みで stale 誤判定
                # して実行中プロセスの記録を消させない）。pgid はリーダー
                # 終了後も残った子を止めるために保持する。
                tmp_pid = pid_file.with_name(pid_file.name + ".tmp")
                tmp_pid.write_text(json.dumps(
                    {"pid": proc.pid,
                     "pgid": proc.pid if os.name == "posix" else None,
                     "argv0": argv[0],
                     "start_time": proc_start_time(proc.pid)}),
                    encoding="utf-8")
                os.replace(tmp_pid, pid_file)
            except OSError as e:
                # PIDを記録できない検査は止められなくなるため、即停止する。
                self._terminate_proc(proc)
                reader.join(timeout=2)
                return result("run_checks", "failed", target_sha=head,
                              error_kind="remote_error",
                              error_message="Could not record check pid: %s" % e,
                              log="\n".join(logs), data={"profile": name})
            timed_out = False
            try:
                proc.wait(timeout=remaining)
                last_rc = proc.returncode
            except subprocess.TimeoutExpired:
                timed_out = True
                self._terminate_proc(proc)
                last_rc = proc.returncode
            finally:
                pid_file.unlink(missing_ok=True)
                if os.name == "posix" and self._group_alive(proc.pid):
                    # リーダー終了後も残った子（パイプ保持含む）を片付ける。
                    self._terminate_proc(proc)
                reader.join(timeout=2)  # パイプを握る子がいても待たない
                try:
                    if proc.stdout is not None:
                        proc.stdout.close()
                except Exception:
                    pass
            logs.append(self._check_log_text(argv, sink))
            if timed_out:
                return result("run_checks", "timeout", exit_code=None,
                              target_sha=head, error_kind="timeout",
                              error_message="Test profile timed out",
                              log="\n".join(logs), data={"profile": name})
            # SIGTERMを捕まえて正常終了した場合も、キャンセル要求が
            # あれば残りコマンドを実行せず cancelled とする。
            if self._cancel_requested(req["job_id"]):
                return self._cancelled_result(name, head, logs, last_rc)
            if last_rc != 0:
                return result("run_checks", "failed", exit_code=last_rc,
                              target_sha=head, log="\n".join(logs),
                              data={"profile": name})
        return result("run_checks", "succeeded", exit_code=0, target_sha=head,
                      log="\n".join(logs), data={"profile": name})

    def op_cancel_checks(self, req):
        self.worktree_path(req.get("job_id"))  # job_id検証
        # 実行中なら先に要求を永続化する。現在のコマンドが正常終了
        # しても、run_checks 側が残りを実行しない。
        requested = self._check_lock_owner_alive(req["job_id"])
        if requested:
            self._request_cancel(req["job_id"])
        state, pid = self._stop_checks(req["job_id"])
        # コマンド間の一瞬は pid ファイルが無くても検査は実行中。
        # ロック所有者が生きている間は少し待ち、次のプロセスも止める。
        deadline = time.monotonic() + TERM_GRACE_SECONDS + KILL_GRACE_SECONDS
        while state in ("none", "stale") \
                and self._check_lock_owner_alive(req["job_id"]) \
                and time.monotonic() < deadline:
            time.sleep(0.05)
            state, pid = self._stop_checks(req["job_id"])
        if state == "none":
            if requested:
                # 要求は記録済みで、run_checks が次のコマンド前に止まる。
                return result("cancel_checks", "succeeded", exit_code=0,
                              data={"cancel_requested": True})
            # 止めるものが無い＝未実施。成功とは言わない。
            return result("cancel_checks", "not_executed",
                          error_message="No running checks for this job_id")
        if state == "stale":
            if requested:
                return result("cancel_checks", "succeeded", exit_code=0,
                              data={"cancel_requested": True,
                                    "stopped_pid": pid})
            return result("cancel_checks", "not_executed",
                          error_message="Check process already finished; "
                          "stale pid file removed")
        if state == "failed":
            # 消滅を確認できていないのに成功とは言わない。
            return result("cancel_checks", "failed", error_kind="remote_error",
                          error_message="Check process %d did not stop"
                          % pid, data={"stopped_pid": pid})
        return result("cancel_checks", "succeeded", exit_code=0,
                      data={"stopped_pid": pid})

'''
