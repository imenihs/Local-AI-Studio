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

    def op_read_file_page(self, req):
        # T-14: バイト単位ページ取得。全文shaはストリーム計算し書込用
        # expected_sha256 と互換。転送はページのみで、続き位置を明示する。
        params = req.get("params") or {}
        if set(params) - {"path", "offset_bytes", "limit_bytes"}:
            raise Refused("read_file_page accepts path, offset_bytes, limit_bytes only", "validation")
        rel = validate_rel(params.get("path"))
        offset = params.get("offset_bytes", 0)
        limit = params.get("limit_bytes", 16384)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= MAX_PAGE_BYTES:
            raise Refused("Invalid offset_bytes/limit_bytes", "validation")
        path = resolve_within(self.root, rel)
        if not path.is_file():
            return result("read_file_page", "succeeded", exit_code=0, data={
                "path": rel, "exists": False, "content": None, "sha256": None,
                "total_bytes": 0, "offset_bytes": offset, "end_offset": offset,
                "next_offset": None, "eof": True})
        total = path.stat().st_size
        digest = hashlib.sha256()
        # 途中から読む場合も行番号を付けられるよう、手前の改行を数える。
        start_line, left = 1, offset
        with path.open("rb") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
                start_line += chunk[:left].count(b"\n")
                left -= min(left, len(chunk))
            stream.seek(offset)
            raw = stream.read(limit)
        if b"\x00" in raw:
            raise Refused("File is not UTF-8 text: " + rel)
        # UTF-8境界で切り、実終了位置を返す（途中切断を黙って行わない）。
        text = raw.decode("utf-8", "ignore")
        used = len(text.encode("utf-8"))
        end_offset = offset + used
        eof = end_offset >= total
        return result("read_file_page", "succeeded", exit_code=0,
                      file_hashes={rel: digest.hexdigest()},
                      data={"path": rel, "exists": True, "content": text,
                            "sha256": digest.hexdigest(),
                            "range_sha256": hashlib.sha256(raw[:used]).hexdigest(),
                            "total_bytes": total, "offset_bytes": offset,
                            "start_line": start_line,
                            "end_offset": end_offset,
                            "next_offset": None if eof else end_offset,
                            "eof": eof,
                            "how_to_continue": None if eof else
                            "offset_bytes=%d で続きを取得" % end_offset})

    def op_search_text(self, req):
        # T-14: リテラル全文検索。一致行・バイト位置・続きカーソルを返す。
        # 対象範囲は既存 list_files+contains と同じ境界（拡張子許可・
        # 秘密/symlink拒否）を維持し、境界を広げない。
        params = req.get("params") or {}
        if set(params) - {"terms", "directory", "max_hits", "cursor"}:
            raise Refused("search_text accepts terms, directory, max_hits, cursor only", "validation")
        terms = params.get("terms")
        if not isinstance(terms, list) or not 1 <= len(terms) <= 4 or any(
                not isinstance(t, str) or not 2 <= len(t.strip()) <= 64 or not t.isprintable()
                for t in terms):
            raise Refused("Invalid literal search", "validation")
        max_hits = params.get("max_hits", MAX_SEARCH_HITS)
        if type(max_hits) is not int or not 1 <= max_hits <= MAX_SEARCH_HITS:
            raise Refused("Invalid max_hits", "validation")
        cursor = params.get("cursor")
        cur_path, cur_offset = None, -1
        if cursor:
            cur_path, _, cur_off = str(cursor).rpartition(":")
            try:
                cur_offset = int(cur_off)
            except ValueError:
                raise Refused("Invalid cursor", "validation")
        sub = params.get("directory")
        base = resolve_within(self.root, sub) if sub else self.root
        if not base.is_dir():
            raise Refused("Directory does not exist", "validation")
        matches, scanned, total, skipped = [], 0, 0, 0
        ignored = DENY_PARTS | {"vendor", "dist", "build", "storage", "coverage", ".next"}
        truncated = False
        for dirname, dirs, names in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d.lower() not in ignored
                             and not d.startswith(".") and not (Path(dirname) / d).is_symlink())
            for name in sorted(names):
                path = Path(dirname) / name
                rel = path.relative_to(self.root).as_posix()
                if (path.suffix.lower() not in {".php", ".html", ".vue", ".ts", ".js", ".jsx", ".tsx",
                        ".svelte", ".py", ".rb", ".erb", ".go", ".java", ".cs", ".razor", ".md", ".twig"}
                        or is_secret_path(rel) or path.is_symlink() or name.endswith(".min.js")):
                    continue
                if scanned >= 4000 or total >= 24000000:
                    truncated = True
                    break
                scanned += 1
                try:
                    source = resolve_within(self.root, rel)
                    if not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
                        skipped += 1
                        continue
                    raw = source.read_bytes()
                    total += len(raw)
                    body = raw.decode("utf-8")
                except (OSError, UnicodeError, Refused):
                    skipped += 1
                    continue
                for term in terms:
                    pos = 0
                    while True:
                        idx = body.find(term, pos)
                        if idx < 0:
                            break
                        byte_offset = len(body[:idx].encode("utf-8"))
                        pos = idx + len(term)
                        if cur_path is not None and (rel < cur_path or
                                (rel == cur_path and byte_offset <= cur_offset)):
                            continue
                        line = body.count("\n", 0, idx) + 1
                        line_start = body.rfind("\n", 0, idx) + 1
                        line_end = body.find("\n", idx)
                        excerpt = body[line_start:line_end if line_end >= 0 else len(body)][:300]
                        matches.append({"path": rel, "line": line,
                                        "byte_offset": byte_offset,
                                        "term": term, "excerpt": mask(excerpt)})
                        if len(matches) >= max_hits:
                            truncated = True
                            break
                    if truncated:
                        break
                if truncated:
                    break
            if truncated:
                break
        matches.sort(key=lambda m: (m["path"], m["byte_offset"]))
        next_cursor = None
        if truncated and matches:
            last = matches[-1]
            next_cursor = "%s:%d" % (last["path"], last["byte_offset"])
        return result("search_text", "succeeded", exit_code=0, data={
            "matches": matches, "scanned_files": scanned,
            "scanned_bytes": total, "skipped": skipped,
            "truncated": truncated, "next_cursor": next_cursor})


'''
