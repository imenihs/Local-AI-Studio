"""Git操作の秘密秘匿・拒否パス判定（R-02機能分割）。

status/log/diff等のGit操作そのものは git_tools.GitTools が持ち、
ここは秘密値の秘匿、拒否対象パスの判定、パス解決と変更一覧の
安全側の絞り込みをmixinとして提供する。
"""
import os
import re
from pathlib import Path, PurePosixPath

DENY_PARTS = {'.git', 'runtime', 'backup', 'ollama', '.venv', 'secrets', '.localai-work', '__pycache__', '.ssh'}
# config.local.json はユーザ設定(SSH対象・許可フラグ等)の置き場で、
# .gitignore が無い外部ワークスペースでも誤コミット・誤読取させない。
DENY_NAMES = {'api-key.txt', 'config.local.json'}
DENY_SUFFIXES = ('.sqlite3', '.sqlite3-wal', '.sqlite3-shm', '.sqlite3-journal', '.pem', '.key', '.pfx', '.p12', '.db', '.sqlite', '.local.json')
# 1回に扱うパス数と、秘密混入スキャンの対象サイズに上限を置く。
# 大量指定や巨大ファイルで検査をすり抜けたり固まったりするのを防ぐ。
MAX_PATHS = 50
MAX_SCAN_BYTES = 5 * 1024 * 1024
TRAILER = 'Via: Local AI Studio MCP'


