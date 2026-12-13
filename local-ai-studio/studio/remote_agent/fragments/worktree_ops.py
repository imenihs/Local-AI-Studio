"""対象PC側エージェント断片: 隔離worktreeの作成とファイル適用。

役割:
- 基準SHAからdetached worktreeを作る。既存作業ツリーには一切
  書かず、書き込みはこの独立worktree内のみである。作成に失敗
  したら部分的にできたものを掃除し、再試行できる状態に戻す。
- apply_files は基準SHA固定（worktreeのHEADと一致しなければ
  適用しない）と、全ファイルの適用前ハッシュ検証を先に行う。
  書き込み途中で失敗したら全件を適用前へ戻し、部分適用を
  残さない。

注意: Agentのメソッドとして連結される断片であり、単体実行用
ではない。script.py が固定順序で連結する。
"""

WORKTREE_OPS = r'''    # --- isolated worktree operations -------------------------------------
    def op_create_worktree(self, req):
        # 既存作業ツリー不変: 別ディレクトリに detached worktree を作る。
        base_sha = req.get("base_sha")
        if not isinstance(base_sha, str) or not SHA_RE.match(base_sha):
            raise Refused("create_worktree requires a full base_sha", "base_mismatch")
        dest = self.worktree_path(req.get("job_id"))
        if dest.exists() or dest.is_symlink():
            raise Refused("Worktree already exists for this job_id")
        self.worktree_root.mkdir(parents=True, exist_ok=True)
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
        return result("create_worktree", "succeeded", exit_code=0,
                      target_sha=head,
                      data={"worktree": str(dest), "head_sha": head})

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
        base_sha = req.get("base_sha")
        head = self.head_sha(dest)
        if base_sha != head:
            # 基準SHA固定: repo_stateで固定した基準と違えば適用しない。
            raise Refused("Base SHA mismatch: worktree HEAD is " + head,
                          "base_mismatch")
        files = req.get("files") or []
        if not 1 <= len(files) <= MAX_FILES:
            raise Refused("apply_files needs 1-%d files" % MAX_FILES, "validation")
        prepared = []
        for item in files:
            rel = validate_rel(item.get("path"))
            content = item.get("content")
            if not isinstance(content, str):
                raise Refused("apply_files needs content for: " + rel, "validation")
            raw = content.encode("utf-8")
            if len(raw) > MAX_FILE_BYTES:
                raise Refused("File exceeds %d bytes: %s" % (MAX_FILE_BYTES, rel))
            if item.get("sha256") != hashlib.sha256(raw).hexdigest():
                raise Refused("Content hash mismatch for: " + rel, "base_mismatch")
            target = resolve_within(dest, rel)
            # 全ファイルの適用前ハッシュを先に検証し、部分適用を残さない。
            # 書込途中の失敗に備え、適用前内容も保持しておく（最大8件）。
            if item.get("expect_absent"):
                if target.exists():
                    raise Refused("Expected absent but exists: " + rel, "base_mismatch")
                original = None
            else:
                expected = item.get("expected_sha256")
                if not expected or not target.is_file():
                    raise Refused("Expected existing file missing: " + rel,
                                  "base_mismatch")
                original = target.read_bytes()
                if hashlib.sha256(original).hexdigest() != expected:
                    raise Refused("Pre-apply hash mismatch: " + rel, "base_mismatch")
            # 置換で実行権限等を失わないよう、適用前の mode を保持する。
            mode = target.stat().st_mode & 0o777 if original is not None else None
            prepared.append((rel, target, raw, original, mode))
        hashes, attempted, created_dirs = {}, [], []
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
        return result("apply_files", "succeeded", exit_code=0,
                      target_sha=head, file_hashes=hashes,
                      data={"applied": sorted(hashes)})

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
