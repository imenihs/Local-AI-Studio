"""対象PC側エージェント断片: 読み取り専用操作。

役割:
- probe（環境確認）、repo_state（既存作業ツリーの状態）、
  read_instructions（対象プロジェクト自身の指示書）、
  list_files、read_files を担う。いずれも書き込みをしない。
- 既存作業ツリーの状態報告では、秘密ファイルは件数だけを出し
  名前自体を出さない。指示書やファイルの読み取りは
  path_safety.py の検証を通し、サイズ上限とハッシュを付ける。

注意: Agentのメソッドとして連結される断片であり、単体実行用
ではない。script.py が固定順序で連結する。
"""

READ_OPS = r'''    # --- read-only operations -------------------------------------------
    def op_probe(self, req):
        data = {"os": platform.system(), "os_release": platform.release(),
                "python": platform.python_version(),
                "user": getpass.getuser(),
                "project_root_exists": self.root.is_dir(),
                "worktree_root_exists": self.worktree_root.is_dir()}
        for name in ("git", "php"):
            exe = shutil.which(name)
            if not exe:
                data[name] = None
                continue
            rc, out, err = run_argv([exe, "--version"], timeout=15)
            data[name] = (out or err).strip().splitlines()[0][:200] if (out or err) else None
        return result("probe", "succeeded", exit_code=0, data=data)

    def op_repo_state(self, req):
        if not self.root.is_dir():
            raise Refused("Project root does not exist", "remote_error")
        head = self.head_sha(self.root)
        rc, branch, _ = self.git(self.root, "branch", "--show-current")
        rc, status, err = self.git(self.root, "status", "--porcelain=v1",
                                   "-z", "--untracked-files=all")
        if rc != 0:
            raise Refused("git status failed: " + err.strip()[:400], "remote_error")
        changed, secret_count = [], 0
        for entry in status.split("\0"):
            if len(entry) > 3:
                path = entry[3:]
                if is_secret_path(path):
                    secret_count += 1  # 秘密ファイル名自体も出さない
                elif len(changed) < 100:
                    changed.append(path)
        rc, worktrees, _ = self.git(self.root, "worktree", "list", "--porcelain")
        data = {"branch": branch.strip() or None, "head_sha": head,
                "dirty": bool(changed or secret_count),
                "changed_paths": changed, "changed_secret_count": secret_count,
                "worktrees": [line.split(" ", 1)[1] for line in worktrees.splitlines()
                              if line.startswith("worktree ")]}
        return result("repo_state", "succeeded", exit_code=0,
                      target_sha=head, data=data)

    def op_read_instructions(self, req):
        # 対象プロジェクト自身の指示書を読むだけ。書き換えはしない。
        paths = [validate_rel(p) for p in (req.get("params") or {}).get("paths") or []]
        dirs = {PurePosixPath(".")}
        for name in paths:
            parent = PurePosixPath(name).parent
            while str(parent) not in (".", ""):
                dirs.add(parent)
                parent = parent.parent
        found, hashes, budget = [], {}, 48000
        for directory in sorted(dirs, key=lambda p: (len(p.parts), p.as_posix())):
            for name in INSTRUCTION_NAMES:
                rel = name if str(directory) == "." else (directory / name).as_posix()
                if is_secret_path(rel):
                    continue
                path = self.root / rel
                if path.is_symlink() or not path.is_file():
                    continue
                resolve_within(self.root, rel)
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                text = raw[:64000].decode("utf-8", "replace")
                truncated = len(raw) > 64000 or len(text) > budget
                text = text[:max(0, budget)]
                budget -= len(text)
                found.append({"path": rel, "content": text, "sha256": digest,
                              "bytes": len(raw), "truncated": truncated})
                hashes[rel] = digest
        return result("read_instructions", "succeeded", exit_code=0,
                      file_hashes=hashes,
                      data={"files": found, "missing": not found})

    def op_list_files(self, req):
        params = req.get("params") or {}
        if set(params) - {"directory", "contains"}:
            raise Refused("list_files accepts directory and contains only", "validation")
        sub = params.get("directory")
        if "contains" in params:
            terms = params["contains"]
            if not isinstance(terms, list) or not 1 <= len(terms) <= 4 or any(
                    not isinstance(t, str) or not 2 <= len(t.strip()) <= 64 or not t.isprintable()
                    for t in terms):
                raise Refused("Invalid literal search", "validation")
            return self.search_sources(sub, terms)
        base = resolve_within(self.root, sub) if sub else self.root
        if not base.is_dir():
            raise Refused("Directory does not exist", "validation")
        files = []
        for dirname, dirs, names in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d.lower() not in DENY_PARTS
                             and not (Path(dirname) / d).is_symlink())
            for name in sorted(names):
                path = Path(dirname) / name
                rel = path.relative_to(self.root).as_posix()
                if path.is_symlink() or is_secret_path(rel):
                    continue
                files.append(rel)
                if len(files) >= MAX_LIST_FILES:
                    return result("list_files", "succeeded", exit_code=0,
                                  data={"files": files, "truncated": True})
        return result("list_files", "succeeded", exit_code=0,
                      data={"files": files, "truncated": False})

    def search_sources(self, sub, terms):
        # Return only matching names. Read selected files separately through op_read_files.
        base = resolve_within(self.root, sub) if sub else self.root
        if not base.is_dir():
            raise Refused("Directory does not exist", "validation")
        hits, scanned, total, skipped = [], 0, 0, 0
        controls = []
        ignored = DENY_PARTS | {"vendor", "dist", "build", "storage", "coverage", ".next"}
        def done(limit):
            return result("list_files", "succeeded", exit_code=0, data={
                "files": hits, "truncated": limit, "scanned": scanned, "skipped": skipped,
                "literal_search": True, "controls": controls})
        for dirname, dirs, names in os.walk(base, followlinks=False):
            dirs[:] = sorted((d for d in dirs if d.lower() not in ignored
                              and not d.startswith(".") and not (Path(dirname)/d).is_symlink()),
                             key=lambda d: (d.lower() not in ("resources","views","src","templates","app"), d))
            for name in sorted(names):
                path = Path(dirname)/name
                rel = path.relative_to(self.root).as_posix()
                if (path.suffix.lower() not in {".php",".html",".vue",".ts",".js",".jsx",".tsx",
                        ".svelte",".py",".rb",".erb",".go",".java",".cs",".razor",".md",".twig"}
                        or is_secret_path(rel) or path.is_symlink() or name.endswith(".min.js")):
                    continue
                if scanned >= 4000 or total >= 24000000 or len(hits) >= 120:
                    return done(True)
                scanned += 1
                try:
                    source = resolve_within(self.root, rel)
                    if not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
                        skipped += 1
                        continue
                    with source.open("rb") as stream:
                        raw = stream.read(MAX_FILE_BYTES + 1)
                    total += len(raw)
                    body = raw.decode("utf-8")
                    if len(raw) <= MAX_FILE_BYTES and any(t in body for t in terms):
                        hits.append(rel)
                        if any(">"+term+"</a>" in body or ">"+term+"</button>" in body for term in terms):
                            controls.append(rel)
                except (OSError, UnicodeError, Refused):
                    skipped += 1
        return done(False)

    def op_read_files(self, req):
        if set(req.get("params") or {}) - {"paths"}:
            raise Refused("read_files accepts paths only", "validation")
        paths = (req.get("params") or {}).get("paths") or []
        if not paths or len(paths) > MAX_FILES:
            raise Refused("read_files needs 1-%d paths" % MAX_FILES, "validation")
        files, hashes = [], {}
        for rel in paths:
            rel = validate_rel(rel)
            path = resolve_within(self.root, rel)
            if not path.is_file():
                # 新規予定ファイルの不存在確認として明示する。
                files.append({"path": rel, "exists": False, "content": None,
                              "sha256": None, "bytes": 0})
                continue
            raw = path.read_bytes()
            if len(raw) > MAX_FILE_BYTES:
                raise Refused("File exceeds %d bytes: %s" % (MAX_FILE_BYTES, rel))
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise Refused("File is not UTF-8 text: " + rel)
            digest = hashlib.sha256(raw).hexdigest()
            files.append({"path": rel, "exists": True, "content": text,
                          "sha256": digest, "bytes": len(raw)})
            hashes[rel] = digest
        return result("read_files", "succeeded", exit_code=0,
                      file_hashes=hashes, data={"files": files})

'''
