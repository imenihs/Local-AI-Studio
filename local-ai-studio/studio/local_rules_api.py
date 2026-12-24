# -*- coding: utf-8 -*-
"""ローカルルールの画面用API（§92、M-02）。

ユーザー名とパスワードでログインした本人の分だけを扱う。共有キーには
持ち主がいないので、見せない。他人の番号は、無い番号と同じに扱う。
"""
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from .capability_registry import (authorize_operation,
                                  require_operation_switch)
from .local_rule_tools import RuleTurn
from .local_rules import LocalRules, RuleError
from .ownership import request_scope


class LocalRule(BaseModel):
    body: str = Field(max_length=2000)
    kind: str
    project_id: str | None = None


def install(S):
    S.local_rules = store = LocalRules(S.db)

    def person(request):
        scope = request_scope(request)
        if scope.kind != 'user':
            raise HTTPException(403, 'ローカルルールは、ユーザー名と'
                                     'パスワードでログインした人だけが使えます')
        return scope.owner_id

    def changed(request, action):
        owner_id = person(request)
        require_operation_switch(S.CONFIG, 'data.memory_write')
        try:
            action(owner_id)
        except KeyError:
            raise HTTPException(404, 'このローカルルールは、もうありません') \
                from None
        except RuleError as e:
            raise HTTPException(400, str(e)) from None
        return store.list(owner_id)

    @S.app.get('/api/local-rules')
    def local_rules_list(request: Request):
        owner_id = person(request)
        require_operation_switch(S.CONFIG, 'data.memory_read')
        return store.list(owner_id)

    @S.app.put('/api/local-rules/{rule_id}')
    def local_rules_edit(rule_id: str, p: LocalRule, request: Request):
        return changed(request, lambda owner: store.edit(
            owner, rule_id, p.body, p.kind, p.project_id))

    @S.app.delete('/api/local-rules/{rule_id}')
    def local_rules_delete(rule_id: str, request: Request):
        return changed(request, lambda owner: store.remove(owner, rule_id))

    @S.app.post('/api/local-rules/changes/{change_id}/undo')
    def local_rules_undo(change_id: str, request: Request):
        return changed(request, lambda owner: store.undo(owner, change_id))

    # --- チャットの生成から使う入口 ---
    def allowed(operation):
        return authorize_operation(S.CONFIG, operation)['allowed']

    def local_rules_for(p, scope, project_id):
        """今のチャットへ渡す文と一覧。本人のログインのときだけ。"""
        if getattr(scope, 'kind', None) != 'user' or p.mode == 'cloud' \
                or not allowed('data.memory_read'):
            return '', []
        return store.context(scope.owner_id, p.chat_id, project_id)

    def local_rule_turn(scope, turn):
        if getattr(scope, 'kind', None) != 'user' \
                or not allowed('data.memory_read'):
            return None
        return RuleTurn(store, scope.owner_id, turn,
                        allowed('data.memory_write'))

    S.local_rules_for, S.local_rule_turn = local_rules_for, local_rule_turn


def rules_for(request):
    """画面から頼んだジョブに、だれのローカルルールを使うか。"""
    scope = request_scope(request)
    return {'user_id': scope.owner_id, 'project_id': None} \
        if scope.kind == 'user' else None


def job_rules(S, trace, alias, messages, policy):
    """ジョブのモデルへローカルルールを足す。(渡す文, 記録に残す文) を返す。

    作業の記録は admin にも見えるため、中身は残さず、件数だけを残す。
    """
    jobs = getattr(S, 'dev_jobs', None)
    try:
        who = jobs.raw_request(trace.job_id).get('local_rules_for')
    except (AttributeError, KeyError, ValueError):
        who = None
    if not who or not authorize_operation(
            S.CONFIG, 'data.memory_read')['allowed']:
        return messages, messages
    text, rules = S.local_rules.context(
        who.get('user_id'), project_id=who.get('project_id'))
    if not rules:
        return messages, messages
    head, *rest = messages
    given = [{**head, 'content': head['content'] + text}, *rest]
    try:
        plan = S.policy_for(alias, messages, 'specialist', policy)
        fits = S.policy_for(alias, given, 'specialist', policy)[
            'options']['num_predict'] >= plan['options']['num_predict']
    except ValueError:
        fits = False
    trace.emit('local_rules', count=len(rules), given=fits)
    if not fits:
        return messages, messages
    trace.private = tuple(r['body'] for r in rules)
    return given, [{**head, 'content': head['content'] + '\n（本人のローカル'
                    f'ルール {len(rules)}件。内容は本人だけが見られます）'},
                   *rest]
