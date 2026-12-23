# -*- coding: utf-8 -*-
"""DB・設定・承認待ち候補のバックアップ／検証／復旧（担当V, 2026-12-16）。

対象は allowlist 方式で固定する。秘密鍵（api-key.txt、runtime/keys 等）は
複写しない。復旧時は鍵を再発行する（docs/利用説明/バックアップと復旧.md 参照）。
config.local.json は設置固有設定のため含めるが、バックアップ先自体を
秘密情報として扱うこと（manifest にもその旨を記録する）。

- DB は sqlite3 の online backup API で複写し、複写側に
  PRAGMA integrity_check を通す。稼働中でも一貫した複写が取れる。
- 候補は、まだ判断が済んでいないもの（承認待ちと、元のファイルが変わって
  反映できない古い候補）だけ、manifest.json / promotion.json / candidate/
  配下を保全する。DB の status は反映・却下の後も needs_review のままなので、
  画面と同じ分類（jobs/store.py）で見分ける。反映済み・却下済みは git 履歴と
  DB の記録で足りる。反映済みは、復旧後に承認待ちへ戻って見えないよう
  promotion.json だけを含める。
- manifest.json に全ファイルの SHA-256 とサイズを記録し、verify で
  再計算する。検証に通らないバックアップからは復旧しない。
- 作成は一時ディレクトリへ書いてから rename する（部分作成を
  完成品に見せない）。保持期限 prune は命名規則に一致する
  ディレクトリだけを対象にし、最新 keep_min 件は期限切れでも残す。
- 容量の上限（max_total_gb）を超えたら、期限内でも古い順に消す。最新の1件は
  必ず残す。際限なく増えないことを、世代数より優先する。
- アプリの停止などで途中で終わった作りかけ（.tmp）は復旧に使えない。次の
  作成時に、INCOMPLETE_HOURS を過ぎたものを消す。
- 復旧は既定 dry-run。実行時は現行ファイルを .pre-restore-<時刻> へ
  退避してから置き換え、既存候補は上書きしない。Studio か中継が動いて
  いるときと、動いているか確かめられないときは実行しない。
- 前回の停止が途中で切れると、DB の横に -wal・-journal が残る。残したまま
  DB だけを置き換えると、SQLite が古い内容を新しい DB へ書き戻す。
  integrity_check では見つからないため、一緒に退避して外し、置き換えた後に
  バックアップとハッシュを照合する。途中で失敗したら全部を元へ戻す。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

BACKUP_PREFIX = "localai-backup-"
_NAME_RE = re.compile(r"^localai-backup-(\d{8}-\d{6})(-\d+)?$")
_INCOMPLETE_RE = re.compile(r"^localai-backup-(\d{8}-\d{6})(-\d+)?\.tmp$")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
# 候補保全の上限。超えたら黙って切り捨てず、skipped として記録する。
MAX_CANDIDATE_FILES = 5000
MAX_CANDIDATE_BYTES = 200 * 1024 * 1024
DEFAULT_RETENTION_DAYS = 14
DEFAULT_KEEP_MIN = 3
DEFAULT_MAX_TOTAL_GB = 30
GB = 1000 ** 3
# 別のプロセス（CLI）が作成中のものを消さないための待ち時間。
INCOMPLETE_HOURS = 6
# DB の複写に加えて残しておく空き容量。
FREE_MARGIN_BYTES = 1 * GB
_CONFIG_FILES = ("config.json", "config.local.json")
_DB_NAME = "chats.sqlite3"
# SQLite が DB の横に置く作業用ファイル。DB と必ず組で扱う。
_DB_SIDECARS = tuple(_DB_NAME + end for end in ("-wal", "-shm", "-journal"))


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


def _review_ids(db_copy, base):
    """複写済み DB から (保全する候補, 反映済み候補) の ID を読む。"""
    from .jobs.store import _job_category, promotion_status
    with closing(sqlite3.connect(f"file:{db_copy}?mode=ro", uri=True)) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "dev_jobs" not in tables:
            return [], []
        columns = {r[1] for r in conn.execute("PRAGMA table_info(dev_jobs)")}
        rows = conn.execute(
            "SELECT id,%s FROM dev_jobs WHERE status='needs_review' "
            "ORDER BY id" % ("stage" if "stage" in columns else "NULL")
        ).fetchall()
        rejected = {r[0] for r in conn.execute(
            "SELECT job_id FROM dev_job_rejections")} \
            if "dev_job_rejections" in tables else set()
    pending, integrated = [], []
    for job_id, stage in rows:
        valid = _JOB_ID_RE.match(job_id or "")
        category = _job_category(
            "needs_review", stage,
            promotion_status(base, job_id) if valid else None,
            job_id in rejected)
        if category == "integrated":
            integrated.append(job_id)
        elif category != "rejected":
            pending.append(job_id)
    return pending, integrated


def _copy_candidate(base, job_id, dest_root, entries, skipped,
                    record_only=False):
    """候補1件を dest_root/candidates/<id>/ へ複写する。

    record_only は反映済み候補用で、反映の記録（promotion.json）だけを写す。
    """
    if not _JOB_ID_RE.match(job_id or ""):
        skipped.append({"candidate": str(job_id), "reason": "invalid job id"})
        return
    src = base / ".localai-work" / job_id
    if record_only and not (src / "promotion.json").is_file():
        return  # stage で反映済みと分かるため、記録が無くても困らない
    if src.is_symlink() or not src.is_dir():
        skipped.append({"candidate": job_id, "reason": "candidate dir missing"})
        return
    targets = []
    for name in ("promotion.json",) if record_only else (
            "manifest.json", "promotion.json"):
        if (src / name).is_file() and not (src / name).is_symlink():
            targets.append(src / name)
    cand = src / "candidate"
    if not record_only and cand.is_dir() and not cand.is_symlink():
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
                  keep_min=DEFAULT_KEEP_MIN, now=None,
                  max_total_gb=DEFAULT_MAX_TOTAL_GB):
    """バックアップを作成し、検証してから確定する。結果 dict を返す。

    retention_days が None なら何も削除しない。検証失敗時は作成物を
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
    # 途中で終わった残りを先に片付けて、その分の空きも使えるようにする。
    incomplete = remove_incomplete(dest_root, now=now) \
        if retention_days is not None else []
    _require_free_space(base, dest_root)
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
        job_ids, integrated = [], []
        if db_src.is_file():
            db_out = tmp / _DB_NAME
            with closing(sqlite3.connect(f"file:{db_src}?mode=ro",
                                         uri=True)) as src_conn, \
                    closing(sqlite3.connect(db_out)) as dst_conn:
                src_conn.backup(dst_conn)
            _check_db(db_out)
            entries.append({"path": _DB_NAME, "size": db_out.stat().st_size,
                            "sha256": _sha256(db_out)})
            job_ids, integrated = _review_ids(db_out, base)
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
        for job_id in integrated:
            _copy_candidate(base, job_id, tmp, entries, skipped,
                            record_only=True)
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
    pruned, over_quota = [], []
    if retention_days is not None:
        pruned = prune_backups(dest_root, retention_days, keep_min, now=now)
        over_quota = prune_to_quota(dest_root, max_total_gb)
    return {"backup": str(final), "files": len(entries),
            "candidates": job_ids, "skipped": skipped, "pruned": pruned,
            "pruned_by_quota": over_quota, "removed_incomplete": incomplete}


