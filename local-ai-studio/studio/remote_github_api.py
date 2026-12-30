# -*- coding: utf-8 -*-
"""外部プロジェクト開発方式 B（GitHub）の固定操作のREST面（設計ID R）。

integration.py から、内容を変えずに分けた。引数の関数は、判定と承認要求の
共通の入口（integration.py）で作ったもの。
"""
from fastapi import Request

from .tool_lanes import EXTERNAL_SECONDS, LANES, refusal


def install_github_routes(app,remote,_screen,_require_capability,_require_resource):
    @app.post('/api/v1/remote/github/verify')
    async def remote_github_verify(p:dict):
        _require_capability('github_verify_sha');_require_resource('github_verify_sha',p)
        try:return await LANES.run('work','github_verify',remote.github_verify,p['source'],p['sha'],p['job_id'],p.get('profile','default'),limit=EXTERNAL_SECONDS)
        except Exception as e:raise refusal(e)
    # B方式の出口実行REST。書き込みは allow_github_write + confirm=true が
    # サービス側で必須（dry_run は事前条件確認のみ）。ロール分類は
    # /api/v1/remote/ 配下として operator の remote カテゴリになる。
    @app.post('/api/v1/remote/github/exit-status')
    async def remote_github_exit_status(p:dict):
        _require_capability('github_exit_status');_require_resource('github_exit_status',p)
        try:return await LANES.run('work','github_exit_status',remote.github_exit_status,p['source'],p.get('job_id'),p.get('profile','default'),limit=EXTERNAL_SECONDS)
        except Exception as e:raise refusal(e)
    @app.post('/api/v1/remote/github/branch/create')
    @_screen('github_create_work_branch',limit=EXTERNAL_SECONDS,catch=Exception)
    def remote_github_branch_create(p:dict,request:Request):
        _require_capability('github_create_work_branch');_require_resource('github_create_work_branch',p)
        return lambda:remote.github_create_branch(p['source'],p['base_sha'],p['job_id'],p.get('confirm',False),p.get('dry_run',False))
    @app.post('/api/v1/remote/github/pull-request/create')
    @_screen('github_create_pull_request',limit=EXTERNAL_SECONDS,catch=Exception)
    def remote_github_pr_create(p:dict,request:Request):
        _require_capability('github_create_pull_request');_require_resource('github_create_pull_request',p)
        return lambda:remote.github_create_pr(p['source'],p['sha'],p['job_id'],p['title'],p.get('body',''),p.get('profile','default'),p.get('confirm',False),p.get('dry_run',False))
    @app.post('/api/v1/remote/github/pull-request/merge')
    @_screen('github_merge_pull_request',limit=EXTERNAL_SECONDS,catch=Exception)
    def remote_github_pr_merge(p:dict,request:Request):
        _require_capability('github_merge_pull_request');_require_resource('github_merge_pull_request',p)
        return lambda:remote.github_merge_pr(p['source'],p['pr_number'],p['sha'],p['job_id'],p.get('profile','default'),p.get('method','merge'),p.get('confirm',False),p.get('dry_run',False))
    @app.post('/api/v1/remote/github/branch/delete')
    @_screen('github_delete_work_branch',limit=EXTERNAL_SECONDS,catch=Exception)
    def remote_github_branch_delete(p:dict,request:Request):
        _require_capability('github_delete_work_branch');_require_resource('github_delete_work_branch',p)
        return lambda:remote.github_delete_branch(p['source'],p.get('sha'),p.get('job_id'),p.get('confirm',False),p.get('dry_run',False))
