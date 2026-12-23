# Git操作の対象を、登録名ではなく実体（リポジトリ・ブランチ・リモート）で
# 判定する（機能別認可設計 §80、設計ID O-02）。同じリポジトリを複数の名前で
# 登録していても、1つの名前への拒否を別の名前で素通りさせない。
# 扱うのは拒否だけで、許可は増やさない。
"""Match deny rules against the repository, branch and remote actually used."""
import os
from pathlib import Path

from .capability_registry import _known_operations
from .capability_resources import parse_git_rule, resource_state

# MCP・チャットの入口名 → 操作ID。どれも登録済み作業フォルダーのGit操作。
GIT_ALIASES = {'git_status': 'git.status', 'git_log': 'git.log',
               'git_diff': 'git.diff', 'git_commit': 'git.commit',
               'git_fetch': 'git.fetch', 'git_pull': 'git.pull',
               'git_push': 'git.push'}


def repository_key(root):
    """rootが属するGitリポジトリの目印を返す。無ければNone。

    判定のたびに呼ぶので、gitを起動せずファイルだけで調べる。worktree は
    `.git` がファイルで、共通の保管場所（commondir）を元のリポジトリと
    共有する。commitもpushも同じ場所に効くので、同じ目印にする。
    """
    root = Path(root).resolve()
    for folder in (root, *root.parents):
        marker = folder / '.git'
        try:
            if marker.is_dir():
                found = marker
            elif marker.is_file():
                text = marker.read_text('utf-8', 'replace').strip()
                if not text.startswith('gitdir:'):
                    continue
                found = folder / text[len('gitdir:'):].strip()
                common = found / 'commondir'
                if common.is_file():
                    found = found / common.read_text(
                        'utf-8', 'replace').strip()
            else:
                continue
            return os.path.normcase(str(found.resolve()))
        except OSError:
            continue
    return None


class GitTargets:
    """登録済み作業フォルダーと、Gitの実体の対応を引く。"""

    def __init__(self, config, base):
        self.config = config
        self.base = Path(base)

    def workspaces(self):
        """登録名 → フォルダー。壊れた登録は実行側の検証に任せて除く。"""
        dev = (self.config or {}).get('development')
        values = (dev if isinstance(dev, dict) else {}).get('workspaces')
        if not isinstance(values, dict):
            values = {'self': ''}
        found = {}
        for name, value in values.items():
            try:
                found[str(name)] = (self.base / Path(value)).resolve()
            except (TypeError, ValueError, OSError):
                continue
        return found

    def names_for(self, root):
        """rootと同じリポジトリを使う登録名。"""
        root = Path(root).resolve()
        key = repository_key(root)
        return sorted(
            name for name, path in self.workspaces().items()
            if path == root or (key and repository_key(path) == key))

    def block_reasons(self, operation_id, root, target=None):
        """実際の対象に効く拒否の理由。targetは (ブランチ, リモート) を返す関数。

        ブランチとリモートは、それを指す拒否があるときだけ調べる。調べられ
        なければ例外のまま返し、呼び出し側で操作を止める。理由には、拒否を
        書いた登録名を出さない（割当の無い利用者へ名前を見せないため）。
        """
        state = resource_state(self.config, _known_operations())
        if not (state['denied'] or state['invalid'] or state['map_errors']):
            return []
        names = set(self.names_for(root))
        reasons, actual = list(state['map_errors']), None
        for row in state['denied'] + state['invalid']:
            if row['operation_id'] not in (operation_id, None):
                continue
            rule = parse_git_rule(row['resource_id'])
            if rule is None:
                kind, _, name = row['resource_id'].partition(':')
                if kind != 'workspace' or name not in names:
                    continue
                where = 'このGitリポジトリ'
            else:
                kind, owner, name = rule
                if owner.partition(':')[2] not in names or target is None:
                    continue
                if actual is None:
                    actual = target()
                used = actual[0 if kind == 'branch' else 1]
                # Windowsではブランチ名の大文字と小文字が同じ実体を指す。
                if not used or used.casefold() != name.casefold():
                    continue
                where = ('ブランチ ' if kind == 'branch'
                         else 'リモート ') + used
            until = row.get('until')
            reasons.append(
                f'{where} への操作 {operation_id} がcapability_resource_'
                'operationsで無効化されています'
                + (f'（期限 {until}）' if until else '')
                if 'until' in row else
                f'{where} への操作 {operation_id} の設定値が正しくないため'
                '実効は無効')
        return list(dict.fromkeys(reasons))

    def repositories(self, git_for):
        """許可の設定画面で選ぶ、リポジトリごとの登録名・ブランチ・リモート。"""
        groups = {}
        for name, path in sorted(self.workspaces().items()):
            key = repository_key(path)
            if key:
                groups.setdefault(key, []).append(name)
        rows = []
        for names in groups.values():
            row = {'id': 'workspace:' + names[0], 'names': names,
                   'branches': [], 'remotes': [], 'error': None}
            try:
                row.update(git_for(names[0]).ref_names())
            except Exception:
                # 一覧が無くても、名前を書けば止められる。
                row['error'] = ('ブランチとリモートの一覧を読めませんでした。'
                                '名前を書けば設定できます')
            rows.append(row)
        return rows


def git_block_reasons(config, git_for, operation_id, workspace):
    """入口での早い判定。承認要求を作る前に止めるために使う。

    対象ごとの拒否が1つも無ければ、リポジトリを調べない。対象を調べられ
    ないときは理由なしで返す。GitTools が実行の直前に同じ判定をもう一度
    行い、そこで調べられなければ操作を止める。
    """
    dev = (config or {}).get('development')
    if not isinstance(dev, dict) or \
            not dev.get('capability_resource_operations'):
        return []
    try:
        return git_for(workspace).blocked(operation_id)
    except Exception:
        return []


def judge_git(decision, config, git_for, alias, workspace):
    """実体での拒否を、共通判定の結果へ重ねる。拒否は確認より優先する。

    Gitの入口でないときと、登録名での拒否がもう出ているときは、そのまま
    返す（同じ拒否を二重に書かない）。
    """
    if alias not in GIT_ALIASES or decision.get('resource_blocked'):
        return decision
    reasons = git_block_reasons(config, git_for, GIT_ALIASES[alias],
                                workspace)
    if not reasons:
        return decision
    return {**decision, 'allowed': False, 'resource_blocked': True,
            'enforcement': 'common', 'confirmation_required': False,
            'confirmation_reasons': [],
            'reasons': reasons + [
                r for r in decision['reasons']
                if r not in decision.get('confirmation_reasons', ())]}
