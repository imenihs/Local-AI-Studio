"""対象PC側エージェント断片: 隔離worktreeの作成とファイル適用。

役割:
- 基準SHAからdetached worktreeを作る。既存作業ツリーには一切
  書かず、書き込みはこの独立worktree内のみである。作成に失敗
  したら部分的にできたものを掃除し、再試行できる状態に戻す。
- apply_files は基準SHA固定（worktreeのHEADと一致しなければ
  適用しない）と、全ファイルの適用前ハッシュ検証を先に行う。
  書き込み途中で失敗したら全件を適用前へ戻し、部分適用を
  残さない。
- 冪等再開: 同一job_idで create/apply を再実行しても二重実行に
  ならない。状態遷移（creating→created→applying→applied）を
  worktree外の状態ファイルへ原子的に記録し、意図の記録が書け
  ない操作は実行しない（fail-closed）。適用済みファイルは内容
  ハッシュで判定して飛ばし、部分適用は残りだけを適用する。
  記録と食い違う変更（別内容・別基準・未知の汚れ）は明示拒否
  し、勝手に上書き・削除しない。同一jobの同時実行はO_EXCL
  ロックで拒否する（所有プロセス消滅時のみstaleとして回収）。

注意: Agentのメソッドとして連結される断片であり、単体実行用
ではない。script.py が固定順序で連結する。
"""

