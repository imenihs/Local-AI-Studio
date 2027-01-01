"""対象PC側エージェント断片: パス検証と秘密ファイル拒否。

役割:
- 相対POSIXパスのみを受け付け、絶対パス・「..」・ドライブ・
  オプション風の先頭「-」・制御文字を拒否する。
- 秘密・実行時・生成ファイル（鍵、設定、DB等）は、読み取りでも
  書き込みでも対象にしない。symlink経由の作業ルート外脱出も、
  経路の各要素で拒否する。
- クライアント側の検証に頼らず、対象PC側でも全入力を再検証する
  多層防御の要である。呼び出し元が何を送ってきても、ここを通ら
  ないパスには触らない。

注意: 単体実行用ではない。script.py が固定順序で連結する。
"""

PATH_SAFETY = r'''def is_denied_path(path):
    p = PurePosixPath(str(path).replace("\\", "/"))
    return (is_secret_path(path) or p.name.lower() in DENY_NAMES
            or any(part.lower() in DENY_PARTS for part in p.parts))


def refuse_inline_secret(rel, text):
    # 名前に token や password が付くソースは、値が直接書かれていれば返さない。
    line = inline_secret_line(rel, text)
    if line:
        raise Refused(INLINE_SECRET % line + ": " + rel)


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
    if is_denied_path(path):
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


'''
