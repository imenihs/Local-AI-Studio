# -*- coding: utf-8 -*-
"""DB・設定・承認待ち候補のバックアップ／検証／復旧（担当V, 2026-12-16）。

対象は allowlist 方式で固定する。秘密鍵（api-key.txt、runtime/keys 等）は
複写しない。復旧時は鍵を再発行する（docs/BACKUP_RESTORE.md 参照）。
config.local.json は設置固有設定のため含めるが、バックアップ先自体を
秘密情報として扱うこと（manifest にもその旨を記録する）。

- DB は sqlite3 の online backup API で複写し、複写側に
  PRAGMA integrity_check を通す。稼働中でも一貫した複写が取れる。
- 候補は複写した DB の dev_jobs で status='needs_review' のものだけ、
  manifest.json / promotion.json / candidate/ 配下を保全する。
  統合済み・失敗候補は git 履歴と DB の記録で足りるため含めない。
- manifest.json に全ファイルの SHA-256 とサイズを記録し、verify で
  再計算する。検証に通らないバックアップからは復旧しない。
- 作成は一時ディレクトリへ書いてから rename する（部分作成を
  完成品に見せない）。保持期限 prune は命名規則に一致する
  ディレクトリだけを対象にし、最新 keep_min 件は期限切れでも残す。
- 復旧は既定 dry-run。実行時は現行ファイルを .pre-restore-<時刻> へ
  退避してから置き換え、既存候補は上書きしない。アプリ停止中に
  実行すること（稼働中の DB 置換は行わない前提）。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

BACKUP_PREFIX = "localai-backup-"
_NAME_RE = re.compile(r"^localai-backup-(\d{8}-\d{6})(-\d+)?$")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
# 候補保全の上限。超えたら黙って切り捨てず、skipped として記録する。
MAX_CANDIDATE_FILES = 5000
MAX_CANDIDATE_BYTES = 200 * 1024 * 1024
DEFAULT_RETENTION_DAYS = 14
DEFAULT_KEEP_MIN = 3
_CONFIG_FILES = ("config.json", "config.local.json")
_DB_NAME = "chats.sqlite3"


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_db(path):
    """SQLite ファイルの integrity_check。'ok' でなければ例外。"""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        rows = [r[0] for r in conn.execute("PRAGMA integrity_check")]
    if rows != ["ok"]:
        raise ValueError(f"integrity_check failed for {path.name}: {rows[:3]}")


def _needs_review_ids(db_copy):
    """複写済み DB から承認待ちジョブ ID を読む。テーブル無しは空。"""
    with closing(sqlite3.connect(f"file:{db_copy}?mode=ro", uri=True)) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "dev_jobs" not in tables:
            return []
        return [r[0] for r in conn.execute(
            "SELECT id FROM dev_jobs WHERE status='needs_review' ORDER BY id")]


def _copy_candidate(base, job_id, dest_root, entries, skipped):
    """承認待ち候補1件を dest_root/candidates/<id>/ へ複写する。"""
    if not _JOB_ID_RE.match(job_id or ""):
        skipped.append({"candidate": str(job_id), "reason": "invalid job id"})
        return
    src = base / ".localai-work" / job_id
    if src.is_symlink() or not src.is_dir():
        skipped.append({"candidate": job_id, "reason": "candidate dir missing"})
        return
    targets = []
    for name in ("manifest.json", "promotion.json"):
        if (src / name).is_file() and not (src / name).is_symlink():
            targets.append(src / name)
    cand = src / "candidate"
    if cand.is_dir() and not cand.is_symlink():
        for path in sorted(cand.rglob("*")):
            if path.is_symlink():
                skipped.append({"candidate": job_id,
                                "reason": f"symlink skipped: {path.name}"})
            elif path.is_file():
                targets.append(path)
    total = sum(p.stat().st_size for p in targets)
    if len(targets) > MAX_CANDIDATE_FILES or total > MAX_CANDIDATE_BYTES:
        skipped.append({"candidate": job_id,
                        "reason": f"too large: {len(targets)} files, {total} bytes"})
        return
    for path in targets:
        rel = Path("candidates") / job_id / path.relative_to(src)
        out = dest_root / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out)
        entries.append({"path": rel.as_posix(), "size": out.stat().st_size,
                        "sha256": _sha256(out)})


def create_backup(base, dest_root, retention_days=DEFAULT_RETENTION_DAYS,
                  keep_min=DEFAULT_KEEP_MIN, now=None):
    """バックアップを作成し、検証してから確定する。結果 dict を返す。

    retention_days が None なら prune しない。検証失敗時は作成物を
    残さず例外を上げる（壊れたバックアップを完成品にしない）。
    """
    base, dest_root = Path(base), Path(dest_root)
    if not base.is_dir():
        raise ValueError(f"base not found: {base}")
    if dest_root.resolve() == base.resolve() or \
            dest_root.resolve().is_relative_to(base.resolve()):
        # アプリ配下へ置くと候補・git の対象と混ざるため拒否する。
        raise ValueError("backup destination must be outside the app directory")
    now = now or datetime.now()
    dest_root.mkdir(parents=True, exist_ok=True)
    name = BACKUP_PREFIX + now.strftime("%Y%m%d-%H%M%S")
    final = dest_root / name
    suffix = 2
    while final.exists():
        final = dest_root / f"{name}-{suffix}"
        suffix += 1
    tmp = dest_root / (final.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    entries, skipped = [], []
    try:
        db_src = base / _DB_NAME
        job_ids = []
        if db_src.is_file():
            db_out = tmp / _DB_NAME
            with closing(sqlite3.connect(f"file:{db_src}?mode=ro",
                                         uri=True)) as src_conn, \
                    closing(sqlite3.connect(db_out)) as dst_conn:
                src_conn.backup(dst_conn)
            _check_db(db_out)
            entries.append({"path": _DB_NAME, "size": db_out.stat().st_size,
                            "sha256": _sha256(db_out)})
            job_ids = _needs_review_ids(db_out)
        else:
            skipped.append({"candidate": None, "reason": "chats.sqlite3 missing"})
        for cfg in _CONFIG_FILES:
            src = base / cfg
            if src.is_file() and not src.is_symlink():
                # 壊れた設定をそのまま保全しても復旧できないため先に検証。
                json.loads(src.read_text(encoding="utf-8-sig"))
                shutil.copy2(src, tmp / cfg)
                entries.append({"path": cfg, "size": (tmp / cfg).stat().st_size,
                                "sha256": _sha256(tmp / cfg)})
            else:
                skipped.append({"candidate": None, "reason": f"{cfg} missing"})
        for job_id in job_ids:
            _copy_candidate(base, job_id, tmp, entries, skipped)
        manifest = {
            "format": 1,
            "created_at": now.isoformat(timespec="seconds"),
            "contains_local_config": any(e["path"] == "config.local.json"
                                         for e in entries),
            "secrets_included": False,
            "needs_review_candidates": job_ids,
            "skipped": skipped,
            "files": sorted(entries, key=lambda e: e["path"]),
        }
        (tmp / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8")
        verify_backup(tmp)  # 確定前に全検証。失敗したら下で破棄する。
        os.replace(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    pruned = []
    if retention_days is not None:
        pruned = prune_backups(dest_root, retention_days, keep_min, now=now)
    return {"backup": str(final), "files": len(entries),
            "candidates": job_ids, "skipped": skipped, "pruned": pruned}


def list_backups(dest_root):
    """命名規則に一致するバックアップを新しい順に返す。"""
    dest_root = Path(dest_root)
    if not dest_root.is_dir():
        return []
    found = []
    for path in dest_root.iterdir():
        match = _NAME_RE.match(path.name)
        if match and path.is_dir() and not path.is_symlink():
            try:
                stamp = datetime.strptime(match.group(1), "%Y%m%d-%H%M%S")
            except ValueError:
                continue
            found.append((stamp, path.name, path))
    return [p for _, _, p in sorted(found, reverse=True)]


def prune_backups(dest_root, retention_days=DEFAULT_RETENTION_DAYS,
                  keep_min=DEFAULT_KEEP_MIN, now=None):
    """保持期限を過ぎた古いバックアップだけ削除する。

    最新 keep_min 件は期限切れでも残す。命名規則外・リンク・
    未来日付は消さない。削除した名前のリストを返す。
    """
    if type(retention_days) is not int or not 1 <= retention_days <= 3650:
        raise ValueError("retention_days must be an integer in 1..3650")
    if type(keep_min) is not int or keep_min < 1:
        raise ValueError("keep_min must be a positive integer")
    now = now or datetime.now()
    cutoff = now - timedelta(days=retention_days)
    removed = []
    for path in list_backups(dest_root)[keep_min:]:
        stamp = datetime.strptime(_NAME_RE.match(path.name).group(1),
                                  "%Y%m%d-%H%M%S")
        if stamp >= cutoff:
            continue
        shutil.rmtree(path)
        removed.append(path.name)
    return removed


def verify_backup(backup_dir):
    """manifest のハッシュ・DB 整合性・設定 JSON を検証する。

    成功時は manifest dict を返す。失敗は ValueError。
    """
    backup_dir = Path(backup_dir)
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"manifest.json missing in {backup_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != 1 or not isinstance(manifest.get("files"), list):
        raise ValueError("unsupported backup manifest")
    root = backup_dir.resolve()
    for entry in manifest["files"]:
        rel = entry.get("path", "")
        path = (backup_dir / rel).resolve()
        if not path.is_relative_to(root) or rel.startswith(("/", "\\")):
            raise ValueError(f"manifest path escapes backup dir: {rel}")
        if not path.is_file():
            raise ValueError(f"missing file in backup: {rel}")
        if path.stat().st_size != entry.get("size") or \
                _sha256(path) != entry.get("sha256"):
            raise ValueError(f"hash/size mismatch: {rel}")
        if rel == _DB_NAME:
            _check_db(path)
        elif rel in _CONFIG_FILES:
            json.loads(path.read_text(encoding="utf-8-sig"))
    return manifest


def restore_backup(backup_dir, base, confirm=False, now=None):
    """バックアップから復旧する。confirm=False は計画表示のみ。

    実行時は現行 DB・設定を base/.pre-restore-<時刻>/ へ退避してから
    置き換える。候補は既存ディレクトリがある場合上書きせず skipped に
    記録する。アプリ停止中に実行すること。
    """
    backup_dir, base = Path(backup_dir), Path(base)
    manifest = verify_backup(backup_dir)  # 検証に通らないものは復旧しない
    if not base.is_dir():
        raise ValueError(f"base not found: {base}")
    plan = {"backup": str(backup_dir), "base": str(base),
            "created_at": manifest.get("created_at"),
            "restore": [], "skipped": [], "executed": False}
    cand_ids = sorted({Path(e["path"]).parts[1] for e in manifest["files"]
                       if e["path"].startswith("candidates/")
                       and len(Path(e["path"]).parts) > 2})
    for name in (_DB_NAME, *_CONFIG_FILES):
        if any(e["path"] == name for e in manifest["files"]):
            plan["restore"].append(name)
    for job_id in cand_ids:
        if (base / ".localai-work" / job_id).exists():
            plan["skipped"].append(
                {"candidate": job_id, "reason": "already exists, not overwritten"})
        else:
            plan["restore"].append(f"candidates/{job_id}")
    if not confirm:
        return plan
    now = now or datetime.now()
    safety = base / (".pre-restore-" + now.strftime("%Y%m%d-%H%M%S"))
    safety.mkdir(parents=True, exist_ok=False)
    for name in plan["restore"]:
        if name.startswith("candidates/"):
            continue
        current = base / name
        if current.is_file():
            shutil.copy2(current, safety / name)
        tmp = base / (name + ".restore-tmp")
        shutil.copy2(backup_dir / name, tmp)
        os.replace(tmp, current)
    for job_id in cand_ids:
        src = backup_dir / "candidates" / job_id
        dst = base / ".localai-work" / job_id
        if dst.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst)
    # 置換後の DB が壊れていないことを最後に確認する。
    if _DB_NAME in plan["restore"]:
        _check_db(base / _DB_NAME)
    plan["executed"] = True
    plan["safety_copy"] = str(safety)
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Local AI Studio backup / verify / restore "
                    "(see docs/BACKUP_RESTORE.md)")
    parser.add_argument("--base", default=str(Path(__file__).resolve().parent.parent),
                        help="app directory (default: local-ai-studio/)")
    parser.add_argument("--dest", required=True,
                        help="backup root directory (outside the app directory)")
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("create")
    create.add_argument("--retention-days", type=int,
                        default=DEFAULT_RETENTION_DAYS)
    create.add_argument("--keep-min", type=int, default=DEFAULT_KEEP_MIN)
    create.add_argument("--no-prune", action="store_true")
    sub.add_parser("list")
    verify = sub.add_parser("verify")
    verify.add_argument("backup")
    prune = sub.add_parser("prune")
    prune.add_argument("--retention-days", type=int,
                       default=DEFAULT_RETENTION_DAYS)
    prune.add_argument("--keep-min", type=int, default=DEFAULT_KEEP_MIN)
    restore = sub.add_parser("restore")
    restore.add_argument("backup")
    restore.add_argument("--confirm", action="store_true",
                         help="actually restore (stop the app first); "
                              "without it, only the plan is shown")
    args = parser.parse_args(argv)
    try:
        if args.action == "create":
            result = create_backup(
                args.base, args.dest,
                retention_days=None if args.no_prune else args.retention_days,
                keep_min=args.keep_min)
        elif args.action == "list":
            result = {"backups": [str(p) for p in list_backups(args.dest)]}
        elif args.action == "verify":
            manifest = verify_backup(args.backup)
            result = {"ok": True, "created_at": manifest.get("created_at"),
                      "files": len(manifest["files"])}
        elif args.action == "prune":
            result = {"pruned": prune_backups(args.dest, args.retention_days,
                                              args.keep_min)}
        else:
            result = restore_backup(args.backup, args.base,
                                    confirm=args.confirm)
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
