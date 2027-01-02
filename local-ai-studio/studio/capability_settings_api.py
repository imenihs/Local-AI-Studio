# 許可の設定画面のAPI（機能別認可設計 §79、設計ID N-02）。
# 変えられるのは admin でログインした本人だけ。共有キーを持つAIや
# スクリプトが、自分への拒否を外せないようにする。拒否の判定
# （require_operation_switch など）はここへ配線しない。全部の機能を
# 止めても、画面から元に戻せるようにするため。
"""Admin API for viewing and editing capability deny/confirm rules."""
import sqlite3
from contextlib import closing

from fastapi import HTTPException, Request

from .capability_settings import (SCOPE_KEYS, CapabilitySettingsError,
                                  Targets, _maps, apply_changes, build_view,
                                  describe_changes, read_until, revision,
                                  with_maps)
from .capability_resources import known_resource_ids
from .permission_switches import (SCOPE, apply_switches, describe_switches,
                                  stored_values)
from .remote_settings import SettingsError
from .user_auth import is_admin_session

PATH = '/api/v1/admin/capabilities'


class _Conflict(Exception):
    """読み込んだ後に、別の画面や手作業で設定が変わっていた。"""


def install_capability_settings(app, db, config, store, agents, apply_saved,
                                audit_client, git_repositories=list):
    """許可の設定の読み取りと保存を登録する。

    agents はエージェントの一覧（読めなければ error 付きの行）、apply_saved は保存した設定を再起動なしで
    全体へ反映する関数、git_repositories はGitのブランチと
    リモートの一覧（§80）。どれも integration が渡す。
    """

    def require_admin(request):
        principal = getattr(request.state, 'principal', None) or {}
        if not is_admin_session(principal) or not principal.get('user_id'):
            raise HTTPException(
                403, '許可の設定は、adminロールの利用者がユーザー名と'
                'パスワードでログインしたときだけ使えます。共有キーでは'
                '見ることも変えることもできません')

    def targets(current):
        names, resources, principals, error = {}, [], [], None
        # 一覧が読めなくても、今の設定を見て外せるようにする。
        for agent in agents():
            if agent.get('error') or not agent.get('agent_id'):
                error = 'エージェントの一覧を読めませんでした'
                continue
            key = 'agent:' + str(agent['agent_id'])
            resources.append(key)
            names[key] = str(agent.get('name') or agent['agent_id'])
        try:
            with closing(db()) as c:
                rows = c.execute(
                    'SELECT user_id,username,disabled FROM auth_users '
                    'ORDER BY username').fetchall()
            for user_id, username, disabled in rows:
                if user_id:
                    key = 'user:' + str(user_id)
                    principals.append(key)
                    names[key] = str(username) + ('・無効' if disabled else '')
        except sqlite3.Error:
            error = '利用者の一覧を読めませんでした'
        return Targets(known_resource_ids(current, resources), principals,
                       names, error, git_repositories())

    def load():
        try:
            return store.load_merged_config()
        except SettingsError as e:
            raise HTTPException(400, str(e))

    @app.get(PATH)
    def capabilities_get(request: Request):
        require_admin(request)
        saved = load()
        return build_view(saved, config, targets(saved))

    @app.patch(PATH)
    def capabilities_patch(p: dict, request: Request):
        require_admin(request)
        saved = load()
        known = targets(saved)
        outcome = {}

        def change(development):
            # 版の照合から書き込みまでを、設定ファイルのロックの中で行う。
            current = store.load_merged_config()
            if p.get('expected_revision') != revision(current):
                raise _Conflict
            maps, rules, switches = _maps(current), *_split(p.get('changes'))
            if rules or not switches:
                maps = apply_changes(maps, rules, known)
                _reject_distributed(development, _maps(current), maps)
            try:
                after = apply_switches(
                    with_maps(current, maps), switches, read_until)
            except CapabilitySettingsError:
                raise
            except ValueError as e:
                raise CapabilitySettingsError(str(e)) from None
            outcome['changes'] = describe_switches(current, after) \
                + describe_changes(current, after, known)
            outcome['view'] = build_view(after, after, known)
            if p.get('dry_run') is True or not outcome['changes']:
                return None
            if p.get('confirm') is not True:
                raise CapabilitySettingsError(
                    '保存には、変更点の確認（confirm=true）が必要です')
            return {**(maps if rules else {}),
                    **stored_values(development, after, switches)}

        try:
            backup = store.update_development(change)
        except _Conflict:
            raise HTTPException(
                409, '読み込んだ後に、許可の設定が変わっています。'
                '読み込み直してから、もう一度変更してください')
        except (CapabilitySettingsError, SettingsError) as e:
            raise HTTPException(400, str(e))
        saved_now = backup is not None
        if saved_now:
            apply_saved()
            store.audit('capabilities_saved', {'changes': [
                f"{row['label']}: {row['text']}"
                for row in outcome['changes']]}, client=audit_client(request))
        return {'saved': saved_now, 'backup': backup or None,
                'changes': outcome['changes'], **outcome['view']}


def _split(changes):
    """拒否の変更と、スイッチの変更に分ける。"""
    if not isinstance(changes, list):
        return changes, []
    switches = [c for c in changes
                if isinstance(c, dict) and c.get('scope') == SCOPE]
    return [c for c in changes if c not in switches], switches


def _reject_distributed(local, before, after):
    """配布用の設定に書かれた値は、画面から消せないので明示エラーにする。"""
    for key in SCOPE_KEYS.values():
        if before[key] != after[key] and before[key] is not None \
                and before[key] != local.get(key):
            raise CapabilitySettingsError(
                f'config.json に {key} が書かれているため、画面から変え'
                'られません。その値を config.local.json へ移してください')
