"""対象PC側エージェント断片: 前文（定数・拒否・結果整形）。

役割:
- 固定操作の集合、上限値、秘密ファイル判定用の定数を定義する。
  対象PC側で動くスクリプトの冒頭であり、標準ライブラリのみを
  importする（対象PCへ追加配布物を持ち込まないため）。
- Refused（明示拒否）、mask（秘密らしき文字列のマスク）、
  result（結果JSONの共通形）をここに置く。どの操作も、成功・
  拒否・未実施をこの共通形で返し、未実施を成功と混同させない。

注意: このファイルは単体で実行するものではない。script.py が
断片を固定順序で連結し、単一スクリプトとして対象PCへ送る。
"""

PREAMBLE = r'''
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
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath

MAX_FILES = 8
MAX_FILE_BYTES = 200000
MAX_LIST_FILES = 500
MAX_LOG_CHARS = 12000
MAX_LOG_BYTES = MAX_LOG_CHARS * 2  # 検査出力の保持上限（末尾のみ、メモリ保護）
MAX_DIFF_CHARS = 60000
MAX_PAGE_BYTES = 65536  # T-14 ページ転送上限
MAX_SEARCH_HITS = 50    # T-14 検索返却上限
TERM_GRACE_SECONDS = 2.0    # SIGTERM後の猶予。過ぎたらSIGKILLへ上げる
KILL_GRACE_SECONDS = 2.0    # SIGKILL後の消滅確認の猶予
LOCK_STALE_SECONDS = 3600   # 壊れた検査ロックを stale とみなす経過時間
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
              "read_files", "read_file_page", "search_text",
              "create_worktree", "apply_files", "run_checks",
              "collect_diff", "remove_worktree", "cancel_checks",
              "cleanup_expired_worktrees"}
# worktree保持日数。設定（ローカルconfig由来）でのみ決まり、リクエスト
# からは指定できない。設定に無い旧forced-command構成では既定7日。
DEFAULT_WORKTREE_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 3650
# 最終更新時刻の走査上限。これを超えるworktreeは判定できないもの
# として消さない（安全側）。
CLEANUP_SCAN_LIMIT = 20000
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


'''
