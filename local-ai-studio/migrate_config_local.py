# 役割: 配布config.jsonへ書かれてしまったユーザ設定をconfig.local.jsonへ移す移行ツール。
"""Move user settings out of the tracked config.json into config.local.json.

Older versions saved Web UI remote settings (and users hand-edited flags)
directly into the tracked config.json, which then blocks `git pull`.
This tool computes the difference between the current config.json and the
distributed defaults and writes that difference into config.local.json
(git-ignored), preserving the effective merged configuration. It never
writes config.json; restore it afterwards with git:

    .venv\\Scripts\\python.exe migrate_config_local.py           # dry-run
    .venv\\Scripts\\python.exe migrate_config_local.py --apply   # write local
    git checkout -- local-ai-studio/config.json                 # restore defaults

Defaults come from --defaults PATH, or from `git show HEAD:...` when run
inside the repository. Existing config.local.json values win, matching the
current effective configuration. Only key paths are printed, never values.
"""
import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
# 削除を墓標(null)で表せる辞書（local_config.merge と同じ規則）。
_TOMBSTONE_GROUPS = {('development', 'remote', 'ssh_targets'),
                     ('development', 'remote', 'github_sources')}


# local_config.merge と同じ規則（墓標含む）。移行結果の検証に使う。
def merge(default, override, _path=()):
    if isinstance(default, dict) and isinstance(override, dict):
        out = dict(default)
        for key, value in override.items():
            if value is None and _path in _TOMBSTONE_GROUPS:
                out.pop(key, None)
            elif key in default:
                out[key] = merge(default[key], value, _path + (key,))
            elif _path + (key,) in _TOMBSTONE_GROUPS \
                    and isinstance(value, dict):
                out[key] = {k: v for k, v in value.items() if v is not None}
            else:
                out[key] = value
        return out
    return override


def diff_override(defaults, current, _path=()):
    """defaults を current にする最小の上書き dict と、表せない削除を返す。

    戻り値: (override, unrepresentable_deletions)
    削除は墓標グループ内だけ null で表せる。それ以外は配布既定値を
    復元すると復活してしまうため、キー名だけを警告として返す。
    """
    if defaults == current:
        return {}, []
    if isinstance(defaults, dict) and isinstance(current, dict):
        override = {}
        deletions = []
        for key, value in current.items():
            if key not in defaults:
                override[key] = copy.deepcopy(value)
            elif defaults[key] != value:
                sub, sub_deletions = diff_override(
                    defaults[key], value, _path + (key,))
                # 辞書同士の差分は部分上書き、それ以外は値そのもの。
                if isinstance(defaults[key], dict) \
                        and isinstance(value, dict):
                    if sub:
                        override[key] = sub
                else:
                    override[key] = copy.deepcopy(value)
                deletions.extend(sub_deletions)
        for key in defaults:
            if key not in current:
                if _path in _TOMBSTONE_GROUPS:
                    override[key] = None
                else:
                    deletions.append('.'.join(_path + (key,)))
        return override, deletions
    # 型が変わった場合は current 側で丸ごと置き換える形で表せる。
    return copy.deepcopy(current), []


def _key_paths(data, _path=()):
    """値を含まないキー一覧（表示用）。"""
    paths = []
    if isinstance(data, dict):
        for key in sorted(data):
            paths.extend(_key_paths(data[key], _path + (key,))) \
                if isinstance(data[key], dict) and data[key] \
                else paths.append('.'.join(_path + (key,)))
    return paths


def _read_json(path, label):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as e:
        raise ValueError(f'{label} が読めません: {e}') from None
    if not isinstance(data, dict):
        raise ValueError(f'{label} はJSONオブジェクトである必要があります')
    return data


def _defaults_from_git(base):
    """git HEAD の配布 config.json を読む。取れなければ None。"""
    try:
        root = subprocess.run(
            ['git', '-C', str(base), 'rev-parse', '--show-toplevel'],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip()
        rel = (base / 'config.json').resolve().relative_to(
            Path(root).resolve()).as_posix()
        shown = subprocess.run(
            ['git', '-C', root, 'show', f'HEAD:{rel}'],
            capture_output=True, text=True, timeout=10, check=True).stdout
        data = json.loads(shown)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def build_migration(defaults, current, local_old):
    """移行後の config.local.json 内容と警告を組み立て、等価性を検証する。

    有効設定 merge(current, local_old) が、配布復元後
    merge(defaults, local_new) と一致しなければ例外にする
    （表せない削除がある場合だけ、その分を除いて検証する）。
    """
    diff, deletions = diff_override(defaults, current)
    # 既存 local が勝つ（現在の有効設定でも local が勝っているため）。
    local_new = merge(diff, local_old)
    effective_before = merge(current, local_old)
    effective_after = merge(defaults, local_new)
    if effective_before != effective_after and not deletions:
        raise ValueError(
            '移行後の有効設定が現在と一致しません。中止します')
    return local_new, diff, deletions


def _write_local(base, data):
    """config.local.json へ排他一時ファイル経由で原子的に書き、バックアップ名を返す。"""
    path = base / 'config.local.json'
    if path.is_symlink():
        raise ValueError('config.local.json がシンボリックリンクのため'
                         '書き込めません')
    backup = None
    if path.is_file():
        stamp = time.strftime('%Y%m%d%H%M%S')
        suffix = 0
        while True:
            name = (f'{path.name}.bak-{stamp}' if suffix == 0
                    else f'{path.name}.bak-{stamp}-{suffix}')
            candidate = path.with_name(name)
            try:
                with open(candidate, 'xb') as fh:
                    fh.write(path.read_bytes())
            except FileExistsError:
                suffix += 1
                continue
            backup = candidate.name
            break
    fd, tmp_name = tempfile.mkstemp(
        dir=str(base), prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return backup


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true',
                        help='config.local.json へ実際に書き込む'
                             '（無指定は dry-run でキー一覧だけ表示）')
    parser.add_argument('--defaults', type=Path, default=None,
                        help='配布既定値の config.json パス'
                             '（無指定は git HEAD から取得）')
    parser.add_argument('--base', type=Path, default=BASE,
                        help='config.json のあるフォルダ（通常は指定不要）')
    args = parser.parse_args(argv)
    base = args.base
    current = _read_json(base / 'config.json', 'config.json')
    defaults = (_read_json(args.defaults, '配布既定値')
                if args.defaults else _defaults_from_git(base))
    if defaults is None:
        parser.error('配布既定値を取得できません。'
                     '--defaults に未変更の config.json を指定してください')
    local_path = base / 'config.local.json'
    local_old = (_read_json(local_path, 'config.local.json')
                 if local_path.is_file() else {})
    local_new, diff, deletions = build_migration(defaults, current, local_old)
    if not diff:
        print('config.json は配布既定値と一致しています。移行は不要です。')
        return 0
    print('config.json から config.local.json へ移すキー:')
    for key in _key_paths(diff):
        print(f'  {key}')
    for key in deletions:
        print(f'警告: {key} は配布既定値にあり現在は削除されています。'
              '配布を復元すると復活します。不要なら config.local.json で'
              '明示的に無効化してください。')
    if not args.apply:
        print('dry-run のため書き込んでいません。'
              '--apply で config.local.json へ書き込みます。')
        return 0
    backup = _write_local(base, local_new)
    print(f'config.local.json へ書き込みました'
          f'（バックアップ: {backup or "なし"}）。')
    print('次に配布 config.json を復元してください: '
          'git checkout -- local-ai-studio/config.json')
    print('古い config.json.bak-* はユーザ設定を含むため、'
          '確認後に削除してください。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