WORKTREE_OPS = r'''    # --- isolated worktree operations -------------------------------------
    # ジョブ状態は worktree の外（隔離ルート直下）に置く。差分に
    # 混ざらず、worktree 破棄後も「何が適用済みだったか」を説明
    # できる。ただし破棄後に同一job_idを再利用する場合は、destが
    # 無いことをもって新規ジョブとして扱い、古い状態で縛らない。
    def _job_state_file(self, job_id):
        return self.worktree_root / (".las-job-" + job_id + ".json")

    def _job_lock_file(self, job_id):
        return self.worktree_root / (".las-job-" + job_id + ".lock")

    def _read_job_state(self, job_id):
        # 状態ファイルが無い場合は None。読めない・形が壊れている
        # 場合は「所有を証明できない」として明示拒否する（destが
        # 無い場合の再利用だけは呼び出し側で許す）。
        path = self._job_state_file(job_id)
        if not path.exists() and not path.is_symlink():
            return None
        if path.is_symlink() or not path.is_file():
            raise Refused("Job state file is not a regular file",
                          "remote_error")
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise Refused("Job state file is unreadable: %s" % e,
                          "remote_error")
        hashes_ok = lambda table: isinstance(table, dict) and all(
            isinstance(k, str) and isinstance(v, str)
            and re.fullmatch(r"[0-9a-f]{64}", v)
            for k, v in table.items())
        if not isinstance(state, dict) \
                or state.get("job_id") != job_id \
                or not isinstance(state.get("base_sha"), str) \
                or not SHA_RE.match(state["base_sha"]) \
                or state.get("phase") not in ("creating", "created",
                                              "applying", "applied") \
                or not hashes_ok(state.get("applied") or {}) \
                or not hashes_ok(state.get("pending") or {}):
            raise Refused("Job state file is malformed", "remote_error")
        state.setdefault("applied", {})
        state.setdefault("pending", {})
        return state

    def _write_job_state(self, job_id, base_sha, phase, applied, pending):
        # 状態遷移は一時ファイル経由の原子置換で記録する。途中終了
        # でも旧状態か新状態のどちらかだけが残り、壊れた中間状態を
        # 読むことはない。書けない場合は操作自体を実行しない。
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        path = self._job_state_file(job_id)
        if path.is_symlink():
            raise Refused("Job state file is a symbolic link",
                          "remote_error")
        payload = json.dumps(
            {"job_id": job_id, "base_sha": base_sha, "phase": phase,
             "applied": dict(applied), "pending": dict(pending),
             "updated": time.time()},
            ensure_ascii=False, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(self.worktree_root),
                                        prefix=".las-job-state-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
        except OSError as e:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise Refused("Could not record job state: %s" % e,
                          "remote_error")

    def _acquire_job_lock(self, job_id):
        # 同一jobの create/apply 同時実行を O_EXCL ロックで拒否する。
        # 検査ロックと同じ stale 判定（所有プロセスの消滅・PID再
        # 利用）を使い、中断で残ったロックは再開時に回収する。
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        lock_file = self._job_lock_file(job_id)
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
                    raise Refused(
                        "Another operation is running for this job_id")
                try:
                    after = lock_file.stat()
                    if (after.st_ino, after.st_mtime_ns) == \
                            (before.st_ino, before.st_mtime_ns):
                        lock_file.unlink()
                except OSError:
                    pass
                continue
            except OSError as e:
                raise Refused("Could not create job lock: %s" % e,
                              "remote_error")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
            except OSError as e:
                lock_file.unlink(missing_ok=True)
                raise Refused("Could not write job lock: %s" % e,
                              "remote_error")
            return lock_file
        raise Refused("Another operation is running for this job_id")

    def _release_job_lock(self, lock_file):
        info = self._read_json_file(lock_file)
        if info is None or info.get("pid") == os.getpid():
            lock_file.unlink(missing_ok=True)

    def _dirty_hashes(self, dest):
        # worktree の未コミット変更を {相対パス: 内容ハッシュ} で返す。
        # 削除済みは None。記録済み適用内容と一致するかだけを見る
        # ため、秘密ファイルの中身や名前を外へ出すことはしない。
        rc, status, err = self.git(dest, "status", "--porcelain=v1", "-z",
                                   "--untracked-files=all")
        if rc != 0:
            raise Refused("git status failed: " + err.strip()[:400],
                          "remote_error")
        dirty = {}
        for entry in status.split("\0"):
            if len(entry) <= 3:
                continue
            path = entry[3:]
            # 検査の生成物と自分の原子置換の一時ファイルは、再開判定
            # の「未知の変更」に数えない（中断・検査後でも再開できる
            # ようにするため）。それ以外の未知変更は従来通り拒否する。
            parts = PurePosixPath(path).parts
            if "__pycache__" in parts or path.endswith(".pyc") \
                    or PurePosixPath(path).name.startswith(".las-tmp-"):
                continue
            target = dest / path
            if target.is_file() and not target.is_symlink():
                dirty[path] = hashlib.sha256(
                    target.read_bytes()).hexdigest()
            else:
                dirty[path] = None
        return dirty

    def op_create_worktree(self, req):
        # 既存作業ツリー不変: 別ディレクトリに detached worktree を作る。
        base_sha = req.get("base_sha")
        if not isinstance(base_sha, str) or not SHA_RE.match(base_sha):
            raise Refused("create_worktree requires a full base_sha", "base_mismatch")
        dest = self.worktree_path(req.get("job_id"))
        lock_file = self._acquire_job_lock(req["job_id"])
        try:
            # 自動契機: 作成前に保持期限切れworktreeを掃除する。今作る
            # ジョブ自体は現在ジョブとして除外する。掃除の部分失敗で
            # 作成自体は止めない（期限切れでない・dirty・実行中のものは
            # どちらにせよ残り、無関係な旧worktreeの削除失敗で新しい
            # 作業を塞ぐ方が害が大きいため）。ただし黙って握りつぶさず、
            # 結果は data.worktree_cleanup に必ず明示する。作成自体が
            # 失敗した場合も、掃除で何が起きたかをエラー文へ付ける。
            cleanup = self._auto_cleanup_summary(req["job_id"])
            try:
                out = self._create_worktree_locked(req, dest, base_sha)
            except Refused as e:
                raise Refused(
                    "%s [worktree_cleanup: status=%s removed=%s "
                    "skipped=%d retention_days=%s]"
                    % (e, cleanup["status"], cleanup["removed"],
                       len(cleanup["skipped"]),
                       cleanup["retention_days"]), e.kind)
            out["data"]["worktree_cleanup"] = cleanup
            return out
        finally:
            self._release_job_lock(lock_file)

    def _auto_cleanup_summary(self, job_id):
        # 自動掃除の結果を要約dictにする。掃除自体の想定外例外も
        # failed として明示し、作成を止めずに報告へ残す。
        try:
            out = self._cleanup_expired_worktrees(
                current_job_id=job_id)
        except Exception as e:
            return {"status": "failed", "removed": [], "skipped": [],
                    "retention_days": self.worktree_retention_days
                    if type(self.worktree_retention_days) is int
                    else None,
                    "error_message": "Worktree cleanup raised %s: %s"
                    % (type(e).__name__, mask(str(e))[:400])}
        data = out.get("data") or {}
        return {"status": out.get("status"),
                "removed": data.get("removed", []),
                "skipped": data.get("skipped", []),
                "retention_days": data.get("retention_days"),
                "error_message": out.get("error_message")}

    def _create_worktree_locked(self, req, dest, base_sha):
        job_id = req["job_id"]
        try:
            state = self._read_job_state(job_id)
        except Refused:
            if dest.exists() or dest.is_symlink():
                raise
            state = None  # dest無しなら古い壊れた状態は新規で上書き
        if dest.is_symlink():
            raise Refused("Worktree already exists for this job_id")
        if dest.exists():
            resumed = self._resume_existing_worktree(
                job_id, dest, base_sha, state)
            if resumed is not None:
                return resumed
            # 中断した作成の部分残骸を掃除済み。そのまま作り直す。
        # 意図（creating）を先に記録する。中断しても、再開時に
        # 「自分が作りかけたもの」だと証明でき、安全に掃除できる。
        self._write_job_state(job_id, base_sha, "creating", {}, {})
        try:
            rc, out, err = self.git(self.root, "worktree", "add", "--detach",
                                    str(dest), base_sha, timeout=300)
        except OSError as e:
            # 部分的にできた dest を掃除し、再試行できる状態に戻す。
            self._cleanup_partial_worktree(dest)
            raise Refused("git worktree add could not run: %s" % e,
                          "remote_error")
        if rc != 0:
            self._cleanup_partial_worktree(dest)
            raise Refused("git worktree add failed: " + err.strip()[:600],
                          "remote_error")
        try:
            head = self.head_sha(dest)
            rc, status, _ = self.git(dest, "status", "--porcelain")
        except Refused:
            self._cleanup_partial_worktree(dest)
            raise
        if head != base_sha or status.strip():
            # 基準と違う・クリーンでない隔離領域は使わせない。
            self._cleanup_partial_worktree(dest)
            raise Refused("Worktree HEAD/clean check failed", "base_mismatch")
        self._write_job_state(job_id, base_sha, "created", {}, {})
        return result("create_worktree", "succeeded", exit_code=0,
                      target_sha=head,
                      data={"worktree": str(dest), "head_sha": head,
                            "duplicate": False})

    def _resume_existing_worktree(self, job_id, dest, base_sha, state):
        # 既存 dest がある場合の冪等判定。完了済みなら成功を返し、
        # 中断した作成の残骸なら掃除して None（作り直し）を返す。
        # それ以外（別基準・未知の変更）は明示拒否し、消さない。
        own_creating = bool(state) and state["phase"] == "creating" \
            and state["base_sha"] == base_sha
        if not dest.is_dir() or not (dest / ".git").exists():
            if own_creating:
                self._cleanup_partial_worktree(dest)
                return None
            raise Refused("Worktree already exists for this job_id")
        try:
            head = self.head_sha(dest)
        except Refused:
            if own_creating:
                # チェックアウト途中で死んだ残骸。自分の作成意図が
                # 記録されている場合だけ掃除して作り直す。
                self._cleanup_partial_worktree(dest)
                return None
            raise
        if head != base_sha:
            raise Refused(
                "Worktree already exists for this job_id at a "
                "different base SHA", "base_mismatch")
        dirty = self._dirty_hashes(dest)
        if not dirty:
            # 作成完了済み（状態記録だけが追いついていない場合も
            # ここで created へ進める）。適用記録は保持する。
            if not state or state["base_sha"] != base_sha \
                    or state["phase"] == "creating":
                applied = state["applied"] if state \
                    and state["base_sha"] == base_sha else {}
                self._write_job_state(job_id, base_sha, "created",
                                      applied, {})
            return result("create_worktree", "succeeded", exit_code=0,
                          target_sha=head,
                          data={"worktree": str(dest), "head_sha": head,
                                "duplicate": True})
        known = {}
        if state and state["base_sha"] == base_sha:
            known = {**state["applied"], **state["pending"]}
        if known and all(known.get(path) == digest
                         for path, digest in dirty.items()):
            # 自分の適用済み・適用中内容だけが汚れている。再開列の
            # 先頭で create を再実行しても、適用を巻き戻さない。
            return result("create_worktree", "succeeded", exit_code=0,
                          target_sha=head,
                          data={"worktree": str(dest), "head_sha": head,
                                "duplicate": True})
        if own_creating and not known:
            # 作成完了を一度も報告していない残骸（部分チェック
            # アウト）。掃除して作り直すのが安全な再開になる。
            self._cleanup_partial_worktree(dest)
            return None
        raise Refused(
            "Worktree already exists for this job_id with changes "
            "that are not recorded for this job; refusing to reuse "
            "or discard them")

    def _cleanup_partial_worktree(self, dest):
        # 失敗時に残った部分的な worktree を掃除する。対象は隔離ルート
        # 直下のジョブ用ディレクトリに限る（検証済み job_id 由来）。
        try:
            if dest.is_symlink():
                dest.unlink()
            elif dest.exists():
                self.git(self.root, "worktree", "remove", "--force",
                         str(dest), timeout=120)
                if dest.exists() and not dest.is_symlink():
                    shutil.rmtree(dest, ignore_errors=True)
            self.git(self.root, "worktree", "prune", timeout=60)
        except OSError:
            pass  # 掃除失敗でも元のエラーを優先して報告する

    def _require_worktree(self, req):
        dest = self.worktree_path(req.get("job_id"))
        if not dest.is_dir() or not (dest / ".git").exists():
            raise Refused("Worktree does not exist for this job_id", "remote_error")
        return dest

    def op_apply_files(self, req):
        dest = self._require_worktree(req)
        lock_file = self._acquire_job_lock(req["job_id"])
        try:
            return self._apply_files_locked(req, dest)
        finally:
            self._release_job_lock(lock_file)

    def _apply_files_locked(self, req, dest):
        job_id = req["job_id"]
        base_sha = req.get("base_sha")
        head = self.head_sha(dest)
        if base_sha != head:
            # 基準SHA固定: repo_stateで固定した基準と違えば適用しない。
            raise Refused("Base SHA mismatch: worktree HEAD is " + head,
                          "base_mismatch")
        files = req.get("files") or []
        if not 1 <= len(files) <= MAX_FILES:
            raise Refused("apply_files needs 1-%d files" % MAX_FILES, "validation")
        state = self._read_job_state(job_id)
        if state and state["base_sha"] != base_sha:
            raise Refused(
                "Job state is recorded for a different base SHA",
                "base_mismatch")
        prepared, already, seen = [], {}, set()
        for item in files:
            rel = validate_rel(item.get("path"))
            if rel in seen:
                # 同一パスの重複は適用結果が曖昧になるため拒否する。
                raise Refused("Duplicate file in apply_files: " + rel,
                              "validation")
            seen.add(rel)
            content = item.get("content")
            if not isinstance(content, str):
                raise Refused("apply_files needs content for: " + rel, "validation")
            raw = content.encode("utf-8")
            if len(raw) > MAX_FILE_BYTES:
                raise Refused("File exceeds %d bytes: %s" % (MAX_FILE_BYTES, rel))
            digest = hashlib.sha256(raw).hexdigest()
            if item.get("sha256") != digest:
                raise Refused("Content hash mismatch for: " + rel, "base_mismatch")
            target = resolve_within(dest, rel)
            # 冪等判定: 現在内容が適用後内容と一致すれば適用済みと
            # して飛ばす。再実行・部分適用からの再開で二重に書か
            # ないための要であり、結果状態は同一なので安全である。
            current = target.read_bytes() if target.is_file() else None
            if current is not None \
                    and hashlib.sha256(current).hexdigest() == digest:
                already[rel] = digest
                continue
            # 未適用分は従来通り適用前ハッシュを全件先に検証する。
            # 適用前でも適用後でもない内容は、他者の変更として拒否。
            if item.get("expect_absent"):
                if target.exists():
                    raise Refused("Expected absent but exists: " + rel, "base_mismatch")
                original = None
            else:
                expected = item.get("expected_sha256")
                if not expected or current is None:
                    raise Refused("Expected existing file missing: " + rel,
                                  "base_mismatch")
                original = current
                if hashlib.sha256(original).hexdigest() != expected:
                    raise Refused("Pre-apply hash mismatch: " + rel, "base_mismatch")
            # 置換で実行権限等を失わないよう、適用前の mode を保持する。
            mode = target.stat().st_mode & 0o777 if original is not None else None
            prepared.append((rel, target, raw, original, mode))
        hashes = dict(already)
        pending = {rel: hashlib.sha256(raw).hexdigest()
                   for rel, _t, raw, _o, _m in prepared}
        recorded = dict(state["applied"]) if state else {}
        if not prepared:
            # 全件適用済み。記録が追いついていなければここで確定
            # させる（書けない場合は成功と言わない）。
            if state is None or state["phase"] != "applied" \
                    or any(recorded.get(k) != v for k, v in hashes.items()):
                recorded.update(hashes)
                self._write_job_state(job_id, base_sha, "applied",
                                      recorded, {})
            return result("apply_files", "succeeded", exit_code=0,
                          target_sha=head, file_hashes=hashes,
                          data={"applied": sorted(hashes),
                                "already_applied": sorted(already),
                                "duplicate": True})
        # 書く前に意図（applying＋適用予定ハッシュ）を記録する。
        # 中断しても再開列の create が「自分の適用中内容」と判定
        # でき、apply 再実行は残りだけを適用する。
        self._write_job_state(job_id, base_sha, "applying",
                              {**recorded, **already}, pending)
        attempted, created_dirs = [], []
        try:
            for rel, target, raw, original, mode in prepared:
                attempted.append((rel, target, original, mode))
                missing = []
                parent = target.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                target.parent.mkdir(parents=True, exist_ok=True)
                created_dirs.extend(missing)
                resolve_within(dest, rel)  # mkdir後にリンク差し替えがないか再確認
                self._atomic_replace(target, raw, mode)
                hashes[rel] = hashlib.sha256(raw).hexdigest()
        except Refused as e:
            note = self._rollback_apply(attempted, created_dirs)
            raise Refused(str(e) + note, e.kind)
        except OSError as e:
            # ディスク不足等で途中失敗したら全件戻し、部分適用を残さない。
            note = self._rollback_apply(attempted, created_dirs)
            raise Refused("apply_files failed mid-write (%s)%s" % (e, note),
                          "remote_error")
        recorded.update(hashes)
        # 完了記録が書けない場合は成功と言わない。再実行すれば
        # 全件適用済みとして記録だけを確定し直せる。
        self._write_job_state(job_id, base_sha, "applied", recorded, {})
        return result("apply_files", "succeeded", exit_code=0,
                      target_sha=head, file_hashes=hashes,
                      data={"applied": sorted(hashes),
                            "already_applied": sorted(already),
                            "duplicate": bool(already)})

    @staticmethod
    def _atomic_replace(target, raw, mode):
        # 予測可能な一時名は事前に symlink を置かれると外部ファイルを
        # 上書きするため、mkstemp（O_EXCL・ランダム名）で作る。置換前に
        # mode を合わせ、実行権限等を失わせない。新規ファイルは従来の
        # write_bytes 相当（0666 & ~umask）にする。
        fd, tmp_name = tempfile.mkstemp(dir=str(target.parent),
                                        prefix=".las-tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            if mode is None:
                current_umask = os.umask(0)
                os.umask(current_umask)
                mode = 0o666 & ~current_umask
            os.chmod(tmp_name, mode)
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    @classmethod
    def _rollback_apply(cls, attempted, created_dirs):
        # 適用済み・適用中ファイルを適用前内容へ戻す（新規作成分は削除）。
        errors = []
        for rel, target, original, mode in reversed(attempted):
            try:
                if not target.parent.is_dir():
                    continue  # 書込に到達していない（親作成で失敗等）
                if original is None:
                    target.unlink(missing_ok=True)
                else:
                    cls._atomic_replace(target, original, mode)
            except OSError as e:
                errors.append("%s: %s" % (rel, e))
        for directory in sorted(set(created_dirs),
                                key=lambda p: len(p.parts), reverse=True):
            try:
                directory.rmdir()  # 空の場合のみ消える
            except OSError:
                pass
        if errors:
            return "; rollback incomplete (%s)" % "; ".join(errors)[:300]
        return "; rolled back to pre-apply state"

'''
