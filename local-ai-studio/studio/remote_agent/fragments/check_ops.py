"""対象PC側エージェント断片: 検査の実行とキャンセル操作。

役割:
- run_checks は固定プロファイルをプロセスグループで実行し、
  cancel_checks から一括停止できるようPIDを記録する（worktree内
  には書かず差分を汚さない）。PIDを記録できない検査は止められ
  なくなるため即停止する。タイムアウト時は check_control.py の
  停止手順で確実に止める。
- cancel_checks は、止めるものが無い場合を not_executed とし
  成功とは言わない。コマンド間の一瞬（PIDファイルが無い間）も、
  ロック所有者が生きていれば少し待って次のプロセスを止める。

注意: Agentのメソッドとして連結される断片であり、単体実行用
ではない。script.py が固定順序で連結する。
"""

CHECK_OPS = r'''    def op_run_checks(self, req):
        dest = self._require_worktree(req)
        name = (req.get("params") or {}).get("profile")
        if not isinstance(name, str) or not JOB_ID.match(name):
            raise Refused("run_checks requires a profile name", "validation")
        commands, timeout = self._validate_profile(name, dest)
        head = self.head_sha(dest)
        lock_file = self._acquire_check_lock(req["job_id"])
        try:
            return self._run_checks_locked(req, dest, name, commands,
                                           timeout, head)
        finally:
            self._release_check_lock(lock_file)

    def _run_checks_locked(self, req, dest, name, commands, timeout, head):
        pid_file = self._pid_file(req["job_id"])
        deadline = time.monotonic() + timeout
        logs, last_rc = [], None
        for argv in commands:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return result("run_checks", "timeout", target_sha=head,
                              error_kind="timeout",
                              error_message="Test profile timed out",
                              log="\n".join(logs),
                              data={"profile": name, "commands_run": len(logs)})
            # プロセスグループで起動し、cancel_checksから一括停止できる
            # ようPIDを記録する（worktree内には書かず差分を汚さない）。
            try:
                proc = subprocess.Popen(argv, cwd=str(dest), env=clean_env(),
                                        stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT,
                                        start_new_session=True)
            except OSError as e:
                return result("run_checks", "failed", target_sha=head,
                              error_kind="remote_error",
                              error_message="Could not start %s: %s" % (argv[0], e),
                              log="\n".join(logs), data={"profile": name})
            try:
                # 一時ファイル経由で原子的に書く（途中読みで stale 誤判定
                # して実行中プロセスの記録を消させない）。
                tmp_pid = pid_file.with_name(pid_file.name + ".tmp")
                tmp_pid.write_text(json.dumps(
                    {"pid": proc.pid, "argv0": argv[0],
                     "start_time": proc_start_time(proc.pid)}),
                    encoding="utf-8")
                os.replace(tmp_pid, pid_file)
            except OSError as e:
                # PIDを記録できない検査は止められなくなるため、即停止する。
                self._terminate_proc(proc)
                return result("run_checks", "failed", target_sha=head,
                              error_kind="remote_error",
                              error_message="Could not record check pid: %s" % e,
                              log="\n".join(logs), data={"profile": name})
            try:
                out, _ = proc.communicate(timeout=remaining)
                last_rc = proc.returncode
                logs.append("$ " + " ".join(argv) + "\n"
                            + out.decode("utf-8", "replace"))
            except subprocess.TimeoutExpired:
                out = self._terminate_proc(proc)
                logs.append(out.decode("utf-8", "replace"))
                return result("run_checks", "timeout", exit_code=None,
                              target_sha=head, error_kind="timeout",
                              error_message="Test profile timed out",
                              log="\n".join(logs), data={"profile": name})
            finally:
                pid_file.unlink(missing_ok=True)
            if last_rc != 0:
                return result("run_checks", "failed", exit_code=last_rc,
                              target_sha=head, log="\n".join(logs),
                              data={"profile": name})
        return result("run_checks", "succeeded", exit_code=0, target_sha=head,
                      log="\n".join(logs), data={"profile": name})

    def op_cancel_checks(self, req):
        self.worktree_path(req.get("job_id"))  # job_id検証
        state, pid = self._stop_checks(req["job_id"])
        # コマンド間の一瞬は pid ファイルが無くても検査は実行中。
        # ロック所有者が生きている間は少し待ち、次のプロセスも止める。
        deadline = time.monotonic() + TERM_GRACE_SECONDS + KILL_GRACE_SECONDS
        while state == "none" and self._check_lock_owner_alive(req["job_id"]) \
                and time.monotonic() < deadline:
            time.sleep(0.05)
            state, pid = self._stop_checks(req["job_id"])
        if state == "none":
            # 止めるものが無い＝未実施。成功とは言わない。
            return result("cancel_checks", "not_executed",
                          error_message="No running checks for this job_id")
        if state == "stale":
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
