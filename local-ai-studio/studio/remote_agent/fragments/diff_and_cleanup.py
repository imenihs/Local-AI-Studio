"""対象PC側エージェント断片: 差分取得とworktree破棄。

役割:
- collect_diff はworktreeの変更一覧と差分を返す。秘密ファイルは
  件数だけを出し、内容も名前も出さない。差分のハッシュを付け、
  切り詰めが起きた場合はその旨を明示する。
- remove_worktree は、実行中検査があれば先に停止し消滅を確認
  してから破棄する。止まらない検査がある間はworktreeを消さ
  ない。破棄対象が隔離ルート直下のジョブ用ディレクトリである
  ことを確認し、想定外の場所は消さない。
- cleanup_expired_worktrees は保持期限切れの自動破棄。明示操作と
  create_worktree時の自動実行の両方から呼ばれる。remove_worktreeと
  違い、実行中のものは止めずに除外する。dirty・locked・未登録・
  symlink・想定外パス・現在ジョブ・期限内は消さず、削除失敗と
  判定不能は理由付きで残して全体を失敗として返す（成功扱いしない）。
  保持日数は設定側だけで決まり、リクエストからは指定できない。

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

    # --- 保持期限切れworktreeの自動破棄 -----------------------------------
    # 判定不能・削除失敗を表す理由。これらが1件でもあれば掃除全体を
    # failed とし、部分的に消えた分と合わせて明示する。期限内・dirty・
    # locked・未登録などの通常の除外は失敗ではない。
    _CLEANUP_FAILURE_REASONS = frozenset({
        "remove_failed", "status_unknown", "activity_unknown",
        "state_unknown", "running_unknown"})

    def op_cleanup_expired_worktrees(self, req):
        # 引数は現在ジョブ除外用の job_id だけ。保持日数・対象・時刻を
        # リクエストで指定して削除範囲を広げることはできない。
        if req.get("params") or req.get("files"):
            raise Refused(
                "cleanup_expired_worktrees takes no params or files; "
                "retention days come from local config only")
        job_id = req.get("job_id")
        if job_id is not None:
            self.worktree_path(job_id)  # job_id形式の検証
        return self._cleanup_expired_worktrees(current_job_id=job_id)

    def _cleanup_result(self, status, removed, skipped, retention,
                        error_message=None, error_kind=None):
        return result(
            "cleanup_expired_worktrees", status,
            exit_code=0 if status == "succeeded" else None,
            error_kind=error_kind, error_message=error_message,
            data={"removed": removed, "skipped": skipped,
                  "retention_days": retention})

    def _cleanup_expired_worktrees(self, current_job_id=None, now=None):
        # now は内部・テスト用。リクエストからは渡せない（op側で拒否）。
        retention = self.worktree_retention_days
        if type(retention) is not int \
                or not 1 <= retention <= MAX_RETENTION_DAYS:
            # 設定が不正なら何も消さず明示拒否する。既定値へ黙って
            # 倒すと、意図した保持期間より早く消す恐れがあるため。
            return self._cleanup_result(
                "refused", [], [], None,
                error_message="Invalid worktree_retention_days in "
                "agent config: %r (must be an integer 1-%d); "
                "nothing was removed" % (retention, MAX_RETENTION_DAYS),
                error_kind="validation")
        if now is None:
            now = time.time()
        root = self.worktree_root
        if not root.exists():
            # 隔離ルート自体が無い＝掃除対象が存在しない。実施して
            # 成功したとは言わず、未実施として区別する。
            return self._cleanup_result(
                "not_executed", [], [], retention,
                error_message="Worktree root does not exist; "
                "cleanup not executed")
        if not root.is_dir():
            return self._cleanup_result(
                "failed", [], [], retention,
                error_message="Worktree root is not a directory; "
                "nothing was removed", error_kind="remote_error")
        registered, error = self._registered_worktrees()
        if error is not None:
            return self._cleanup_result(
                "failed", [], [], retention,
                error_message="Could not list registered worktrees: "
                + error + "; nothing was removed",
                error_kind="remote_error")
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError as e:
            return self._cleanup_result(
                "failed", [], [], retention,
                error_message="Could not list worktree root: %s; "
                "nothing was removed" % e, error_kind="remote_error")
        removed, skipped = [], []
        for child in children:
            if child.name.startswith(".las-"):
                continue  # 自分の状態・ロック・pidファイルは対象外
            outcome = self._cleanup_candidate(
                child, registered, retention, now, current_job_id)
            if outcome is None:
                removed.append(child.name)
            else:
                skipped.append(outcome)
        failures = [s for s in skipped
                    if s["reason"] in self._CLEANUP_FAILURE_REASONS]
        if failures:
            return self._cleanup_result(
                "failed", removed, skipped, retention,
                error_message="Worktree cleanup partially failed: "
                + ", ".join("%s:%s" % (s["job_id"], s["reason"])
                            for s in failures),
                error_kind="remote_error")
        return self._cleanup_result("succeeded", removed, skipped,
                                    retention)

    def _registered_worktrees(self):
        # 登録済みworktreeを {解決済みパス: エントリ} で返す。
        # 取得できない場合は (None, 理由)。判定できないまま消さない。
        rc, out, err = self.git(self.root, "worktree", "list",
                                "--porcelain", timeout=60)
        if rc != 0:
            return None, (err.strip()[:400]
                          or "git worktree list failed")
        entries, current = [], {}
        for line in out.splitlines():
            if not line.strip():
                if current:
                    entries.append(current)
                    current = {}
                continue
            key, _, value = line.partition(" ")
            current[key] = value
        if current:
            entries.append(current)
        registered = {}
        for entry in entries:
            if entry.get("worktree"):
                registered[Path(entry["worktree"]).resolve()] = entry
        return registered, None

    def _cleanup_candidate(self, child, registered, retention, now,
                           current_job_id):
        # 1候補の判定と削除。削除できたら None、残したら理由付きdict。
        job_id = child.name
        skip = lambda reason, **extra: {"job_id": job_id,
                                        "reason": reason, **extra}
        if not JOB_ID.match(job_id):
            return skip("unexpected_name")
        if job_id == current_job_id:
            return skip("active")
        if child.is_symlink():
            return skip("symlink")
        if not child.is_dir():
            return skip("not_a_worktree_dir")
        resolved = child.resolve()
        if resolved.parent != self.worktree_root:
            return skip("unexpected_path")
        if resolved == self.root:
            return skip("main_worktree")
        entry = registered.get(resolved)
        if entry is None:
            return skip("unregistered")
        if "bare" in entry:
            return skip("bare_repository")
        if "locked" in entry:
            return skip("locked")
        git_file = child / ".git"
        if git_file.is_symlink() or not git_file.is_file():
            # linked worktree の .git はファイル。ディレクトリなら
            # 本体リポジトリ等であり、自動では消さない。
            return skip("not_linked_worktree")
        running = self._check_running(job_id)
        if running is not None:
            return skip(running)
        try:
            self._read_job_state(job_id)
        except Refused as e:
            return skip("state_unknown", detail=mask(str(e))[:300])
        last = self._worktree_last_activity(child, job_id)
        if last is None:
            return skip("activity_unknown")
        if now - last <= retention * 86400:
            return skip("within_retention")
        # ここから削除までは対象ジョブのロックを保持し、create/applyや
        # run_checksと競合しないようにする。ロックが取れない＝実行中
        # なので、止めずに除外する（remove_worktreeとの違い）。
        try:
            job_lock = self._acquire_job_lock(job_id)
        except Refused:
            return skip("running")
        try:
            try:
                check_lock = self._acquire_check_lock(job_id)
            except Refused:
                return skip("running")
            try:
                return self._remove_expired_locked(
                    child, resolved, job_id, retention, now)
            finally:
                self._release_check_lock(check_lock)
        finally:
            self._release_job_lock(job_lock)

    def _remove_expired_locked(self, child, resolved, job_id, retention,
                               now):
        # ロック保持下で全条件を再確認してから消す。確認と削除の間に
        # 状態が変わっていたら、変わった側（残す側）に倒す。
        skip = lambda reason, **extra: {"job_id": job_id,
                                        "reason": reason, **extra}
        if child.is_symlink() or not child.is_dir() \
                or child.resolve() != resolved \
                or resolved.parent != self.worktree_root \
                or resolved == self.root:
            return skip("unexpected_path")
        registered, error = self._registered_worktrees()
        if error is not None:
            return skip("status_unknown", detail=mask(error)[:300])
        entry = registered.get(resolved)
        if entry is None:
            return skip("unregistered")
        if "locked" in entry:
            return skip("locked")
        running = self._check_pid_running(job_id)
        if running is not None:
            return skip(running)
        try:
            self._read_job_state(job_id)
        except Refused as e:
            return skip("state_unknown", detail=mask(str(e))[:300])
        last = self._worktree_last_activity(child, job_id)
        if last is None:
            return skip("activity_unknown")
        if now - last <= retention * 86400:
            return skip("within_retention")
        try:
            changed = self._changed_entries(child)
        except Refused as e:
            return skip("status_unknown", detail=mask(str(e))[:300])
        dirty = [path for code, path in changed
                 if not self._is_generated_untracked(code, path)]
        if dirty:
            # 変更ファイル名は出さない（秘密ファイル名の混入防止）。
            return skip("dirty", dirty_count=len(dirty))
        generated = [path for code, path in changed
                     if self._is_generated_untracked(code, path)]
        if generated:
            # 検査の生成物（__pycache__等）だけが残っている場合は
            # それだけを消し、最終判定は force なし remove の git の
            # 拒否に委ねる（直前に実変更が入れば git が止める）。
            error = self._remove_generated(child, generated)
            if error is not None:
                return skip("remove_failed", detail=mask(error)[:300])
        rc, out, err = self.git(self.root, "worktree", "remove",
                                str(resolved), timeout=120)
        if rc != 0:
            return skip("remove_failed",
                        detail=mask(err.strip() or out.strip())[:500])
        if child.exists() or child.is_symlink():
            return skip("remove_failed",
                        detail="still exists after remove")
        return None

    def _check_running(self, job_id):
        # 実行中なら "running"、判定不能なら "running_unknown"、
        # 実行中でなければ None。読み取りのみで、止めることはしない。
        for lock_file in (self._job_lock_file(job_id),
                          self._lock_file(job_id)):
            if lock_file.exists() and not self._lock_is_stale(lock_file):
                return "running"
        return self._check_pid_running(job_id)

    def _check_pid_running(self, job_id):
        pid_file = self._pid_file(job_id)
        if pid_file.is_symlink():
            return "running_unknown"
        if not pid_file.exists():
            return None
        info = self._read_json_file(pid_file)
        pid = info.get("pid") if info else None
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return "running_unknown"
        pgid = info.get("pgid")
        if not isinstance(pgid, int) or isinstance(pgid, bool) \
                or pgid <= 0:
            pgid = pid
        if pid_alive(pid):
            # PID再利用（開始時刻不一致）なら別プロセスであり、
            # 実行中とはみなさない。グループの子が残っていれば別。
            if pid_matches(pid, info.get("start_time")):
                return "running"
            return "running" if self._group_alive(pgid) else None
        return "running" if self._group_alive(pgid) else None

    def _worktree_last_activity(self, dest, job_id):
        # 配下の最新mtimeを最終利用とみなす。状態ファイルの更新も
        # 利用として数える。走査上限超過・読み取り失敗は None
        # （判定不能として消さない）。リンクは辿らない。
        latest = None
        state_file = self._job_state_file(job_id)
        if state_file.exists() and not state_file.is_symlink():
            try:
                latest = state_file.stat().st_mtime
            except OSError:
                return None
        seen = 0
        stack = [dest]
        while stack:
            current = stack.pop()
            try:
                stamp = current.lstat().st_mtime
            except OSError:
                return None
            latest = stamp if latest is None else max(latest, stamp)
            if current.is_symlink() or not current.is_dir():
                continue
            try:
                children = list(current.iterdir())
            except OSError:
                return None
            seen += len(children)
            if seen > CLEANUP_SCAN_LIMIT:
                return None
            stack.extend(children)
        return latest

    def _changed_entries(self, dest):
        # (状態コード, パス) の一覧。rename/copyの旧パスも変更に数える。
        rc, out, err = self.git(dest, "status", "--porcelain=v1", "-z",
                                "--untracked-files=all")
        if rc != 0:
            raise Refused("git status failed: " + err.strip()[:400],
                          "remote_error")
        entries, items, i = [], out.split("\0"), 0
        while i < len(items):
            entry = items[i]
            if len(entry) > 3:
                entries.append((entry[:2], entry[3:]))
                if entry[0] in "RC":
                    i += 1
                    if i < len(items) and items[i]:
                        entries.append((entry[:2], items[i]))
            i += 1
        return entries

    @staticmethod
    def _is_generated_untracked(code, path):
        # 検査・適用の生成物だけを「変更ではない」とみなす。追跡済み
        # ファイルの変更は、__pycache__配下でも実変更として扱う。
        if code != "??":
            return False
        parts = PurePosixPath(path).parts
        return "__pycache__" in parts or path.endswith(".pyc") \
            or PurePosixPath(path).name.startswith(".las-tmp-")

    def _remove_generated(self, dest, paths):
        # 生成物ファイルだけを消す。リンク・想定外パスは消さず、
        # 理由を返して候補全体を残す。
        dest_resolved = dest.resolve()
        for rel in paths:
            parts = PurePosixPath(rel).parts
            if not parts or any(p in ("", ".", "..") for p in parts):
                return "unexpected generated path: " + rel
            target = dest.joinpath(*parts)
            if target.is_symlink() or not target.is_file():
                return "generated path is not a regular file: " + rel
            if dest_resolved not in target.resolve().parents:
                return "generated path escapes worktree: " + rel
            try:
                target.unlink()
            except OSError as e:
                return "could not remove generated file %s: %s" % (rel, e)
            # 空になった生成物ディレクトリだけを畳む（空でなければ残る）。
            parent = target.parent
            while parent != dest and dest_resolved in \
                    parent.resolve().parents:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        return None


'''
