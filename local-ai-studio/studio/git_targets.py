# Git操作の対象を、登録名ではなく実体（リポジトリ・ブランチ・リモート）で
# 判定する（機能別認可設計 §80、設計ID O-02）。同じリポジトリを複数の名前で
# 登録していても、1つの名前への拒否を別の名前で素通りさせない。
# 扱うのは拒否と「毎回確認」（§85）だけで、許可は増やさない。
"""Match deny and confirm rules against the repository, branch and remote actually used."""
import os
from pathlib import Path

from .capability_registry import _known_operations
from .capability_resources import (confirm_reason, parse_git_rule,
                                   resource_state)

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
        reasons = list(state['map_errors'])
        for row, where in self._matching(
                state['denied'] + state['invalid'], operation_id, root,
                target):
            until = row.get('until')
            reasons.append(
                f'{where} への操作 {operation_id} がcapability_resource_'
                'operationsで無効化されています'
                + (f'（期限 {until}）' if until else '')
                if 'until' in row else
                f'{where} への操作 {operation_id} の設定値が正しくないため'
                '実効は無効')
        return list(dict.fromkeys(reasons))

    def confirm_reasons(self, operation_id, root, target=None):
        """実際の対象に効く「毎回確認」の理由（§85）。拒否は含まない。"""
        rows = resource_state(self.config, _known_operations())['confirm']
        return list(dict.fromkeys(
            confirm_reason(f'{where} への操作 {operation_id}', row['until'])
            for row, where in self._matching(rows, operation_id, root,
                                             target)))

    def _matching(self, rows, operation_id, root, target):
        """実際の対象に当てはまる設定の行と、その対象の呼び方を返す。"""
        rows = [row for row in rows
                if row['operation_id'] in (operation_id, None)]
        if not rows:
            return
        names, actual = set(self.names_for(root)), None
        for row in rows:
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
            yield row, where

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


def _has_rules(config):
    """対象ごとの設定があるか。1つも無ければ、リポジトリを調べない。"""
    dev = (config or {}).get('development')
    return isinstance(dev, dict) and bool(
        dev.get('capability_resource_operations'))


def git_block_reasons(config, git_for, operation_id, workspace):
    """入口での早い判定。承認要求を作る前に止めるために使う。

    対象を調べられないときは理由なしで返す。GitTools が実行の直前に同じ
    判定をもう一度行い、そこで調べられなければ操作を止める。
    """
    if not _has_rules(config):
        return []
    try:
        return git_for(workspace).blocked(operation_id)
    except Exception:
        return []


def git_confirmation(config, git_for, operation_id, workspace):
    """MCPに無いGit操作（revert）の「毎回確認」を、共通判定と同じ形で返す。"""
    reasons = []
    if _has_rules(config):
        try:
            reasons = git_for(workspace).confirm_reasons(operation_id)
        except Exception:
            pass  # ここで分からなくても、GitTools が実行の直前に止める。
    return {'operation_id': operation_id, 'reasons': reasons,
            'confirmation_required': bool(reasons)}


def judge_git(decision, config, git_for, alias, workspace):
    """実体での拒否と「毎回確認」を、共通判定の結果へ重ねる。

    拒否は確認より優先する。Gitの入口でないときと、ほかの理由での拒否が
    もう出ているときは、そのまま返す（同じ理由を二重に書かない）。
    """
    if alias not in GIT_ALIASES or decision.get('resource_blocked') \
            or not _has_rules(config):
        return decision
    operation_id = GIT_ALIASES[alias]
    reasons = git_block_reasons(config, git_for, operation_id, workspace)
    if reasons:
        return {**decision, 'allowed': False, 'resource_blocked': True,
                'enforcement': 'common', 'confirmation_required': False,
                'confirmation_reasons': [],
                'reasons': reasons + [
                    r for r in decision['reasons']
                    if r not in decision.get('confirmation_reasons', ())]}
    if decision.get('switch_blocked') or decision.get('principal_blocked') \
            or decision.get('confirmation_required'):
        return decision
    try:
        reasons = git_for(workspace).confirm_reasons(operation_id)
    except Exception:
        # ここで分からなくても、GitTools が実行の直前に止める。
        return decision
    if not reasons:
        return decision
    return {**decision, 'allowed': False, 'enforcement': 'common',
            'confirmation_required': True, 'confirmation_reasons': reasons,
            'reasons': decision['reasons'] + reasons}