class GitToolsSafetyMixin:
    """GitToolsへ組み込む秘匿・パス判定系メソッド群（状態は持たない）。"""

    # .env 形式（KEY=value の行集合）から個別の値を取り出す。ファイル全体を
    # 1つの秘密として扱うと、個別キーが単独で diff 等に現れたときに
    # 置換もコミット拒否も効かず漏れる。export 前置・引用符・行末コメント
    # （空白の後の #）は dotenv の通常の書き方として剥がす。
    @staticmethod
    def _env_values(text):
        values = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            if line.startswith('export '):
                line = line[len('export '):].lstrip()
            _, _, value = line.partition('=')
            value = value.strip()
            if value[:1] in ('\'', '"') and value.find(value[0], 1) > 0:
                # 引用符付き（後ろにコメントが続く形も含む）は中身だけ取る。
                value = value[1:value.find(value[0], 1)]
            else:
                # 引用符なしの値では「空白+#」以降はコメント。
                for sep in (' #', '\t#'):
                    if sep in value:
                        value = value.split(sep, 1)[0].rstrip()
            if value:
                values.append(value)
        return values

    # 鍵ファイルから実際の鍵値を集める。短すぎる値は通常文字列との
    # 誤一致で出力を壊すため対象外（16文字未満は秘匿対象にしない）。
    # 読めないファイルは無視するが、パス単位の拒否は別途効いている。
    # .env は個別値を、それ以外（api-key.txt 等）はファイル全体を対象にする。
    def secrets(self):
        values = set()
        for path in self.secret_files():
            path = Path(path)
            try:
                text = path.read_text(encoding='utf-8-sig').strip()
            except (OSError, UnicodeDecodeError):
                continue
            if path.name.lower().startswith('.env'):
                candidates = self._env_values(text)
            else:
                candidates = [text]
            for value in candidates:
                for candidate in (value, value.removeprefix('Bearer ').strip()):
                    if len(candidate) >= 16:
                        values.add(candidate)
        return values

    # 外部へ返す全出力に鍵値の置換をかける。diffやログに偶然混ざった
    # 鍵がMCP応答経由で漏れる経路を、出口で一括して塞ぐ。
    def redact(self, text):
        for value in self.secrets():
            text = text.replace(value, '<redacted>')
        return text

    @staticmethod
    def denied(path):
        p = PurePosixPath(path)
        name = p.name.lower()
        return (any(part.lower() in DENY_PARTS for part in p.parts) or name in DENY_NAMES
                or name.endswith(DENY_SUFFIXES) or name.startswith('.env')
                or name in ('credentials', 'id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa')
                or name.startswith(('credentials.', 'id_rsa.', 'id_ed25519.', 'id_ecdsa.', 'id_dsa.')))

    # --- diff の秘密保護 ---------------------------------------------------
    # paths 明示時は check_paths が拒否対象を弾くが、commit 指定・paths
    # 省略時はコミット全体が対象になり、過去に誤って混入した拒否対象
    # ファイル(.env・config.local.json・鍵・DB 等)の中身まで表示されて
    # しまう。既知の鍵値 redact だけでは未知の秘密は守れないため、
    # diff 出力のファイル単位セクションで a/b 両側のパスを denied() に
    # 照合し、該当セクションは本文ごと伏せる。作業ツリー/staged 差分
    # (paths 省略)にも同じ後処理を適用する。
    @classmethod
    def _stat_denied(cls, path):
        # --stat の rename 表記 'old => new' / 'dir/{old => new}/file' は
        # 両側を候補にして、どちらかが拒否対象なら伏せる。
        path = path.strip().strip('"')
        candidates = [path]
        brace = re.search(r'\{([^{}]*) => ([^{}]*)\}', path)
        if brace:
            candidates = [path[:brace.start()] + brace.group(i)
                          + path[brace.end():] for i in (1, 2)]
        elif ' => ' in path:
            candidates = path.split(' => ')
        return any(cls.denied(c.strip().strip('"'))
                   for c in candidates if c.strip())

    @classmethod
    def _section_denied(cls, section):
        paths = []
        first = section[0].rstrip('\r\n')
        if first.startswith('diff --cc '):
            paths.append(first[len('diff --cc '):].strip())
        elif first.startswith('diff --combined '):
            paths.append(first[len('diff --combined '):].strip())
        else:
            rest = first[len('diff --git '):].strip().strip('"')
            if rest.startswith('a/'):
                # パスに空白があると a/b の境界は曖昧なため、これは補助。
                # 主判定は下の ---/+++ と rename/copy 行で行う。
                idx = rest.rfind(' b/')
                if idx > 0:
                    paths += [rest[2:idx], rest[idx + 3:]]
                else:
                    paths.append(rest[2:])
        for line in section[1:]:
            if line.startswith('@@'):
                break
            stripped = line.rstrip('\r\n')
            matched = False
            for prefix in ('--- ', '+++ '):
                if stripped.startswith(prefix):
                    target = stripped[len(prefix):].strip().strip('"')
                    if target[:2] in ('a/', 'b/'):
                        target = target[2:]
                    paths.append(target)
                    matched = True
                    break
            if matched:
                continue
            for prefix in ('rename from ', 'rename to ',
                           'copy from ', 'copy to '):
                if stripped.startswith(prefix):
                    paths.append(stripped[len(prefix):].strip().strip('"'))
                    break
            else:
                binary = re.match(
                    r'Binary files (?:a/(.*)|/dev/null) and '
                    r'(?:b/(.*)|/dev/null) differ', stripped)
                if binary:
                    paths += [g for g in binary.groups() if g]
        return any(cls.denied(p) for p in paths if p and p != '/dev/null')

    @classmethod
    def _hide_denied_diff(cls, text):
        out, section, in_stat = [], None, False

        def flush():
            nonlocal section
            if section is None:
                return
            if cls._section_denied(section):
                out.append('diff --git <refused file> '
                           '(content hidden: secret, runtime or '
                           'generated file)\n')
            else:
                out.extend(section)
            section = None

        for line in text.splitlines(keepends=True):
            if line.startswith(('diff --git ', 'diff --cc ',
                                'diff --combined ')):
                flush()
                section, in_stat = [line], False
            elif section is not None:
                section.append(line)
            elif line.rstrip('\r\n') == '---':
                # git show --stat の区切り。以降の統計行もパスを伏せる
                # (コミットメッセージ本文は対象にしない)。
                in_stat = True
                out.append(line)
            elif in_stat and line.strip():
                stat = re.match(r' (.+?) \| ', line)
                if stat and cls._stat_denied(stat.group(1)):
                    out.append(' <refused file> | (hidden)\n')
                else:
                    out.append(line)
            else:
                in_stat = False
                out.append(line)
        flush()
        return ''.join(out)

    # パスはリポジトリ相対のみ。絶対パス・親参照・先頭ハイフン
    # （gitオプションとして解釈される形）を拒否し、拒否リストも照合する。
    def check_path(self, path):
        if not isinstance(path, str) or not path or len(path) > 400:
            raise ValueError('Each path must be a non-empty string')
        clean = path.replace('\\', '/')
        p = PurePosixPath(clean)
        if p.is_absolute() or ':' in clean or clean.startswith('-') or any(part in ('', '.', '..') for part in p.parts):
            raise ValueError('Paths must be relative to the repository, without ".." or options: ' + path)
        if self.denied(clean):
            raise ValueError('Refusing secret, runtime or generated file: ' + path)
        return str(p)

    # ワークスペースルートのリポジトリ内位置（prefix）を確定する。
    # ルート自体がリポジトリルートなら ''、local-ai-studio/ のような
    # サブディレクトリなら 'local-ai-studio'。porcelain 出力は cwd に
    # 関係なくリポジトリ相対で返るため、検証・表示の前にこの prefix で
    # ワークスペース相対へ変換しないと、親ディレクトリ基準のパスと
    # 比較して「変更なし」誤判定や秘密スキャン対象の取り違えになる。
    def _prefix(self):
        if self._prefix_cache is None:
            # integration 側でトップレベルへ正規化済みでも、直接
            # 構築された場合（テスト等）に備えて rev-parse で
            # 確定し、root をトップレベルに揃える。
            top = Path(self.run('rev-parse', '--show-toplevel')
                       .strip()).resolve()
            if not self.workspace_root.is_relative_to(top):
                raise ValueError('Workspace is outside the git repository: '
                                 + str(self.workspace_root))
            self.root = top
            relative = self.workspace_root.relative_to(top).as_posix()
            self._prefix_cache = '' if relative == '.' else relative
        return self._prefix_cache

    def _scope_pathspec(self):
        """ワークスペース配下に限定する pathspec（トップレベル基準）。"""
        return self._prefix() or '.'

    def _to_repo(self, path):
        prefix = self._prefix()
        return prefix + '/' + path if prefix else path

    # リポジトリ相対パスをワークスペース相対へ。ワークスペース外
    # （親や兄弟ディレクトリ）の変更は None で、対象範囲に含めない。
    def _to_workspace(self, path):
        prefix = self._prefix()
        if not prefix:
            return path
        if path.startswith(prefix + '/'):
            return path[len(prefix) + 1:]
        return None

    # 拒否判定はワークスペース相対だけでなくリポジトリ相対でも行う。
    # ワークスペース自体が secrets/ 等の配下にある場合に、相対パスだけ
    # 見て拒否リストをすり抜けないため。
    def check_paths(self, paths):
        if not isinstance(paths, list) or len(paths) > MAX_PATHS:
            raise ValueError(f'paths must be a list of at most {MAX_PATHS}')
        cleaned = [self.check_path(p) for p in paths]
        for path in cleaned:
            if self.denied(self._to_repo(path)):
                raise ValueError('Refusing secret, runtime or generated file: ' + path)
        return cleaned

    # porcelain -z 形式で変更パスを取得する。空白や引用符を含む
    # ファイル名でも壊れず、rename/copy の旧パスも拾える形式。
    # 戻り値はリポジトリ相対（git の生出力の基準）。
    def _changed_repo(self):
        raw = self.run('status', '--porcelain=v1', '-z', '--untracked-files=all')
        items = raw.split('\0')
        paths, i = set(), 0
        while i < len(items):
            entry = items[i]
            if len(entry) > 3:
                paths.add(entry[3:])
                if entry[0] in 'RC':
                    i += 1
                    if i < len(items) and items[i]:
                        paths.add(items[i])
            i += 1
        return paths

    def changed(self):
        """Changed paths relative to the workspace root (outside excluded)."""
        return {rel for path in self._changed_repo()
                if (rel := self._to_workspace(path)) is not None}
