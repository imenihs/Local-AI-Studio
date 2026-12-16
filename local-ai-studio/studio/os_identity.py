# -*- coding: utf-8 -*-
"""OS実体識別（第2段階(3)）。パス文字列だけに頼らず実体を束縛する。

- Windows: volume serial + FileId（GetFileInformationByHandle）。
  固定ドライブ以外（ネットワーク・リムーバブル等）とUNCは拒否する。
- POSIX: st_dev + st_ino。
- 祖先成分にsymlink / reparse point（junction含む）があれば拒否する。
  解決済みパスが同じでも、途中のリンク差替えで実体が変わる経路を閉じる。
- Git共通領域（.gitのcommondir解決先）も識別し、共有.git経由の
  別資源共有を検出できるようにする。Gitでない場合はNone。
識別できない場合は例外とし、呼出側はfail closedで拒否すること。
このモジュールは識別のみで、実行隔離そのものではない。
"""
from pathlib import Path
import hashlib
import json
import os
import stat


class OsIdentityError(ValueError):
    """実体を識別できない・越境リンクがある場合の拒否。"""


def _is_link_component(path):
    # symlinkとWindows reparse point（junction等）の両方を検出する。
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise OsIdentityError('実体を確認できません') from exc
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, 'st_file_attributes', 0)
    return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def _check_no_link_components(resolved):
    # ルートから対象までの各成分を検査する。対象自身も含める。
    parts = [Path(resolved.anchor)]
    current = Path(resolved.anchor)
    for part in resolved.parts[1:]:
        current = current / part
        parts.append(current)
    for component in parts[1:]:
        if _is_link_component(component):
            raise OsIdentityError('リンク成分を含む実体は拒否します')


def _windows_identity(path):
    # ctypes経由でvolume serialとFileIdを取得する（Windows実機のみ）。
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    drive = os.path.splitdrive(str(path))[0]
    if not drive or str(path).startswith('\\\\'):
        raise OsIdentityError('UNC・ドライブ不明の実体は拒否します')
    # DRIVE_FIXED=3 のみ対応ローカルFSとする。
    if kernel32.GetDriveTypeW(drive + '\\') != 3:
        raise OsIdentityError('対応ローカルFSではありません')
    handle = kernel32.CreateFileW(
        str(path), 0, 0x7, None, 3, 0x02000000, None)  # OPEN_EXISTING, BACKUP_SEMANTICS
    if handle == wintypes.HANDLE(-1).value or not handle:
        raise OsIdentityError('実体を開けません')
    try:
        class FileTime(ctypes.Structure):
            _fields_ = [('low', wintypes.DWORD), ('high', wintypes.DWORD)]

        class ByHandleInfo(ctypes.Structure):
            _fields_ = [
                ('attributes', wintypes.DWORD),
                ('creation', FileTime), ('access', FileTime),
                ('write', FileTime),
                ('volume_serial', wintypes.DWORD),
                ('size_high', wintypes.DWORD), ('size_low', wintypes.DWORD),
                ('links', wintypes.DWORD),
                ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD),
            ]
        info = ByHandleInfo()
        if not kernel32.GetFileInformationByHandle(
                handle, ctypes.byref(info)):
            raise OsIdentityError('実体識別を取得できません')
        file_id = (info.index_high << 32) | info.index_low
        return {'volume': info.volume_serial, 'file_id': file_id}
    finally:
        kernel32.CloseHandle(handle)


def _posix_identity(path):
    st = os.stat(path)
    return {'volume': st.st_dev, 'file_id': st.st_ino}


def _raw_identity(path):
    if os.name == 'nt':
        return _windows_identity(path)
    return _posix_identity(path)


def _git_common_dir(root):
    # .git（ディレクトリ or gitdir:ファイル）を上向きに探し、
    # commondir解決先を返す。見つからなければNone。
    current = Path(root)
    while True:
        marker = current / '.git'
        if marker.is_dir():
            git_dir = marker
        elif marker.is_file():
            try:
                text = marker.read_text(encoding='utf-8', errors='strict')
            except (OSError, UnicodeDecodeError) as exc:
                raise OsIdentityError('Git領域を確認できません') from exc
            line = text.strip().splitlines()[0] if text.strip() else ''
            if not line.startswith('gitdir:'):
                raise OsIdentityError('Git領域を確認できません')
            target = Path(line[len('gitdir:'):].strip())
            git_dir = target if target.is_absolute() else current / target
        else:
            if current.parent == current:
                return None
            current = current.parent
            continue
        try:
            git_dir = git_dir.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise OsIdentityError('Git領域を確認できません') from exc
        common_file = git_dir / 'commondir'
        if common_file.is_file():
            try:
                rel = common_file.read_text(
                    encoding='utf-8', errors='strict').strip()
            except (OSError, UnicodeDecodeError) as exc:
                raise OsIdentityError('Git共通領域を確認できません') from exc
            target = Path(rel)
            common = target if target.is_absolute() else git_dir / target
            try:
                return common.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise OsIdentityError('Git共通領域を確認できません') from exc
        return git_dir


def identity_for_path(path):
    """実体識別を返す。識別不能・リンク越境はOsIdentityError。"""
    raw = Path(path)
    if str(raw).startswith('\\\\'):
        raise OsIdentityError('UNCの実体は拒否します')
    # 解決前に元の成分も検査する。resolve後はjunction/symlinkが
    # 実体パスに化けて検出できないため。
    absolute = raw if raw.is_absolute() else Path.cwd() / raw
    _check_no_link_components(absolute)
    try:
        resolved = raw.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise OsIdentityError('実体を確定できません') from exc
    if not resolved.is_dir():
        raise OsIdentityError('実体がディレクトリではありません')
    _check_no_link_components(resolved)
    body = {'path': os.path.normcase(str(resolved)),
            'self': _raw_identity(resolved),
            'ancestors': []}
    for ancestor in reversed(resolved.parents):
        if ancestor == Path(resolved.anchor):
            continue
        body['ancestors'].append(_raw_identity(ancestor))
    common = _git_common_dir(resolved)
    if common is not None:
        _check_no_link_components(common)
        body['git_common'] = {
            'path': os.path.normcase(str(common)),
            'identity': _raw_identity(common)}
    else:
        body['git_common'] = None
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
    return {**body, 'digest': digest}


def composite_identity(path):
    """保存用識別文字列。先頭行は従来の解決済みパス、2行目はOS実体digest。

    旧形式（パスだけ）の保存値とは一致しないため、旧帰属は自動修復せず
    root_changed/history_missingとしてfail closedになる。再確認が必要。
    """
    info = identity_for_path(path)
    return info['path'] + '\n' + info['digest']


def identity_path(composite):
    # 複合識別からパス部分を取り出す（重なり判定用）。
    return str(composite).split('\n', 1)[0]