def _require_free_space(base, dest_root):
    """保存先に空きが無いまま書き始めて、ドライブを埋めないようにする。"""
    db = base / _DB_NAME
    needed = (db.stat().st_size if db.is_file() else 0) + FREE_MARGIN_BYTES
    free = shutil.disk_usage(dest_root).free
    if free < needed:
        raise ValueError(
            "保存先の空き容量が足りません（空き %.1f GB、必要 %.1f GB）。"
            "不要なファイルを片付けるか、保存先を変えてください"
            % (free / GB, needed / GB))


def list_incomplete(dest_root):
    """途中で終わった作りかけを古い順に (時刻, パス) で返す。"""
    dest_root = Path(dest_root)
    found = []
    for path in dest_root.iterdir() if dest_root.is_dir() else ():
        match = _INCOMPLETE_RE.match(path.name)
        if match and path.is_dir() and not path.is_symlink():
            try:
                found.append((datetime.strptime(
                    match.group(1), "%Y%m%d-%H%M%S"), path))
            except ValueError:
                continue
    return sorted(found)


def remove_incomplete(dest_root, now=None):
    """INCOMPLETE_HOURS を過ぎた作りかけを消し、消せた名前を返す。

    消せないもの（使用中など）があっても、バックアップの作成は続ける。
    残りは list_incomplete に出続けるので、画面で分かる。
    """
    cutoff = (now or datetime.now()) - timedelta(hours=INCOMPLETE_HOURS)
    removed = []
    for stamp, path in list_incomplete(dest_root):
        if stamp < cutoff:
            shutil.rmtree(path, ignore_errors=True)
            if not path.exists():
                removed.append(path.name)
    return removed


