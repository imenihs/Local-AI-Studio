# -*- coding: utf-8 -*-
"""作業を始める・見る・止める・続けるAPI（§113・§114、設計ID AD-02・I-03）。

中身を始めるのは今ある入口（委任・ジョブ・開発計画）で、番号（work_id）を付けて
頼む。ここに実行の口は増やさない。

止めた作業を再び使えるようにする操作と、時間の上限を変える操作は、画面だけに
置く。止められた相手や、上限に達した相手が、自分で外せないようにするため。
"""
from fastapi import HTTPException, Request

from .capability_principals import current_owner_scope
from .tool_lanes import EXTERNAL_SECONDS, off_loop
from .works import MISSING

BASE = '/api/v1/dev/works'


def install_works(app, works, screen, capability, resource, operation,
                  operation_resource, hidden, grant):
    """引数の関数は、委任の画面API（delegate_api.py）と同じもの。operation と
    operation_resource は、MCP に同じ名前のツールが無い操作の判定。"""

    def own(work_id):
        try:
            works.own(work_id, current_owner_scope())
        except ValueError:
            raise HTTPException(404, MISSING)

    def judge(tool, work_id):
        # 操作の許可、本人の記録か、対象の許可の順に確かめる。
        capability(tool)
        own(work_id)
        resource(tool, {'work_id': work_id})

    def judge_screen(work_id):
        operation('task.continue')
        own(work_id)
        operation_resource('task.continue', [
            'workspace:' + name for name in works.workspaces_of(work_id)])

    @app.get(BASE)
    @off_loop('control', 'list_works')
    def work_list(limit: int = 10):
        capability('list_works')
        try:
            return works.list(current_owner_scope(), limit, hidden())
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get(BASE + '/{work_id}')
    @off_loop('control', 'get_work')
    def work_detail(work_id: str):
        judge('get_work', work_id)
        return works.get(current_owner_scope(), work_id)

    @app.post(BASE, status_code=201)
    @screen('start_work')
    def work_start(p: dict, request: Request):
        capability('start_work')
        resource('start_work', p)
        if p.get('workspace') is not None:
            grant(request, p['workspace'])
        unknown = set(p) - {'goal', 'acceptance', 'workspace',
                            'budget_seconds'}
        if unknown:
            raise HTTPException(400, '使えない項目です: '
                                + ', '.join(sorted(unknown)))
        scope = current_owner_scope()
        return lambda: works.start(scope, **{'goal': None, **p},
                                   source='screen')

    @app.post(BASE + '/{work_id}/cancel')
    @screen('cancel_work', lane='control', limit=EXTERNAL_SECONDS)
    def work_cancel(work_id: str, request: Request):
        judge('cancel_work', work_id)
        scope = current_owner_scope()
        return lambda: works.cancel(scope, work_id, by='person')

    @app.post(BASE + '/{work_id}/reopen')
    @screen('reopen_work')
    def work_reopen(work_id: str, request: Request):
        judge_screen(work_id)
        scope = current_owner_scope()
        return lambda: works.reopen(scope, work_id)

    @app.post(BASE + '/{work_id}/budget')
    @screen('set_work_budget')
    def work_budget(work_id: str, p: dict, request: Request):
        judge_screen(work_id)
        if 'budget_seconds' not in p:
            raise HTTPException(400, 'budget_seconds を指定してください。'
                                     '上限を外すときは null にします')
        scope = current_owner_scope()
        return lambda: works.set_budget(scope, work_id, p['budget_seconds'])
