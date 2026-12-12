"""対象PC側エージェント断片: 差分取得とworktree破棄。

役割:
- collect_diff はworktreeの変更一覧と差分を返す。秘密ファイルは
  件数だけを出し、内容も名前も出さない。差分のハッシュを付け、
  切り詰めが起きた場合はその旨を明示する。
- remove_worktree は、実行中検査があれば先に停止し消滅を確認
  してから破棄する。止まらない検査がある間はworktreeを消さ
  ない。破棄対象が隔離ルート直下のジョブ用ディレクトリである
  ことを確認し、想定外の場所は消さない。

注意: Agentのメソッドとして連結される断片であり、単体実行用
ではない。script.py が固定順序で連結する。
"""

DIFF_AND_CLEANUP = r'''    def op_collect_diff(self, req):
        dest = self._require_worktree(req)
        head = self.head_sha(dest)
        rc, status, err = self.git(dest, "status", "--porcelain=v1", "-z",
                                   "--untracked-files=all")
        if rc != 0:
            raise Refused("git status failed: " + err.strip()[:400], "remote_error")
        changed, untracked, excluded = [], [], 0
        for entry in status.split("\0"):
            if len(entry) <= 3:
                continue
            path = entry[3:]
            if is_secret_path(path):
                excluded += 1
                continue
            changed.append(path)
            if entry[:2] == "??":
                untracked.append(path)
        tracked = [p for p in changed if p not in untracked]
        diff = ""
        if tracked:
            rc, diff, err = self.git(dest, "diff", "--no-color", "HEAD", "--",
                                     *tracked, timeout=120)
            if rc != 0:
                raise Refused("git diff failed: " + err.strip()[:400], "remote_error")
        hashes = {}
        for rel in changed:
            path = dest / rel
            if path.is_file() and not path.is_symlink():
                hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        data = {"changed_files": changed, "untracked_files": untracked,
                "excluded_secret_count": excluded,
                "diff": mask(diff)[:MAX_DIFF_CHARS],
                "diff_truncated": len(diff) > MAX_DIFF_CHARS,
                "diff_sha256": hashlib.sha256(diff.encode("utf-8")).hexdigest(),
                "head_sha": head}
        return result("collect_diff", "succeeded", exit_code=0,
                      target_sha=head, file_hashes=hashes, data=data)

    def op_remove_worktree(self, req):
        dest = self.worktree_path(req.get("job_id"))
        # 実行中検査があれば先に停止し、消滅を確認してから破棄する。
        # 止まらない検査がある間は worktree を消さない。
        state, pid = self._stop_checks(req["job_id"])
        if state == "failed":
            raise Refused("Check process %d did not stop; worktree kept"
                          % pid, "remote_error")
        # 検査エージェント側がロックを解放するまで少し待つ（コマンド間
        # の一瞬で pid ファイルが無い場合も、実行中ならここで捕まる）。
        deadline = time.monotonic() + TERM_GRACE_SECONDS + KILL_GRACE_SECONDS
        while self._check_lock_owner_alive(req["job_id"]):
            if time.monotonic() >= deadline:
                raise Refused("Checks still running for this job_id; "
                              "worktree kept", "remote_error")
            # 次のコマンドが始まっていたらそれも止める。
            state, pid = self._stop_checks(req["job_id"])
            if state == "failed":
                raise Refused("Check process %d did not stop; worktree kept"
                              % pid, "remote_error")
            time.sleep(0.05)
        # stale な pid/ロックファイルは掃除しておく。
        self._pid_file(req["job_id"]).unlink(missing_ok=True)
        lock_file = self._lock_file(req["job_id"])
        if lock_file.is_file() and self._lock_is_stale(lock_file):
            lock_file.unlink(missing_ok=True)
        if not dest.exists():
            return result("remove_worktree", "not_executed",
                          error_message="Worktree does not exist",
                          data={"stopped_pid": pid} if state == "stopped"
                          else {})
        # 破棄対象が隔離ルート直下のジョブ用ディレクトリであることを確認。
        if dest.parent.resolve() != self.worktree_root or dest.is_symlink():
            raise Refused("Refusing to remove unexpected path")
        rc, out, err = self.git(self.root, "worktree", "remove", "--force",
                                str(dest), timeout=120)
        if rc != 0:
            raise Refused("git worktree remove failed: " + err.strip()[:600],
                          "remote_error")
        self.git(self.root, "worktree", "prune")
        data = {"removed": str(dest)}
        if state == "stopped":
            data["stopped_pid"] = pid
        return result("remove_worktree", "succeeded", exit_code=0, data=data)


'''