def backup_size(path):
    """バックアップ1件の大きさ。manifest が読めなければ実測する。"""
    try:
        files = json.loads((path / "manifest.json").read_text(
            encoding="utf-8"))["files"]
        return sum(int(f["size"]) for f in files)
    except (OSError, ValueError, KeyError, TypeError):
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def prune_to_quota(dest_root, max_total_gb=DEFAULT_MAX_TOTAL_GB):
    """合計が上限を超えた分だけ、古い順に消す。最新の1件は必ず残す。"""
    if type(max_total_gb) is not int or not 1 <= max_total_gb <= 100000:
        raise ValueError("max_total_gb must be an integer in 1..100000")
    kept, removed = 0, []
    for index, path in enumerate(list_backups(dest_root)):
        kept += backup_size(path)
        if index and kept > max_total_gb * GB:
            # 1件でも超えたら、それより古いものも残さない（歯抜けにしない）。
            shutil.rmtree(path)
            removed.append(path.name)
    return removed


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


def running_processes(base):
    """この base を使っている Studio と中継の一覧。確かめられなければ例外。"""
    if os.name != "nt":
        raise ValueError(
            "Studio が動いているかを、この OS では確かめられません。止めたことを"
            "確認してから --assume-stopped を付けてください")
    script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
              "ConvertTo-Json -Compress @(Get-CimInstance Win32_Process "
              "-Filter \"Name='python.exe' OR Name='pythonw.exe'\" | "
              "Select-Object ProcessId,ExecutablePath,CommandLine)")
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=60, stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode:
            raise ValueError("exit code %d" % done.returncode)
        rows = json.loads(done.stdout.decode("utf-8", "replace"))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError(
            "Studio が動いているかを確かめられませんでした（%s）。止めたことを"
            "確認してから --assume-stopped を付けてください"
            % type(exc).__name__) from exc
    return _match_processes(rows, base)


def _match_processes(rows, base):
    """プロセスの一覧から、base の Studio と中継だけを選ぶ。

    コマンドラインには鍵ファイルの場所などが入るため、結果には出さない。
    """
    # 短い名前（8.3形式）で起動されていても見落とさないよう、両方で比べる。
    prefixes = tuple({os.path.normcase(str(p)) + os.sep
                      for p in (Path(base).absolute(), Path(base).resolve())})
    found = []
    for row in rows:
        command = row.get("CommandLine") or ""
        path = os.path.normcase(row.get("ExecutablePath") or "")
        text = os.path.normcase(command)
        if not path.startswith(prefixes) and not any(p in text for p in prefixes):
            continue
        name = "Studio" if "uvicorn" in command and "app:app" in command else \
            "中継" if "mcp_gateway" in command else None
        if name:
            found.append({"pid": row.get("ProcessId"), "name": name})
    return found


def _restore_plan(backup_dir, base, manifest):
    """何を戻し、何を戻さないかを決める。ファイルは変えない。"""
    plan = {"backup": str(backup_dir), "base": str(base),
            "created_at": manifest.get("created_at"),
            "restore": [], "skipped": [], "executed": False}
    paths = {e["path"] for e in manifest["files"]}
    plan["restore"] += [n for n in (_DB_NAME, *_CONFIG_FILES) if n in paths]
    for job_id in sorted({Path(p).parts[1] for p in paths
                          if p.startswith("candidates/")
                          and len(Path(p).parts) > 2}):
        if (base / ".localai-work" / job_id).exists():
            plan["skipped"].append(
                {"candidate": job_id, "reason": "already exists, not overwritten"})
        else:
            plan["restore"].append(f"candidates/{job_id}")
    if _DB_NAME in plan["restore"]:
        # 前回の停止が途中で切れた印。退避して外すことを計画にも出す。
        plan["set_aside"] = [n for n in _DB_SIDECARS if (base / n).exists()]
    return plan


def _replace_from(source, target, work):
    """source の内容を target へ一度に置き換える。

    途中で落ちても、秘密の除外と読取禁止（どちらも名前で判定）が効くように、
    作りかけは同じ名前のまま作業フォルダへ置く。
    """
    work.mkdir(exist_ok=True)
    tmp = work / target.name
    shutil.copy2(source, tmp)
    os.replace(tmp, target)


