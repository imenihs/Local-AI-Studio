"""Remote-side fixed-operation agent script (design 4.2, option A-1/A-2 hybrid).

``REMOTE_AGENT_SCRIPT`` is a self-contained Python program (standard library
only) that runs on the target PC. It is delivered in one of two ways:

- stdin mode (default): the executor sends ``AGENT_CONFIG_JSON`` +
  ``REQUEST_JSON`` assignments followed by this script to ``ssh host
  python3 -``. The values are embedded with ``repr()`` escaping, so request
  data can never break out into code, and no shell ever sees it.
- forced-command mode: this script, with the config assignment prepended,
  is pinned on the target PC behind an ``authorized_keys`` ``command=``
  restriction; the executor then sends only the request JSON on stdin.

Either way the agent re-validates everything itself (fixed operation set,
relative paths, secret files, symlink escapes, pinned base SHA, fixed test
profiles). It never trusts the caller: a compromised or buggy client still
cannot reach arbitrary shell, the existing working tree, or secret files.

日本語メモ: 対象PC側で動く固定操作エージェント。クライアント側の検証に
頼らず、ここでも全入力を再検証する（多層防御）。既存作業ツリーには
一切書かず、書込は基準SHAから作った独立worktree内のみ。
"""

REMOTE_AGENT_SCRIPT = r'''
# Local AI Studio remote fixed-operation agent (stdlib only).
# 固定操作のみ実行する。任意シェル・既存作業ツリー書込・秘密ファイル
# アクセスは、呼び出し元が何を送ってきてもここで拒否する。
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

MAX_FILES = 8
MAX_FILE_BYTES = 200000
MAX_LIST_FILES = 500
MAX_LOG_CHARS = 12000
MAX_DIFF_CHARS = 60000
INSTRUCTION_NAMES = ("CLAUDE.md", "AGENTS.md", "Agents.md")
DENY_PARTS = {".git", ".ssh", "runtime", "backup", "ollama", ".venv", "venv",
              "secrets", "credentials", ".localai-work", "__pycache__",
              "node_modules"}
DENY_NAMES = {"api-key.txt", "config.json", "config.local.json",
              "chats.sqlite3", ".netrc", ".npmrc", ".pypirc"}
DENY_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".sqlite3", ".sqlite3-wal",
                 ".sqlite3-shm", ".sqlite3-journal", ".keystore")
SECRET_NAME = re.compile(r"(secret|credential|password|api[-_]?key)", re.I)
KEY_FILE = re.compile(r"^id_(rsa|ed25519|ecdsa|dsa)(\..*)?$", re.I)
JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
SHELLS = {"sh", "bash", "zsh", "fish", "cmd", "cmd.exe", "powershell",
          "powershell.exe", "pwsh", "pwsh.exe"}
OPERATIONS = {"probe", "repo_state", "read_instructions", "list_files",
              "read_files", "create_worktree", "apply_files", "run_checks",
              "collect_diff", "remove_worktree", "cancel_checks"}
SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "<redacted-private-key>"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer <redacted>"),
    (re.compile(r"(?i)\b(api[-_]?key|access[-_]?token|auth[-_]?token|token|secret|"
                r"password|passwd|credential|private[-_]?key)\b(\s*[:=]\s*)"
                r"(\"[^\"]*\"|'[^']*'|\S+)"), r"\1\2<redacted>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "<redacted>"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "<redacted>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<redacted>"),
]


class Refused(Exception):
    def __init__(self, message, kind="refused"):
        super().__init__(message)
        self.kind = kind


def mask(text):
    # ログ・エラーに秘密らしき文字列を残さない（SHAは束縛用なので残す）。
    out = str(text or "")
    for pattern, replacement in SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def result(op, status, exit_code=None, target_sha=None, file_hashes=None,
           log="", error_kind=None, error_message=None, data=None):
    log = mask(log)
    truncated = len(log) > MAX_LOG_CHARS
    return {"operation": op, "status": status, "exit_code": exit_code,
            "duration_ms": None, "target_sha": target_sha,
            "file_hashes": file_hashes or {}, "log": log[-MAX_LOG_CHARS:],
            "log_truncated": truncated, "error_kind": error_kind,
            "error_message": mask(error_message)[:1000] if error_message else None,
            "data": data or {}}


def is_secret_path(path):
    p = PurePosixPath(str(path).replace("\\", "/"))
    name = p.name.lower()
    return (any(part.lower() in DENY_PARTS for part in p.parts)
            or name in DENY_NAMES or name.endswith(DENY_SUFFIXES)
            or name.startswith(".env") or bool(KEY_FILE.match(name))
            or bool(SECRET_NAME.search(name)))


def validate_rel(path):
    # 相対POSIXパスのみ。絶対パス・..・ドライブ・オプション風先頭-を拒否。
    if not isinstance(path, str) or not path or len(path) > 400:
        raise Refused("Each path must be a non-empty string", "validation")
    if "\\" in path or "//" in path or path.startswith("./") or "/./" in path or path.endswith("/.") or "\x00" in path or any(ord(c) < 0x20 for c in path):
        raise Refused("Paths must be plain POSIX relative paths: " + path, "validation")
    p = PurePosixPath(path)
    if (p.is_absolute() or ":" in path.split("/")[0] or path.startswith("-")
            or any(part in ("", ".", "..") for part in p.parts)):
        raise Refused("Paths must be relative, without .. or options: " + path,
                      "validation")
    if is_secret_path(path):
        raise Refused("Refusing secret, runtime or generated file: " + path)
    return str(p)


def resolve_within(root, rel):
    # シンボリックリンク経由の作業ルート外脱出を、経路の各要素で拒否する。
    rel = validate_rel(rel)
    root = Path(root).resolve()
    current = root
    for part in PurePosixPath(rel).parts:
        current = current / part
        if current.is_symlink():
            raise Refused("Refusing symbolic link in path: " + rel)
    resolved = (root / rel).resolve()
    if resolved != root and root not in resolved.parents:
        raise Refused("Path escapes the working root: " + rel)
    return resolved


def clean_env():
    # 認証情報を子プロセスへ渡さない。gitの対話プロンプトも無効化する。
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def run_argv(argv, cwd=None, timeout=60):
    # argv配列のみ・シェル解釈なし。固定操作の土台。
    try:
        proc = subprocess.run(argv, cwd=str(cwd) if cwd else None,
                              capture_output=True, timeout=timeout,
                              env=clean_env())
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        err = (e.stderr or b"").decode("utf-8", "replace")
        return None, out, err + "\n<timeout>"
    return (proc.returncode, proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"))


class Agent:
    def __init__(self, config):
        # 設定は対象PC側に固定されたもの（forced command）か、ローカル
        # 設定所有者が組み立てたもの。ジョブやモデルは変更できない。
        self.root = Path(config["remote_root"]).resolve()
        self.worktree_root = Path(config["worktree_root"]).resolve()
        self.profiles = config.get("test_profiles") or {}

    def git(self, root, *args, timeout=60):
        # hooks無効化: リポジトリ側フック（任意コード）を踏まないため。
        return run_argv(["git", "-C", str(root), "-c", "core.hooksPath=/dev/null",
                         "-c", "core.quotepath=false", *args], timeout=timeout)

    def worktree_path(self, job_id):
        if not isinstance(job_id, str) or not JOB_ID.match(job_id):
            raise Refused("job_id must be 1-64 chars of [A-Za-z0-9_-]", "validation")
        return self.worktree_root / job_id

    def head_sha(self, root):
        rc, out, err = self.git(root, "rev-parse", "HEAD")
        if rc != 0:
            raise Refused("git rev-parse HEAD failed: " + err.strip()[:400],
                          "remote_error")
        return out.strip()

    # --- read-only operations -------------------------------------------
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
        sub = (req.get("params") or {}).get("directory")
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

    def op_read_files(self, req):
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

    # --- isolated worktree operations -------------------------------------
    def op_create_worktree(self, req):
        # 既存作業ツリー不変: 別ディレクトリに detached worktree を作る。
        base_sha = req.get("base_sha")
        if not isinstance(base_sha, str) or not SHA_RE.match(base_sha):
            raise Refused("create_worktree requires a full base_sha", "base_mismatch")
        dest = self.worktree_path(req.get("job_id"))
        if dest.exists():
            raise Refused("Worktree already exists for this job_id")
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        rc, out, err = self.git(self.root, "worktree", "add", "--detach",
                                str(dest), base_sha, timeout=300)
        if rc != 0:
            raise Refused("git worktree add failed: " + err.strip()[:600],
                          "remote_error")
        head = self.head_sha(dest)
        rc, status, _ = self.git(dest, "status", "--porcelain")
        if head != base_sha or status.strip():
            # 基準と違う・クリーンでない隔離領域は使わせない。
            self.git(self.root, "worktree", "remove", "--force", str(dest))
            raise Refused("Worktree HEAD/clean check failed", "base_mismatch")
        return result("create_worktree", "succeeded", exit_code=0,
                      target_sha=head,
                      data={"worktree": str(dest), "head_sha": head})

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
            if item.get("expect_absent"):
                if target.exists():
                    raise Refused("Expected absent but exists: " + rel, "base_mismatch")
            else:
                expected = item.get("expected_sha256")
                if not expected or not target.is_file():
                    raise Refused("Expected existing file missing: " + rel,
                                  "base_mismatch")
                actual = hashlib.sha256(target.read_bytes()).hexdigest()
                if actual != expected:
                    raise Refused("Pre-apply hash mismatch: " + rel, "base_mismatch")
            prepared.append((rel, target, raw))
        hashes = {}
        for rel, target, raw in prepared:
            target.parent.mkdir(parents=True, exist_ok=True)
            resolve_within(dest, rel)  # mkdir後にリンク差し替えがないか再確認
            tmp = target.with_name(target.name + ".las-tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, target)
            hashes[rel] = hashlib.sha256(raw).hexdigest()
        return result("apply_files", "succeeded", exit_code=0,
                      target_sha=head, file_hashes=hashes,
                      data={"applied": sorted(hashes)})

    def _validate_profile(self, name, dest):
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

    def op_run_checks(self, req):
        dest = self._require_worktree(req)
        name = (req.get("params") or {}).get("profile")
        if not isinstance(name, str) or not JOB_ID.match(name):
            raise Refused("run_checks requires a profile name", "validation")
        commands, timeout = self._validate_profile(name, dest)
        head = self.head_sha(dest)
        pid_file = self.worktree_root / (".las-check-" + req["job_id"] + ".json")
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
            pid_file.write_text(json.dumps({"pid": proc.pid, "argv0": argv[0]}),
                                encoding="utf-8")
            try:
                out, _ = proc.communicate(timeout=remaining)
                last_rc = proc.returncode
                logs.append("$ " + " ".join(argv) + "\n"
                            + out.decode("utf-8", "replace"))
            except subprocess.TimeoutExpired:
                self._kill_group(proc.pid)
                out, _ = proc.communicate()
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

    @staticmethod
    def _kill_group(pid):
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def op_cancel_checks(self, req):
        self.worktree_path(req.get("job_id"))  # job_id検証
        pid_file = self.worktree_root / (".las-check-" + req["job_id"] + ".json")
        if not pid_file.is_file():
            # 止めるものが無い＝未実施。成功とは言わない。
            return result("cancel_checks", "not_executed",
                          error_message="No running checks for this job_id")
        try:
            pid = int(json.loads(pid_file.read_text(encoding="utf-8"))["pid"])
        except (ValueError, KeyError, OSError):
            pid_file.unlink(missing_ok=True)
            return result("cancel_checks", "not_executed",
                          error_message="Stale check pid file removed")
        self._kill_group(pid)
        pid_file.unlink(missing_ok=True)
        return result("cancel_checks", "succeeded", exit_code=0,
                      data={"stopped_pid": pid})

    def op_collect_diff(self, req):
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
        if not dest.exists():
            return result("remove_worktree", "not_executed",
                          error_message="Worktree does not exist")
        # 破棄対象が隔離ルート直下のジョブ用ディレクトリであることを確認。
        if dest.parent.resolve() != self.worktree_root or dest.is_symlink():
            raise Refused("Refusing to remove unexpected path")
        rc, out, err = self.git(self.root, "worktree", "remove", "--force",
                                str(dest), timeout=120)
        if rc != 0:
            raise Refused("git worktree remove failed: " + err.strip()[:600],
                          "remote_error")
        self.git(self.root, "worktree", "prune")
        return result("remove_worktree", "succeeded", exit_code=0,
                      data={"removed": str(dest)})


def main():
    started = time.monotonic()
    op = "probe"
    try:
        config = json.loads(globals()["AGENT_CONFIG_JSON"])
        raw_request = globals().get("REQUEST_JSON")
        if raw_request is None:
            # forced command方式: 標準入力のJSONだけを受け取る。
            raw_request = sys.stdin.read()
        req = json.loads(raw_request)
        if not isinstance(req, dict):
            raise Refused("Request must be a JSON object", "validation")
        op = req.get("operation")
        if op not in OPERATIONS:
            # 固定操作以外は存在しないものとして拒否する。
            raise Refused("Unknown operation: %r" % (op,), "refused")
        for key in ("command", "argv", "shell", "env"):
            if key in (req.get("params") or {}):
                raise Refused("Free-form %r is not allowed" % key)
        agent = Agent(config)
        out = getattr(agent, "op_" + op)(req)
    except Refused as e:
        out = result(op if op in OPERATIONS else "probe", "refused",
                     error_kind=e.kind, error_message=str(e))
        if op not in OPERATIONS:
            out["operation"] = str(op)
    except Exception as e:  # 想定外もJSONで返し、未実施を成功にしない
        out = result(op if op in OPERATIONS else "probe", "failed",
                     error_kind="remote_error",
                     error_message="%s: %s" % (type(e).__name__, e))
    out["duration_ms"] = int((time.monotonic() - started) * 1000)
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