def _undo_restore(base, safety, names, added):
    """途中で失敗した復旧を、退避した内容へ戻す。戻せなかった名前を返す。"""
    failed = []
    for folder in added:
        try:
            shutil.rmtree(folder)
        except OSError:
            failed.append(folder.name)
    for name in names:
        try:
            if (safety / name).is_file():
                _replace_from(safety / name, base / name, safety / "work")
            else:
                (base / name).unlink(missing_ok=True)
        except OSError:
            failed.append(name)
    return failed


def restore_backup(backup_dir, base, confirm=False, now=None):
    """バックアップから復旧する。confirm=False は計画表示のみ。

    実行時は現行の DB・設定を base/.pre-restore-<時刻>/ へ退避してから
    置き換える。候補は既存ディレクトリがある場合上書きせず skipped に
    記録する。途中で失敗したら退避した内容へ戻し、例外で知らせる。
    動作中かどうかは呼び出す側（main）が先に確かめる。
    """
    backup_dir, base = Path(backup_dir), Path(base)
    manifest = verify_backup(backup_dir)  # 検証に通らないものは復旧しない
    if not base.is_dir():
        raise ValueError(f"base not found: {base}")
    plan = _restore_plan(backup_dir, base, manifest)
    if not confirm:
        return plan
    digests = {e["path"]: e["sha256"] for e in manifest["files"]}
    names = [n for n in plan["restore"] if not n.startswith("candidates/")]
    # DB と組の作業用ファイルは、戻す DB があるときだけ外す。
    sidecars = list(_DB_SIDECARS) if _DB_NAME in names else []
    now = now or datetime.now()
    safety = base / (".pre-restore-" + now.strftime("%Y%m%d-%H%M%S"))
    safety.mkdir(parents=True, exist_ok=False)
    # 先に全部を退避する。ここで失敗しても、現行のファイルは変わっていない。
    for name in names + sidecars:
        if (base / name).is_file():
            shutil.copy2(base / name, safety / name)
    added = []
    try:
        for name in plan["restore"]:
            if name.startswith("candidates/"):
                dst = base / ".localai-work" / Path(name).name
                dst.parent.mkdir(parents=True, exist_ok=True)
                added.append(dst)
                shutil.copytree(backup_dir / name, dst)
        for name in sidecars:
            (base / name).unlink(missing_ok=True)
        for name in names:
            _replace_from(backup_dir / name, base / name, safety / "work")
        # 壊れていないことに加え、バックアップと同じ内容であることを確かめる。
        if _DB_NAME in names:
            _check_db(base / _DB_NAME)
        for name in names:
            if _sha256(base / name) != digests[name]:
                raise ValueError(f"restored file differs from the backup: {name}")
    except BaseException as exc:
        failed = _undo_restore(base, safety, sidecars + names,
                               [d for d in added if d.exists()])
        if not isinstance(exc, Exception):
            raise
        shutil.rmtree(safety / "work", ignore_errors=True)
        state = "復旧前の状態に戻しました" if not failed else \
            "元に戻せなかったものがあります（%s）。退避先から手で戻してください" \
            % "、".join(failed)
        raise ValueError(f"復旧に失敗しました: {exc}。{state}。"
                         f"退避先: {safety}") from exc
    shutil.rmtree(safety / "work", ignore_errors=True)
    plan["executed"] = True
    plan["safety_copy"] = str(safety)
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Local AI Studio backup / verify / restore "
                    "(see docs/INDEX.md)")
    parser.add_argument("--base", default=str(Path(__file__).resolve().parent.parent),
                        help="app directory (default: local-ai-studio/)")
    parser.add_argument("--dest", required=True,
                        help="backup root directory (outside the app directory)")
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("create")
    create.add_argument("--retention-days", type=int,
                        default=DEFAULT_RETENTION_DAYS)
    create.add_argument("--keep-min", type=int, default=DEFAULT_KEEP_MIN)
    create.add_argument("--max-total-gb", type=int,
                        default=DEFAULT_MAX_TOTAL_GB)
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
    restore.add_argument("--assume-stopped", action="store_true",
                         help="skip the check that Studio and the MCP gateway "
                              "are stopped (only when the check itself fails)")
    args = parser.parse_args(argv)
    try:
        if args.action == "create":
            result = create_backup(
                args.base, args.dest,
                retention_days=None if args.no_prune else args.retention_days,
                keep_min=args.keep_min, max_total_gb=args.max_total_gb)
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
            if args.confirm and not args.assume_stopped:
                running = running_processes(args.base)
                if running:
                    raise ValueError(
                        "動作中のため復旧しません: %s。止めてからやり直してください"
                        % "、".join("%s（PID %s）" % (p["name"], p["pid"])
                                   for p in running))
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
