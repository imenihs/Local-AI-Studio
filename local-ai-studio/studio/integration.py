"""FastAPI integration and minimal stateless MCP 2025-03-26/2025-06-18 adapter."""
# FastAPIへのREST登録と、ステートレスなMCPアダプタ（tools/list・
# tools/call）を担う接続層。業務ロジックは Jobs / Workflows / GitTools /
# RemoteService 等へ委譲し、ここでは入出力変換と入口確認に徹する。
# 権限設定そのものはMCPからは変更できず、ローカル設定と、許可ネットワーク
# 直接アクセスまたは admin ユーザセッションの Web UI だけが変更経路になる。
import asyncio, inspect, json, time
from pathlib import Path, PurePosixPath
from contextlib import closing
from fastapi import HTTPException,Request
from fastapi.responses import JSONResponse,Response
from .jobs import Jobs
from .version import APP_VERSION
from .isolated_exec import IsolatedExec
from .isolated_runs import IsolatedRuns, wants_background, with_hint
from .isolated_runs_api import install_isolated_runs
from .tool_lanes import EXTERNAL_SECONDS, LANES, install as install_lanes, off_loop, refusal
from .workflows import Workflows
from .vram import measure,load_probe,model_identity
from .vram_policy import select_verified_context
from .verification import verify_text
from .test_runner import host_execution_enabled,test_profile_names
from . import web_sources
from .textutil import fit_text
from .git_targets import GitTargets, git_block_reasons, git_confirmation, judge_git
from .git_tools import GitTools, make_git_tools
from .remote_service import RemoteService
from .capability_settings_api import install_capability_settings
from .remote_settings import (RemoteSettingsStore, SettingsError,
                              require_allowed_client, settings_summary)
from .agent_server import AgentError
from .full_regression import health_summary as full_regression_summary
from .permission_status import effective_permission, permission_status
from .capability_registry import EXECUTION_ID_ALIASES, JOB_ID_ALIASES, SESSION_ID_ALIASES, authorize_alias, authorize_both, authorize_operation, registry_summary as capability_registry_summary, resource_ids_for_alias, resource_ids_for_job_request, resource_ids_for_workflow_request, WORKFLOW_ID_ALIASES, workspace_names_for_root
from .hidden_rows import hidden_check
from .access_audit import configured_retention
from .guard_copy import install_guard_copy
from . import candidate_check
from .candidate_contract import MCP
from .edit_mismatch import explained
from .instruction_first import with_rules
from .jobs.paths import JobInProgress
from .promotion import promote_candidate, rollback_candidate
from .rest_approvals import approvable, stop_unapproved
from .studio_control import StudioControl
from .chat_agent import ChatAgentTools
from .ownership import SHARED, request_scope
from .approval_ranges import range_outcome, range_target
from .approvals import ApprovalService, readable, target_state
from .approvals_api import install_approvals
from .connections import active_role
from .local_rules_api import rules_for
from .mcp_person import McpCaller
from .user_auth import DEV_ROLES, is_admin_session
from .resource_grants_api import install_resource_grants
from .context import ceiling
from .mcp_tools import build_mcp_tools, mcp_lane, mcp_limit
from .loop_watchdog import WATCHDOG as LOOP_WATCHDOG
from .delegate_api import install_delegations
from .delegate_service import DelegateService
from .delegation import (PARTIAL_ANSWER_MAX_CHARS, DelegateFailure, ROLES as DELEGATION_ROLES, classify_delegate_failure, delegate_failure_message, model_for as delegation_model, new_partial_sink, partial_answer_of, validate_override)
from .delegation_session import (CORRECTION_MAX, EXTENSION_RATIO, FETCH_MAX, SessionStore, build_file_context, evidence_refs, parse_fetch_requests, resolve_budget, sha256_text, validate_answer)
from fastapi.responses import FileResponse



# アプリ起動時に一度だけ呼ばれ、各サブシステムを生成してルートを登録する。
# ask はモデル呼び出し、probe/gpu_lock はVRAM計測用で、未提供なら
# 該当機能は503で明示的に無効化される（黙って動いたふりをしない）。
def install(app,db,base,config,ask,url,probe=None,gpu_lock=None):
    install_lanes(app)
    remote=RemoteService(base,config)
    jobs=Jobs(db,base,config,ask,remote_service=remote)
    # 隔離した調査コマンド（AK）。MCP・チャット・状態表示が同じ1つを使う。
    isolated=IsolatedExec(jobs,config);jobs.isolated=isolated;remote.isolated=isolated
    runs=IsolatedRuns(isolated,db,configured_retention(base));jobs.isolated_runs=runs
    # 秘密鍵ファイルの所在だけを列挙する（中身はここでは読まない）。
    # GitTools 側がこの一覧でコミット混入検査と出力の秘匿を行う。
    def secret_files():
        runtime=Path(base).parent/'runtime'
        return [Path(base)/'api-key.txt',*sorted((runtime/'keys').glob('*.txt')),*sorted((runtime/'mcp-gateway').glob('*.txt'))]
    # §80: 拒否は、登録名ではなく実際のリポジトリ・ブランチ・リモートで判定する。
    git_targets=GitTargets(config,base)
    git=make_git_tools(Path(base).parent,config,secret_files,guard=git_targets.block_reasons,confirm_guard=git_targets.confirm_reasons)
    git_by_workspace={}
    # ワークスペースごとに GitTools を分ける。登録済み名以外は
    # jobs.workspace_root が拒否するため、任意リポジトリへは到達できない。
    # 各ワークスペース直下の api-key.txt /.env も秘匿対象に追加する。
    def git_for(workspace=None):
        # No workspace: legacy default, the Local AI Studio repository itself.
        # A registered workspace name targets that project's repository.
        if workspace is None:return git
        if workspace not in git_by_workspace:
            root=jobs.workspace_root(workspace)
            extra=[root/'api-key.txt',root/'.env']
            git_by_workspace[workspace]=make_git_tools(root,config,lambda extra=extra:secret_files()+extra,workspace=workspace,guard=git_targets.block_reasons,confirm_guard=git_targets.confirm_reasons)
        return git_by_workspace[workspace]
    workflows=Workflows(jobs)
    control=StudioControl(base,config,jobs,workflows,gpu_lock)
    remote_settings=RemoteSettingsStore(base)
    grants=install_resource_grants(app,db,base,config,jobs,lambda:delegate_service.active_workspaces())
    # 家族限定実行解禁の実判定。admin以外の個別ユーザーは割当済み資源・
    # 本人のジョブだけに触れ、実行投入は confirm=true（実行前確認）と
    # auto_promote/remote 禁止を必須とする。所有者admin（2026-12-17
    # ユーザ決定）と共有資格は従来どおり全ジョブ・全資源に触れる。
    def _individual(request):
        p=getattr(request.state,'principal',None) or {}
        if p.get('kind') in ('user','gateway_user') \
                and p.get('role') != 'admin':
            return p
        return None
    # §58共通判定: REST同等入口もMCPと同じスイッチ判定を通す。
    # allow_*必要条件は他入口の既存ゲート（admin・確認等）と異なるため
    # ここでは強制せず、スイッチ明示無効だけを止める（実効不変）。
    # 既存の所有者・割当・確認判定へのANDであり置き換えない。
    # 未設定時は実効不変。管理設定・正式反映承認面・エージェント
    # 内部配送は対象外（診断・復旧と実行中配送を締め出さない）。
    # §70/§72/§88: 確認付き許可の操作は、承認されるまで実行しない。状態を
    # 変える操作は _screen で承認要求を作り、ほかは頼み方を返して止める。
    _stop_unapproved=stop_unapproved
    def _screen(tool,lane='work',**options):return approvable(lambda:approvals,jobs,git_for,tool,lane,**options)
    def _require_capability(alias):
        decision=authorize_alias(config,alias)
        _stop_unapproved(decision)
        if decision['switch_blocked'] or decision['principal_blocked']:
            raise HTTPException(403,'共通判定で停止: '+'; '.join(decision['reasons']))
    def _require_operation(operation_id):
        decision=authorize_operation(config,operation_id)
        _stop_unapproved(decision)
        if not decision['allowed'] and not decision.get('confirmation_required'):
            raise HTTPException(403,'共通判定で停止: '+'; '.join(decision['reasons']))
    # §62資源判定: 引数から資源を導出できるREST入口で、資源×操作の
    # 明示拒否（不正値含む）だけを併せて止める。未設定時は実効不変で、
    # allow_*必要条件は§58どおり他入口では強制しない。
    # §71: workspace省略のgit操作は git_for(None)＝本体の親フォルダへ
    # 作用する。判定もその場所の登録名で行い、実行対象と一致させる。
    def _git_default():
        return workspace_names_for_root(config,base,Path(base).parent)
    # §71: 省略時に記録側の対象で動く入口は、判定の前に対象を確定して
    # 引数へ入れる。判定した引数をそのまま実行へ渡す。未知の作業は
    # 変更せず、従来のエラー経路に委ねる。
    def _resolve_args(alias,args):
        # 候補を確かめる命令の対象は、候補の記録から決める（§96）。
        if alias=='run_isolated_command' and isinstance(args,dict) and args.get('candidate_id') and args.get('workspace') is None:
            return {**args,'workspace':candidate_check.workspace_of(jobs,args['candidate_id'])}
        if alias!='continue_work_session' or not isinstance(args,dict) or args.get('workspace') is not None:return args
        try:recorded=get_work_session(args.get('work_session_id')).get('workspace')
        except Exception:return args
        return {**args,'workspace':recorded} if recorded else args
    def _agent_resources(alias,args,known,error):
        # §65: agent_id未指定一覧は全登録agentを判定対象にし、
        # 取消はjob_idからagentを解決する。未知ジョブは導出せず
        # 従来エラー経路を変えない。
        args=args if isinstance(args,dict) else {}
        if alias=='agent_list_jobs' and not args.get('agent_id'):
            return list(known) or (['agent:*'] if error else [])
        if alias in ('agent_submit_operation','agent_list_jobs') and args.get('agent_id'):
            return ['agent:'+str(args['agent_id'])]
        if alias=='agent_cancel_job':
            agent_id,job_error=remote.agent_job_agent_id(args.get('job_id'))
            if agent_id:return ['agent:'+str(agent_id)]
            return ['agent:*'] if job_error else []
        if alias in WORKFLOW_ID_ALIASES:
            # 未知・壊れた記録では導出しない（ジョブIDの§63と同じ）。
            try:return resource_ids_for_workflow_request(workflows.recorded_request(args.get('id')))
            except Exception:return []
        ids=resource_ids_for_alias(alias,args,git_default=_git_default())
        if alias in EXECUTION_ID_ALIASES:ids+=['workspace:'+name for name in [runs.workspace_of(args.get('execution_id'))] if name]
        # §86: 委任・作業の番号だけの入口は、記録にある対象でも判定する。
        if alias in SESSION_ID_ALIASES or (alias.startswith('delegate_') and args.get('session_id')):
            ids+=['workspace:'+name for name in delegate_service.recorded_workspaces(args.get('session_id'),args.get('work_session_id'))]
        return list(dict.fromkeys(ids))
    def _hidden():
        # §86: 一覧から、止めた対象の行を除く。
        known,error=remote.agent_resource_ids()
        return hidden_check(config,known=known,error=error)
    def _require_resource(alias,args):
        known,error=remote.agent_resource_ids()
        decision=authorize_alias(config,alias,_agent_resources(alias,args,known,error),extra_known_resources=known,known_error=error)
        decision=judge_git(decision,config,git_for,alias,args.get('workspace'))
        _stop_unapproved(decision)
        if decision['resource_blocked'] or decision['principal_blocked']:
            raise HTTPException(403,'共通判定で停止: '+'; '.join(decision['reasons']))
    def _require_operation_resource(operation_id,resource_ids):
        known,error=remote.agent_resource_ids()
        decision=authorize_operation(config,operation_id,resource_ids,extra_known_resources=known,known_error=error)
        _stop_unapproved(decision)
        if decision['resource_blocked'] or decision['principal_blocked']:
            raise HTTPException(403,'共通判定で停止: '+'; '.join(decision['reasons']))
    # §63ジョブ経由の資源解決: ジョブ記録のrequestから資源を導出して
    # 資源×操作の明示拒否をANDする。所有者判定の後に呼ぶこと
    # （他者の資源IDを拒否理由へ出さない）。未知ジョブ・壊れた
    # requestでは導出せず従来のエラー経路を変えない。
    def _job_resource_ids(id,overrides=None):
        try:request=jobs.raw_request(id)
        except Exception:return []
        return resource_ids_for_job_request(request,overrides)
    def _require_job_resource(alias,id,overrides=None):
        known,error=remote.agent_resource_ids()
        decision=authorize_alias(config,alias,_job_resource_ids(id,overrides),extra_known_resources=known,known_error=error)
        _stop_unapproved(decision)
        if decision['resource_blocked'] or decision['principal_blocked']:
            raise HTTPException(403,'共通判定で停止: '+'; '.join(decision['reasons']))
    def _explained(call,caller=None):
        # 編集の場所が決まらないとき、同じファイルを今読める相手にだけ中身を見せる（§97）。
        def judge(alias,args):
            if caller:caller.check(alias,args)
            known,error=remote.agent_resource_ids()
            return authorize_alias(config,alias,_agent_resources(alias,args,known,error)+_job_resource_ids(args.get('id')),extra_known_resources=known,known_error=error)
        return explained(call,judge,config)
    def _known_principals():
        # §67: DB登録user全件（無効化済み含む）を既知主体として渡す。
        # ユーザ名は出さず不変user_idのみ。読取失敗は診断を落とさず
        # (ids, error) で返す。状態確認で空DBは作らない。
        try:
            with closing(db()) as c:
                rows=c.execute('SELECT user_id FROM auth_users').fetchall()
            return ['user:'+str(r[0]) for r in rows if r[0]],None
        except Exception as e:
            return [],str(e)[:500]
    def _require_grant(request,workspace):
        p=_individual(request)
        if p is None:return None
        if p.get('role') not in DEV_ROLES or not p.get('user_id'):
            raise HTTPException(403,'開発権限がありません')
        if workspace not in grants.list_for(p['user_id']):
            raise HTTPException(404,'RESOURCE_NOT_AVAILABLE')
        return p
    def _require_own_job(request,id):
        p=_individual(request)
        if p is None:return None
        try:req=jobs.raw_request(id)
        except KeyError:raise HTTPException(404,'Unknown job')
        if req.get('owner_id')!=p.get('user_id'):
            raise HTTPException(404,'Unknown job')
        return p
    def _execution_payload(request,p):
        principal=_individual(request)
        if principal is None:return p,None
        if not isinstance(p,dict):raise HTTPException(400,'Expected object')
        if p.get('confirm') is not True:
            raise HTTPException(400,'実行前確認が必要です（confirm=true）。実行内容: workspace=%s goal=%s mode=%s' % (p.get('workspace','self'),str(p.get('goal',''))[:120],p.get('mode','auto')))
        if p.get('auto_promote') or p.get('remote'):
            raise HTTPException(403,'個別ユーザーはauto_promote/remoteを使えません。正式反映は承認後です')
        _require_grant(request,p.get('workspace','self'))
        return {k:v for k,v in p.items() if k!='confirm'},principal['user_id']
    # ローカル承認系 (設定変更・候補の正式反映・Web UI git操作) の共通ゲート。
    # 許可するのは次のどちらか:
    #   1. admin ロールのユーザセッション (直接ログイン、または中継経由の
    #      署名付きユーザ申告)。プロキシ経由でも可。これがユーザログインの
    #      目的で、operator/chat セッションはここでは通らない。
    #   2. 許可ネットワーク (localhost/LAN/VPN) からの直接アクセス。
    #      未ログイン/APIキー/operator・chat の直接アクセスは従来どおり。
    # 中継経由の主体 (gateway_user の operator/chat、ユーザログインでない
    # gateway_key) は送信元が localhost に見えても 2. には数えず拒否する。
    # 主体は app.py のミドルウェアが認証済みのものだけを入れるため、
    # ここでヘッダや Cookie を再解釈しない (偽装面を増やさない)。
    def _require_allowed_network(request):
        principal=getattr(request.state,'principal',None) or {}
        if is_admin_session(principal):return
        if principal.get('kind') in ('gateway_user','gateway_key'):
            raise HTTPException(403,'設定変更・正式反映・git操作は、許可ネットワークからの直接アクセス、またはadminロールでログインした場合のみ許可されます（プロキシ経由のoperator/chat・キーセッションでは変更できません）')
        allowed=((config.get('development') or {}).get('remote') or {}).get('config_allowed_networks')
        try:require_allowed_client(request.client.host if request.client else None,request.headers,allowed)
        except SettingsError as e:raise HTTPException(403,str(e))
    # 監査ログ用の主体表記。admin セッション経由の変更はユーザ名を残し、
    # 許可ネットワーク直接アクセスは従来どおり allowed_network とする。
    def _audit_client(request):
        principal=getattr(request.state,'principal',None) or {}
        if is_admin_session(principal):return 'admin:'+str(principal.get('username'))
        return 'allowed_network'
    jobs.workflows=workflows
    # VRAM計測履歴は直近1000件だけ保持する。無制限に溜めるとDBが肥大し、
    # 古い計測を根拠にコンテキスト上限を誤判定する材料にもなるため。
    def store_measurement(result):
        with closing(db()) as c:
            c.execute('INSERT INTO vram_measurements(measurement,created) VALUES (?,?)',(json.dumps(result,ensure_ascii=False),time.time()))
            c.execute('DELETE FROM vram_measurements WHERE id <= (SELECT id FROM vram_measurements ORDER BY id DESC LIMIT 1 OFFSET 1000)');c.commit()
    def _measurement_record(row):
        # 壊れた計測行1件で履歴・ポリシー全体を落とさない。
        try:record=json.loads(row)
        except (TypeError,ValueError):return None
        return record if isinstance(record,dict) else None
    async def gpu():
        vm=config.get('vram_management',{})
        result=await measure(url,vm.get('gpu_index',0) if isinstance(vm,dict) else 0)
        await LANES.run('control','VRAM記録',store_measurement,result)
        return result
    # 専門家委任・Web取得は studio/delegate_service.py（設計ID Rで分割）。
    delegate_service=DelegateService(config,base,ask,jobs);delegate_service.agent_ids=remote.agent_resource_ids
    web_enabled=delegate_service.web_enabled
    specialist=delegate_service.specialist
    get_delegation_session=delegate_service.get_delegation_session
    list_delegation_sessions=delegate_service.list_delegation_sessions
    list_work_sessions=delegate_service.list_work_sessions
    get_work_session=delegate_service.get_work_session
    continue_work_session=delegate_service.continue_work_session
    reject_delegation_session=delegate_service.reject_delegation_session
    record_delegation_outcome=delegate_service.record_delegation_outcome
    cancel_delegation_session=delegate_service.cancel_delegation_session
    web_page=delegate_service.web_page
    web_raw=delegate_service.web_raw
    _role_model_ok=delegate_service._role_model_ok
    install_delegations(app,delegate_service,_screen,_require_capability,_require_resource,_hidden,lambda request,name:_require_grant(request,name),_individual)
    install_isolated_runs(app,runs,_screen,_require_capability,_require_resource,_hidden)
    # またはモデル/GPU/ドライバが一致しない場合は手動上限のままにし、
    # 未検証の上限を「検証済み」と表示しない。
    async def refresh_policy():
        vm=config.get('vram_management',{});vm=vm if isinstance(vm,dict) else {};now=time.time()
        def read():
            with closing(db()) as c:return [r[0] for r in c.execute('SELECT measurement FROM vram_measurements ORDER BY id DESC LIMIT 1000')]
        rows=await LANES.run('work','VRAM記録の読取',read)
        records=[r for r in (_measurement_record(row) for row in rows) if r is not None]
        corrupt=len(rows)-len(records)
        full=[r for r in records if r.get('probe_kind')=='full_context_validation']
        # フル検証記録が無くても実機GPUとモデル同一性は実測して表示する。
        # hardware=null/identity_verified=false の固定表示は未計測と誤読される。
        limits={};details={};hardware=await measure(url,vm.get('gpu_index',0))
        gpu_info=(hardware or {}).get('gpu') or {}
        auto=bool(vm.get('auto_select_verified',True))
        for alias,tag in config['models'].items():
            cap=ceiling(config,alias,include_runtime=False);identity=await model_identity(url,tag)
            selected=select_verified_context(full,model=alias,digest=identity,gpu_uuid=gpu_info.get('uuid'),driver=gpu_info.get('driver'),now=now,manual_cap=cap,min_free_mib=vm.get('min_free_mib',256),max_age_seconds=vm.get('measurement_max_age_seconds',2592000),min_generation_tps=vm.get('min_generation_tps',0.0))
            # auto_select無効時は表示だけでなく実行時上限へも適用しない。
            if selected is not None and auto:limits[alias]=selected
            details[alias]={'manual_cap':cap,'verified_context':selected,'effective_context':min(cap,selected) if selected is not None and auto else cap,'identity_verified':bool(identity and gpu_info.get('uuid') and gpu_info.get('driver'))}
        config['_runtime_vram_policy']={'limits':limits,'expires':time.time()+300}
        verified=any(d['verified_context'] is not None for d in details.values())
        return {'auto_select_verified':auto,'models':details,'hardware':gpu_info or None,'measurement_errors':hardware.get('errors',[]),'corrupt_records':corrupt,'valid_for_seconds':300,'note':'Verified contexts come from full-context validation only.' if verified else 'No full validation means manual limits only; not certified.'}
    policy_task=None
    async def refresh_if_measured():
        if config.get('vram_management',{}).get('auto_select_verified',True):
            with closing(db()) as c:
                has_full=any((rec:=_measurement_record(r[0])) is not None and rec.get('probe_kind')=='full_context_validation' for r in c.execute('SELECT measurement FROM vram_measurements ORDER BY id DESC LIMIT 1000'))
            if has_full:await refresh_policy()
    # 定期更新に失敗したら実行時ポリシーを破棄する。期限切れの検証結果を
    # 有効なものとして使い続け、VRAM不足で落ちる事態を避けるため。
    async def policy_loop():
        while True:
            await asyncio.sleep(120)
            try:await refresh_if_measured()
            except Exception:
                # Expired/stale verification must not be advertised as valid.
                config.pop('_runtime_vram_policy',None)
    @app.on_event('startup')
    async def refresh_vram_at_startup():
        nonlocal policy_task
        try:await refresh_if_measured()
        except Exception:config.pop('_runtime_vram_policy',None)
        policy_task=asyncio.create_task(policy_loop())
    @app.on_event('shutdown')
    async def stop_policy_task():
        if policy_task:
            policy_task.cancel()
            await asyncio.gather(policy_task,return_exceptions=True)

    @app.get('/api/v1/vram/policy')
    async def vram_policy():
        _require_capability('get_vram_policy');return await refresh_policy()
    @app.get('/api/v1/vram')
    async def vram():
        _require_capability('get_vram_status');return await gpu()
    @app.post('/api/v1/vram/benchmark')
    # ベンチマークは明示実行のみ。モデルとコンテキストは設定上限内の
    # 既定候補からだけ選べ、GPUロックで通常推論と競合させない。
    async def benchmark(p:dict):
        _require_capability('benchmark_vram')
        if probe is None:raise HTTPException(503,'Benchmark unavailable')
        alias=p.get('model');ctx=p.get('num_ctx')
        kind=p.get('kind','short')
        if kind not in ('short','full'):raise HTTPException(400,'kind must be short or full')
        if alias not in config['models'] or type(ctx)!=int or ctx not in (1024,2048,4096,8192,16384,24576,32768,65536,131072) or ctx>ceiling(config,alias,include_runtime=False):raise HTTPException(400,'Invalid model/context; within configured limit only')
        if gpu_lock is None:raise HTTPException(503,'GPU lock unavailable')
        async with gpu_lock:
            vm=config.get('vram_management',{});vm=vm if isinstance(vm,dict) else {}
            raw_timeout=vm.get('benchmark_timeout_seconds',300)
            timeout=max(30,min(900,raw_timeout)) if type(raw_timeout) in (int,float) else 300
            result=await load_probe(url,alias,ctx,probe,vm.get('gpu_index',0),kind=kind,tag=config['models'][alias],timeout=timeout)
        store_measurement(result)
        if kind=='full':result['policy']=await refresh_policy()
        return result
    @app.get('/api/v1/vram/history')
    def vram_history():
        _require_capability('get_vram_history')
        with closing(db()) as c:rows=[r[0] for r in c.execute('SELECT measurement FROM vram_measurements ORDER BY id DESC LIMIT 30')]
        return [rec if rec is not None else {'data_corrupt':True,'error':'measurement record is not a JSON object'} for rec in (_measurement_record(row) for row in rows)]
    @app.post('/api/v1/delegate')
    # 以下REST群は薄い変換層。検証と権限判断は委譲先に集約し、
    # ValueError は400、未知IDは404へ写すだけに留める。
    # ここに個別の許可判定を増やすと、MCP側と基準がずれる危険がある。
    async def delegate(p:dict,request:Request):
        # generalはMCP aliasが無いためoperation単位で判定する（§58）。
        if p.get('role') in ('planning','code','design','review','test_design'):
            _require_capability('delegate_'+p['role']);_require_resource('delegate_'+p['role'],p)
        elif p.get('role')=='general':
            _require_operation('model.delegate')
            # 前の委任を引き継ぐときは、その対象でも判定する（§86）。
            ids=_agent_resources('delegate_general',p,(),None)
            if ids:_require_operation_resource('model.delegate',ids)
        if p.get('workspace') is not None:_require_grant(request,p.get('workspace'))
        elif _individual(request) is not None and p.get('files'):_require_grant(request,'self')
        try:return await specialist(p.get('role'),p.get('prompt'),workspace=p.get('workspace'),files=p.get('files'),model=p.get('model'),thinking=p.get('thinking'),budget_class=p.get('budget_class'),budget_seconds=p.get('budget_seconds'),purpose=p.get('purpose'),acceptance=p.get('acceptance'),output_format=p.get('output_format','prose'),session_id=p.get('session_id'),async_mode=p.get('async_mode',False),may_run=_individual(request) is None)
        except DelegateFailure as e:raise HTTPException(400,_delegate_failure_result(e))
        except ValueError as e:raise HTTPException(400,str(e))
    @app.post('/api/v1/verify')
    @off_loop('work','verify_code')
    def verify(p:dict):
        _require_capability('verify_code')
        if not isinstance(p.get('name'),str) or not isinstance(p.get('text'),str) or len(p['text'])>200000:raise HTTPException(400,'name and bounded text required')
        return verify_text(p['name'],p['text'])
    @app.get('/api/v1/dev/workspaces/{workspace}/files')
    def list_sources(workspace:str,request:Request):
        _require_grant(request,workspace);_require_capability('list_workspace_files');_require_resource('list_workspace_files',{'workspace':workspace})
        try:return jobs.workspace_files(workspace)
        except ValueError as e:raise HTTPException(400,str(e))
    @app.post('/api/v1/dev/read-source')
    def read_source(p:dict,request:Request):
        _require_grant(request,p.get('workspace','self'));_require_capability('read_workspace_source');_require_resource('read_workspace_source',p)
        try:return jobs.read_source(p.get('workspace','self'),p.get('file'),p.get('start',1),p.get('end',120))
        except (ValueError,OSError) as e:raise HTTPException(400,str(e))
    @app.post('/api/v1/dev/jobs',status_code=202)
    @_screen('submit_development_job',missing='Unknown job')
    def submit(p:dict,request:Request):
        _require_capability('submit_development_job');_require_resource('submit_development_job',p)
        payload,owner_id=_execution_payload(request,p)
        return lambda:_explained(lambda:jobs.submit(payload,owner_id=owner_id,rules_for=rules_for(request)))
    @app.get('/api/v1/dev/jobs/{id}')
    @off_loop('control','get_development_job')
    def status(id:str,request:Request):
        _require_own_job(request,id);_require_capability('get_development_job');_require_job_resource('get_development_job',id)
        try:return jobs.describe(id)
        except KeyError:raise HTTPException(404,'Unknown job')
    @app.get('/api/v1/dev/jobs')
    @off_loop('control','list_development_jobs')
    def list_jobs(request:Request,limit:int=30,offset:int=0,status:str|None=None,q:str|None=None):
        p=_individual(request)
        # 個別ユーザーで本人IDが無い場合は全件へ倒さず閉じる。
        if p is not None and not p.get('user_id'):
            raise HTTPException(403,'開発権限がありません')
        _require_capability('list_development_jobs')
        try:
            # 本人フィルタは取得層（SQL）でLIMIT前に効かせる。
            return jobs.list(limit,offset,status,q,
                             owner_id=p['user_id'] if p else None,hidden=_hidden())
        except ValueError as e:raise HTTPException(400,str(e))
    @app.get('/api/v1/dev/jobs/{id}/events')
    @off_loop('control','get_development_events')
    def job_events(id:str,request:Request,after:int=0,limit:int=100):
        _require_own_job(request,id);_require_capability('get_development_events');_require_job_resource('get_development_events',id)
        try:return jobs.events(id,after,limit)
        except KeyError:raise HTTPException(404,'Unknown job')
        except ValueError as e:raise HTTPException(400,str(e))
    @app.post('/api/v1/dev/jobs/{id}/retry',status_code=202)
    @_screen('retry_development_job',missing='Unknown job')
    def retry(id:str,p:dict,request:Request):
        _require_own_job(request,id);_require_capability('retry_development_job');_require_job_resource('retry_development_job',id,p if isinstance(p,dict) else None)
        if _individual(request) is not None:
            if p.get('confirm') is not True:raise HTTPException(400,'実行前確認が必要です（confirm=true）')
            if p.get('auto_promote') or p.get('remote'):raise HTTPException(403,'個別ユーザーはauto_promote/remoteを使えません')
            p={k:v for k,v in p.items() if k!='confirm'}
        return lambda:_explained(lambda:jobs.retry(id,p))
    @app.post('/api/v1/dev/jobs/{id}/source')
    def candidate_source(id:str,p:dict,request:Request):
        _require_own_job(request,id);_require_capability('read_candidate_source');_require_job_resource('read_candidate_source',id)
        try:return jobs.candidate_source(id,p.get('file'),p.get('start',1),p.get('end',120))
        except KeyError:raise HTTPException(404,'Unknown job')
        except (ValueError,OSError) as e:raise HTTPException(400,str(e))
    @app.get('/api/v1/dev/ide-diagnostics')
    def ide_diagnostics():
        _require_capability('get_ide_diagnostics');return jobs.events_store.ide_history()
    @app.get('/api/v1/dev/health')
    # ヘルス情報は有効化フラグや件数などのメタ情報のみを返し、
    # 鍵や設定値そのものは含めない。外部から到達範囲を確認するための面。
    @off_loop('control','get_development_health')
    def health_api():
        return health()
    def health():
        return {'version':APP_VERSION,'tool_lanes':LANES.snapshot(),'development_enabled':config.get('development',{}).get('enabled',False),'source_read_enabled':effective_permission(config.get('development',{}),'allow_source_read'),'log_model_text':config.get('development',{}).get('log_model_text',False),'patch_enabled':effective_permission(config.get('development',{}),'allow_supervisor_patch'),'deterministic_patch_enabled':jobs.deterministic_patch_enabled(),'auto_promote_enabled':effective_permission(config.get('development',{}),'allow_auto_promote'),'mcp_restart_enabled':control.restart_enabled(),'supervisor_patch_max_files':jobs.supervisor_patch_max_files(),'active_jobs':len(jobs.active),'active_workflows':len(workflows.active),'gpu_locked':gpu_lock.locked() if gpu_lock is not None else None,'modes':['auto','direct','patch','deterministic_patch'],'host_test_execution_requires_opt_in':True,'host_test_execution_enabled':host_execution_enabled(config),'web_fetch_enabled':web_enabled(),'git_tools_enabled':git.settings()[0],'git_commit_enabled':all(git.settings()),'git_pull_enabled':git.settings()[0] and git.pull_enabled(),'git_push_enabled':git.settings()[0] and git.push_enabled(),'web_tools':['read_web_page','summarize_web_page','fetch_url_raw'],'workspaces':sorted(config.get('development',{}).get('workspaces',{'self':str(base)})) if isinstance(config.get('development',{}).get('workspaces',{}),dict) else [],'test_profiles':test_profile_names(config),'permissions':permission_status(config),'capability_registry':capability_registry_summary(config,[t['name'] for t in build_mcp_tools()],extra_known_resources=remote.agent_resource_ids()[0],known_error=remote.agent_resource_ids()[1],extra_known_principals=_known_principals()[0],principal_known_error=_known_principals()[1]),'full_regression':full_regression_summary(base),'work_branch_configured':bool(str(config.get('development',{}).get('work_branch') or '').strip()),'record_stores':delegate_service.record_health(),'delegation':{'models':[{'alias':a,'thinking_supported':a in config.get('thinking_models',['qwen','gemma'])} for a in sorted(config.get('models',{}))],'role_models':{r:delegation_model(r,config) for r in DELEGATION_ROLES if _role_model_ok(r,config)}},'remote':remote.status()}
    @app.post('/api/v1/dev/workflows',status_code=202)
    @_screen('submit_development_workflow')
    def submit_workflow(p:dict,request:Request):
        _require_capability('submit_development_workflow');_require_resource('submit_development_workflow',p)
        return lambda:workflows.submit(p,rules_for=rules_for(request))
    @app.get('/api/v1/dev/workflows')
    @off_loop('control','list_development_workflows')
    def list_workflows(limit:int=30,offset:int=0):
        _require_capability('list_development_workflows')
        try:return workflows.list(limit,offset,hidden=_hidden())
        except ValueError as e:raise HTTPException(400,str(e))
    @app.get('/api/v1/dev/workflows/{id}')
    @off_loop('control','get_development_workflow')
    def get_workflow(id:str):
        _require_capability('get_development_workflow');_require_resource('get_development_workflow',{'id':id})
        try:return workflows.get(id)
        except KeyError:raise HTTPException(404,'Unknown workflow')
    @app.post('/api/v1/dev/workflows/{id}/resume',status_code=202)
    @_screen('resume_development_workflow',missing='Unknown workflow')
    def resume_workflow(id:str,request:Request):
        _require_capability('resume_development_workflow');_require_resource('resume_development_workflow',{'id':id})
        return lambda:workflows.resume(id)
    @app.delete('/api/v1/dev/workflows/{id}')
    @_screen('cancel_development_workflow','control',missing='Unknown workflow')
    def cancel_workflow(id:str,request:Request):
        _require_capability('cancel_development_workflow');_require_resource('cancel_development_workflow',{'id':id})
        return lambda:workflows.cancel(id)
    @app.get('/dev')
    def dashboard():return FileResponse(base/'static/dev.html')
    @app.get('/invite')
    def invite_page():return FileResponse(base/'static/invite.html')
    # 画面の殻の静的ファイルは列挙した名前だけを配信する（設計ID Rで
    # JS/CSSを機能分割。公開範囲は分割前と同じ殻だけ）。
    for _name,_media in (
            ('invite.css','text/css'),('invite.js','application/javascript'),
            ('dev.css','text/css'),('dev-components.css','text/css'),
            ('dev-accessibility.css','text/css'),
            ('approvals.js','application/javascript'),('approvals.css','text/css'),
            ('dev-core.js','application/javascript'),
            ('dev-jobs.js','application/javascript'),
            ('dev-workflows.js','application/javascript'),
            ('dev-delegations.js','application/javascript'),
            ('dev-runs.js','application/javascript'),
            ('remote.css','text/css'),('remote-components.css','text/css'),
            ('remote-accessibility.css','text/css'),
            ('remote.js','application/javascript'),
            ('remote-ops.js','application/javascript'),
            ('remote-admin.js','application/javascript'),
            ('remote-settings.js','application/javascript'),
            ('remote-settings-changes.js','application/javascript'),
            ('remote-settings-save.js','application/javascript'),
            ('remote-settings-grants.js','application/javascript'),
            ('remote-permissions.js','application/javascript')):
        def _serve_static(_name=_name,_media=_media):
            return FileResponse(base/'static'/_name,media_type=_media)
        app.get('/static/'+_name)(_serve_static)
    @app.get('/api/v1/dev/jobs/{id}/diff')
    def job_diff(id:str,request:Request,offset:int=0,limit:int=12000):
        _require_own_job(request,id);_require_capability('get_development_diff');_require_job_resource('get_development_diff',id)
        try:return jobs.diff(id,offset,limit)
        except KeyError:raise HTTPException(404,'Unknown job')
        except ValueError as e:raise HTTPException(400,str(e))
    @app.post('/api/v1/dev/jobs/{id}/promote')
    # 候補の正式反映。許可ネットワーク直接アクセス、または admin
    # ユーザセッション (プロキシ経由含む) で、差分確認 (diff_hash一致) と確認 (confirm=true) を
    # 経た場合だけ release_guard 経由で反映する。MCPからは到達できない。
    @_screen('approve_candidate_job',limit=None,missing='Unknown job')
    def promote_job(id:str,p:dict,request:Request):
        _require_allowed_network(request);_require_operation('release.apply');_require_operation_resource('release.apply',_job_resource_ids(id))
        if p.get('confirm') is not True:
            raise HTTPException(400,'正式反映には差分確認後の確認（confirm=true）が必要です')
        def run():
            jobs.require_possible(id,'release.apply',('ALREADY_APPLIED',));result=promote_candidate(base,id,p.get('diff_hash'))
            jobs.events_store.add(id,'promoted',changed=result.get('changed',[]),already_promoted=result.get('already_promoted',False))
            return result
        return run
    @app.post('/api/v1/dev/jobs/{id}/rollback')
    # 正式反映を元に戻す（A-02）。途中で止まった反映の復旧も同じ操作で行う。
    # 稼働版を書き換えるので、正式反映と同じ相手にだけ許す。
    @_screen('rollback_candidate_job',limit=None,missing='Unknown job')
    def rollback_job(id:str,p:dict,request:Request):
        _require_allowed_network(request);_require_operation('release.rollback');_require_operation_resource('release.rollback',_job_resource_ids(id))
        if p.get('confirm') is not True:
            raise HTTPException(400,'元に戻すには、確認（confirm=true）が必要です')
        def run():
            jobs.require_possible(id,'release.rollback');result=rollback_candidate(base,id)
            jobs.events_store.add(id,'promotion_rolled_back',changed=result.get('changed',[]))
            return result
        return run
    @app.post('/api/v1/dev/jobs/{id}/reject')
    # 候補の却下（§77）。候補は残し、理由だけを記録する。稼働版は変わらない
    # ので、個別ユーザーも自分のジョブなら行える。
    @_screen('reject_candidate_job',missing='Unknown job')
    def reject_job(id:str,p:dict,request:Request):
        owner=_require_own_job(request,id);_require_operation('task.reject');_require_operation_resource('task.reject',_job_resource_ids(id))
        return lambda:jobs.reject(id,p.get('reason'),actor='user:'+str(owner.get('username')) if owner else _audit_client(request))
    install_guard_copy(app,base,_require_allowed_network,lambda request:remote_settings.audit('guard_copied',{},client=_audit_client(request)))
    # Web UI git操作。固定操作のみ (状態/差分/ログ/コミット/revert) で、
    # 許可ネットワーク直接アクセス、または admin ユーザセッションだけ許可する。任意コマンドは受けない。
    @app.get('/api/v1/dev/git/status')
    def git_ui_status(request:Request,workspace:str|None=None,limit:int=20):
        _require_allowed_network(request);_require_capability('git_status');_require_resource('git_status',{'workspace':workspace})
        try:return git_for(workspace).ui_status(limit)
        except (ValueError,OSError) as e:raise HTTPException(400,str(e)[:1000])
    @app.post('/api/v1/dev/git/diff')
    def git_ui_diff(p:dict,request:Request):
        _require_allowed_network(request);_require_capability('git_diff');_require_resource('git_diff',p)
        try:return git_for(p.get('workspace')).diff(p.get('paths'),bool(p.get('staged',False)),p.get('commit'),p.get('offset',0),p.get('limit',12000))
        except (ValueError,OSError) as e:raise HTTPException(400,str(e)[:1000])
    @app.post('/api/v1/dev/git/commit')
    @_screen('git_commit',limit=EXTERNAL_SECONDS)
    def git_ui_commit(p:dict,request:Request):
        _require_allowed_network(request);_require_capability('git_commit');_require_resource('git_commit',p)
        if p.get('confirm') is not True:raise HTTPException(400,'コミットには確認（confirm=true）が必要です')
        return lambda:git_for(p.get('workspace')).commit(p.get('paths'),p.get('message'))
    @app.post('/api/v1/dev/git/revert')
    @_screen('git_revert',limit=EXTERNAL_SECONDS)
    def git_ui_revert(p:dict,request:Request):
        _require_allowed_network(request);_require_operation('git.revert');_require_operation_resource('git.revert',['workspace:'+str(n) for n in ([p['workspace']] if p.get('workspace') else _git_default())])
        _git=git_block_reasons(config,git_for,'git.revert',p.get('workspace'))
        if _git:raise HTTPException(403,'共通判定で停止: '+'; '.join(_git))
        _stop_unapproved(git_confirmation(config,git_for,'git.revert',p.get('workspace')))
        if p.get('confirm') is not True:raise HTTPException(400,'revertには確認（confirm=true）が必要です')
        return lambda:git_for(p.get('workspace')).revert(p.get('commit'))
    @app.delete('/api/v1/dev/jobs/{id}')
    @_screen('cancel_development_job','control',missing='Unknown job')
    def cancel(id:str,request:Request):
        _require_own_job(request,id);_require_capability('cancel_development_job');_require_job_resource('cancel_development_job',id)
        return lambda:jobs.cancel(id)
    # MCPツール定義は studio/mcp_tools.py（設計ID Rで分割）。
    tools=build_mcp_tools()
    # 許可する。送信元IPは直接接続で判定しX-Forwarded-Forは信頼しない。
    @app.get('/remote')
    def remote_dashboard():return FileResponse(base/'static/remote.html')
    @app.get('/api/v1/remote/status')
    def remote_status():return remote.status()
    # 設定変更系RESTの共通ゲート。許可ネットワーク直接接続、または
    # admin ユーザセッションのみを受け付ける。プロキシ経由の
    # operator/chat・キーセッションは拒否する（_require_allowed_network）。
    # X-Forwarded-For は偽装可能なため信頼しない（詳細はremote_settings側）。
    def _require_local_settings(request):
        _require_allowed_network(request)
    def _apply_saved_config():
        # 先に入れてから余りを消す。空にしてから入れると、その間に来た
        # 要求が「拒否の設定なし」と判定してしまう。
        merged=remote_settings.load_merged_config()
        config.update(merged)
        for key in [k for k in config if k not in merged]:config.pop(key,None)
        return remote.reload(config)
    # 許可の設定画面（§79）。拒否の判定は通さず、必ず画面から戻せるようにする。
    install_capability_settings(app,db,config,remote_settings,remote._agents,_apply_saved_config,_audit_client,lambda:git_targets.repositories(git_for))
    @app.get('/api/v1/remote/settings')
    def remote_settings_get(request:Request):
        _require_local_settings(request)
        return {'remote':remote_settings.current_remote(config),
                'agents':remote.agent_list(),
                'editable_via':'allowed_network_or_admin_session_web_ui'}
    @app.put('/api/v1/remote/settings')
    # 設定保存は確認済み（confirm=true）の場合のみ。保存後は共有configを
    # その場で差し替えて再起動なしに反映し、監査ログへ要約だけを残す。
    # 許可ネットワーク設定自体は保存時に保持され、締め出しを防ぐ。
    def remote_settings_put(p:dict,request:Request):
        _require_local_settings(request)
        # 変更前確認: UIの確認ダイアログを経た場合だけ confirm=true が来る。
        if p.get('confirm') is not True:
            raise HTTPException(400,'設定変更には内容確認（confirm=true）が必要です')
        try:
            saved=remote_settings.save(p.get('remote'),preserve_allowed_networks=((config.get('development') or {}).get('remote') or {}).get('config_allowed_networks'))
        except SettingsError as e:raise HTTPException(400,str(e))
        # 保存後は再起動なしで反映する。config dictは他モジュールと共有
        # しているため、中身を差し替えて全体へ伝える。
        status=_apply_saved_config()
        remote_settings.audit('settings_saved',settings_summary(saved['remote']),client=_audit_client(request))
        return {'saved_to':saved['saved_to'],'backup':saved['backup'],
                'remote':saved['remote'],'status':status}
    @app.post('/api/v1/remote/isolated-exec/check')
    # 隔離の確認（AK）。使い捨ての見本だけで試し、対象ソースは使わない。
    # 有効にする前に成立を確かめられるよう、設定が無効でも実行できる。
    async def isolated_exec_check(request:Request):
        _require_local_settings(request)
        await LANES.run('work','isolated_exec_check',isolated.check,limit=EXTERNAL_SECONDS)
        return isolated.status()
    @app.post('/api/v1/remote/agents',status_code=201)
    # エージェント登録も確認必須。トークン平文はこの応答で一度だけ返し、
    # 監査ログにはIDと名前だけを残して秘密を記録しない。
    def remote_agent_register(p:dict,request:Request):
        _require_local_settings(request);_require_operation('service.agent_register')
        if p.get('confirm') is not True:
            raise HTTPException(400,'エージェント登録には内容確認（confirm=true）が必要です')
        # 配置バンドル指定時は登録と生成を一体で行い、トークンは
        # バンドル内設定にだけ入れて応答の他フィールドへ出さない。
        # ゲートは従来どおり許可ネットワーク直接 or admin セッション。
        bundle=p.get('bundle')
        try:
            if bundle is None:registered=remote.agent_register(p.get('name'))
            elif isinstance(bundle,dict):registered=remote.agent_register_bundle(p.get('name'),bundle.get('server_url'),bundle.get('workspaces'),bundle.get('test_profiles'),bundle.get('poll_interval_seconds'),bundle.get('heartbeat_interval_seconds'))
            else:raise ValueError('bundle must be an object')
        except Exception as e:raise refusal(e)
        # トークンは監査ログに残さない。平文はこの応答で一度だけ返す。
        remote_settings.audit('agent_registered',
            {'agent_id':registered['agent_id'],'name':registered['name'],'bundle':bundle is not None},client=_audit_client(request))
        return registered
    @app.post('/api/v1/remote/agents/{agent_id}/revoke')
    def remote_agent_revoke(agent_id:str,p:dict,request:Request):
        _require_local_settings(request);_require_operation('service.agent_revoke')
        if p.get('confirm') is not True:
            raise HTTPException(400,'エージェント失効には内容確認（confirm=true）が必要です')
        try:revoked=remote.agent_revoke(agent_id)
        except Exception as e:raise refusal(e)
        remote_settings.audit('agent_revoked',{'agent_id':agent_id},client=_audit_client(request))
        return revoked
    @app.post('/api/v1/remote/agents/{agent_id}/rename')
    def remote_agent_rename(agent_id:str,p:dict,request:Request):
        _require_local_settings(request);_require_operation('service.agent_register')
        if p.get('confirm') is not True:
            raise HTTPException(400,'エージェント名変更には内容確認（confirm=true）が必要です')
        try:renamed=remote.agent_rename(agent_id,p.get('name'))
        except Exception as e:raise refusal(e)
        remote_settings.audit('agent_renamed',{'agent_id':agent_id,'name':renamed['name']},client=_audit_client(request))
        return renamed
    @app.post('/api/v1/remote/ssh/plan')
    def remote_ssh_plan(p:dict):
        _require_capability('ssh_plan');_require_resource('ssh_plan',p)
        try:return remote.ssh_plan(p['target'],p['job_id'],p.get('files') or [],p.get('profile'),p.get('base_sha'))
        except Exception as e:raise refusal(e)
    @app.post('/api/v1/remote/ssh/operation')
    @_screen('ssh_operation',limit=EXTERNAL_SECONDS,catch=Exception)
    def remote_ssh_operation(p:dict,request:Request):
        _require_capability('ssh_operation');_require_resource('ssh_operation',p)
        return lambda:remote.ssh_operation(p['target'],p['operation'],p.get('params'),p.get('job_id'),p.get('base_sha'),p.get('files'))
    @app.get('/api/v1/remote/agent/jobs')
    def remote_agent_jobs(agent_id:str|None=None,status:str|None=None,limit:int=50):
        _require_capability('agent_list_jobs');_require_resource('agent_list_jobs',{'agent_id':agent_id})
        try:return {'jobs':remote.agent_jobs(agent_id,status,limit)}
        except Exception as e:raise refusal(e)
    @app.post('/api/v1/remote/agent/jobs')
    @_screen('agent_submit_operation',limit=EXTERNAL_SECONDS,catch=Exception)
    def remote_agent_submit(p:dict,request:Request):
        _require_capability('agent_submit_operation');_require_resource('agent_submit_operation',p)
        return lambda:remote.agent_submit(p['agent_id'],p['operation'],p.get('args'),p.get('operation_id'))
    @app.delete('/api/v1/remote/agent/jobs/{job_id}')
    @_screen('agent_cancel_job',limit=EXTERNAL_SECONDS,catch=Exception)
    def remote_agent_cancel(job_id:str,request:Request):
        _require_capability('agent_cancel_job');_require_resource('agent_cancel_job',{'job_id':job_id})
        return lambda:remote.agent_cancel(job_id)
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
    # エージェント側からの外向きpolling用。認証はMCP共通キーと分離し、Agent単位トークンで検証する。
    # エージェント用polling面はMCP共通キーと分離し、エージェント単位の
    # トークンで認証する。結果報告はリース所有者確認付きの厳しい側を使う。
    def _agent_auth(request,for_result=False):
        agent_id=request.headers.get('x-agent-id','')
        token=request.headers.get('authorization','')
        token=token[7:] if token.lower().startswith('bearer ') else ''
        try:(remote.agent_server().require_agent_for_result if for_result else remote.agent_server().require_agent)(agent_id,token)
        except Exception:raise HTTPException(403,'agent authentication failed')
        return agent_id
    @app.post('/api/v1/agent/poll')
    async def agent_poll(request:Request):
        agent_id=_agent_auth(request);p=await request.json()
        job=await asyncio.to_thread(remote.agent_server().next_job,agent_id,min(float(p.get('wait_seconds',0)),30),agent_version=p.get('agent_version'))
        return {'job':job}
    @app.post('/api/v1/agent/heartbeat')
    async def agent_heartbeat(request:Request):
        agent_id=_agent_auth(request);p=await request.json()
        return remote.agent_server().heartbeat(agent_id,p.get('job_id'),p.get('lease_id'),p.get('agent_version'))
    @app.post('/api/v1/agent/jobs/{job_id}/running')
    async def agent_running(job_id:str,request:Request):
        agent_id=_agent_auth(request);p=await request.json()
        return {'job':remote.agent_server().mark_running(agent_id,job_id,p.get('lease_id'))}
    @app.post('/api/v1/agent/jobs/{job_id}/result')
    async def agent_result(job_id:str,request:Request):
        agent_id=_agent_auth(request,for_result=True);p=await request.json()
        return {'job':remote.agent_server().report_result(agent_id,job_id,p.get('result'),p.get('lease_id'))}
    @app.get('/mcp')
    async def mcp_get():return Response(status_code=405)
    # MCPの対象確定と共通判定。承認後の実行でも同じ判定をやり直す（§72）。
    def _mcp_authorize(name,args,caller):
        known,known_error=remote.agent_resource_ids()
        args=_resolve_args(name,args)
        caller.check(name,args)
        resources=_agent_resources(name,args,known,known_error)
        if name in JOB_ID_ALIASES:
            resources+=_job_resource_ids(args.get('id'),args.get('overrides') if name=='retry_development_job' else None)
        aliases=[name]
        if name=='run_isolated_command' and args.get('candidate_id'):
            aliases.append('read_candidate_source');resources=list(dict.fromkeys(resources+_job_resource_ids(args['candidate_id'])))
        decision=authorize_both(config,aliases,resources,extra_known_resources=known,known_error=known_error)
        return args,resources,judge_git(decision,config,git_for,name,args.get('workspace'))
    # 承認では解除できない停止理由があるか。拒否・スイッチ無効・許可設定の
    # 無効は、確認付き許可と重なっていても承認要求にせず止める。
    def _hard_block(decision):
        return bool(decision['switch_blocked'] or decision['resource_blocked'] or decision['principal_blocked']
                    or (decision['gate_mode']=='all' and decision['blocked_gates']) or not decision['confirmation_required'])
    # 確認付き許可の操作をMCPから呼んだときは、実行せず承認要求を返す。
    # 決定は管理者のログインセッションだけが行える（approvals_api.py）。
    # 対象の状態を調べるのにgitを動かすため、実行枠で呼ぶ。
    def _mcp_approval(name,args,resources,decision,caller):
        # confirm は「うっかり実行」を防ぐ引数で、依頼側が付けても承認には
        # ならない。人が承認した後は満たされたものとして扱う。
        own_confirm=any(t['name']==name and 'confirm' in t['inputSchema'].get('properties',{}) for t in tools)
        args={k:v for k,v in args.items() if k!='confirm'}
        async def run(_state):
            again,_,latest=await LANES.run('work',name,_mcp_authorize,name,args,caller)
            if _hard_block(latest) and not latest['allowed']:raise ValueError('共通判定で停止: '+'; '.join(latest['reasons']))
            return await _mcp_call(name,{**again,'confirm':True} if own_confirm else again,caller)
        preview=target_state(name,args,jobs,git_for)[1]
        record=approvals.request(entry='mcp',scope=caller.scope,tool=name,args=args,
            summary={'tool':name,'args':{k:v for k,v in args.items() if isinstance(v,(str,int,float,bool))},'arg_keys':sorted(args)},
            run=run,operation_id=decision['operation_id'],resources=resources,
            state=lambda:target_state(name,args,jobs,git_for)[0],
            content=readable(args)+('\n\n'+preview if preview else ''),
            source=caller.source,target=lambda state:range_target(name,args,state,resources,None,jobs,git_for))
        if record['status']=='approved' and record['range_id']:return {'by_range':True,'approval_request_id':record['id']}
        return {'status':'confirmation_required' if record['status'] in ('pending','approved','running') else record['status'],
                'approval_request_id':record['id'],'approval_status':record['status'],'summary':record['summary'],
                'expires_in_seconds':record.get('expires_in_seconds'),
                'instruction':'Not executed. This operation needs approval by '+('the person who connected this app, signed in' if caller.owner_id else 'a signed-in administrator')+' in the Studio development page (/dev, section 承認待ち). '
                              'Once approved, the server runs exactly this call once; do not resend it. Poll get_approval_request with approval_request_id for the state and result. confirm=true does not approve it.'}
    # MCPツールの実処理（§73）。判定を済ませてから呼ぶこと。
    # 同期ツールは実行枠のスレッドで動かし、戻らなくても他の要求を止めない。
    def _mcp_sync(name,args,caller):
        if name=='list_delegation_sessions':result=list_delegation_sessions(args.get('limit',20),args.get('status'),hidden=_hidden())
        elif name=='get_delegation_session':result=get_delegation_session(args.get('session_id'))
        elif name=='list_work_sessions':result=list_work_sessions(args.get('limit',20),args.get('status'),hidden=_hidden())
        elif name=='get_work_session':result=get_work_session(args.get('work_session_id'))
        elif name=='reject_delegation_session':result=reject_delegation_session(args.get('session_id'),args.get('category'),args.get('text'))
        elif name=='record_delegation_outcome':result=record_delegation_outcome(args.get('session_id'),args.get('outcome'),args.get('reason'))
        elif name=='submit_development_job':result=_explained(lambda:jobs.submit(args,**caller.owner),caller)
        elif name=='submit_supervisor_patch':result=with_rules(_explained(lambda:jobs.submit({**args,'mode':'deterministic_patch'},**caller.owner),caller),jobs,args,bool(caller.owner))
        elif name=='get_development_job':result=jobs.describe(args['id'],MCP)
        elif name=='get_development_diff':result=jobs.diff(args['id'],args.get('offset',0),args.get('limit',12000))
        elif name=='list_workspace_files':result=jobs.workspace_files(args.get('workspace','self'),args.get('cursor'),args.get('limit',500))
        elif name=='search_workspace_text':result=jobs.search_workspace(args.get('workspace','self'),args.get('terms'),args.get('directory'),args.get('max_hits',50),args.get('cursor'))
        elif name=='run_isolated_command':
            wanted=(args.get('workspace','self'),args.get('command'),args.get('paths'),args.get('timeout_seconds'))
            result=runs.start(caller.scope,*wanted,candidate_id=args.get('candidate_id')) if wants_background(args) else with_hint(isolated.run(*wanted,candidate_id=args.get('candidate_id')))
        elif name=='get_isolated_command':result=runs.get(caller.scope,args.get('execution_id'),args.get('offset',0),args.get('stream','stdout'))
        elif name=='cancel_isolated_command':result=runs.cancel(caller.scope,args.get('execution_id'))
        elif name=='read_workspace_source':result=jobs.read_source(args.get('workspace','self'),args.get('file'),args.get('start',1),args.get('end',120))
        elif name=='cancel_development_job':result=jobs.cancel(args['id'])
        elif name=='list_development_jobs':result=jobs.list(args.get('limit',30),args.get('offset',0),args.get('status'),args.get('q'),owner_id=caller.only_owner,hidden=_hidden())
        elif name=='get_development_events':result=jobs.events(args['id'],args.get('after',0),args.get('limit',100))
        elif name=='read_candidate_source':result=jobs.candidate_source(args['id'],args['file'],args.get('start',1),args.get('end',120))
        elif name=='run_candidate_tests':result=jobs.chat_agent.start_from_mcp(args,caller.owner_id)
        elif name=='get_candidate_test_result':result=jobs.chat_agent.result_for_mcp(args)
        elif name=='retry_development_job':result=_explained(lambda:jobs.retry(args['id'],args.get('overrides')),caller)
        elif name=='get_development_health':result=health()
        elif name=='studio_status':result=control.status()
        elif name=='get_approval_request':result=approvals.get(args.get('approval_request_id'),caller.scope)
        elif name=='studio_restart':result=control.request_restart(args.get('force',False),args.get('reason'),args.get('scope','app'))
        elif name=='git_status':result=git_for(args.get('workspace')).status()
        elif name=='git_log':result=git_for(args.get('workspace')).log(args.get('limit',20),args.get('path'))
        elif name=='git_diff':result=git_for(args.get('workspace')).diff(args.get('paths'),bool(args.get('staged',False)),args.get('commit'),args.get('offset',0),args.get('limit',12000))
        elif name=='git_commit':result=git_for(args.get('workspace')).commit(args.get('paths'),args.get('message'))
        elif name=='git_fetch':result=git_for(args.get('workspace')).fetch()
        elif name=='git_pull':result=git_for(args.get('workspace')).pull()
        elif name=='git_push':result=git_for(args.get('workspace')).push(args.get('confirm',False),args.get('expected_head'))
        elif name=='submit_development_workflow':result=workflows.submit(args,caller.owner_id)
        elif name=='list_development_workflows':result=workflows.list(args.get('limit',30),args.get('offset',0),hidden=_hidden())
        elif name=='get_development_workflow':result=workflows.get(args['id'])
        elif name=='resume_development_workflow':result=workflows.resume(args['id'])
        elif name=='cancel_development_workflow':result=workflows.cancel(args['id'])
        elif name=='get_ide_diagnostics':result=ide_diagnostics()
        elif name=='get_vram_history':result=vram_history()
        elif name=='remote_status':result=remote.status()
        elif name=='ssh_operation':result=remote.ssh_operation(args['target'],args['operation'],args.get('params'),args.get('job_id'),args.get('base_sha'),args.get('files'))
        elif name=='ssh_plan':result=remote.ssh_plan(args['target'],args['job_id'],args.get('files') or [],args.get('profile'),args.get('base_sha'))
        elif name=='agent_submit_operation':result=remote.agent_submit(args['agent_id'],args['operation'],args.get('args'),args.get('operation_id'))
        elif name=='agent_list_jobs':result=remote.agent_jobs(args.get('agent_id'),args.get('status'),args.get('limit',50))
        elif name=='agent_cancel_job':result=remote.agent_cancel(args['job_id'])
        elif name=='github_verify_sha':result=remote.github_verify(args['source'],args['sha'],args['job_id'],args.get('profile','default'))
        elif name=='github_exit_status':result=remote.github_exit_status(args['source'],args.get('job_id'),args.get('profile','default'))
        elif name=='github_create_work_branch':result=remote.github_create_branch(args['source'],args['base_sha'],args['job_id'],args.get('confirm',False),args.get('dry_run',False))
        elif name=='github_create_pull_request':result=remote.github_create_pr(args['source'],args['sha'],args['job_id'],args['title'],args.get('body',''),args.get('profile','default'),args.get('confirm',False),args.get('dry_run',False))
        elif name=='github_merge_pull_request':result=remote.github_merge_pr(args['source'],args['pr_number'],args['sha'],args['job_id'],args.get('profile','default'),args.get('method','merge'),args.get('confirm',False),args.get('dry_run',False))
        elif name=='github_delete_work_branch':result=remote.github_delete_branch(args['source'],args.get('sha'),args.get('job_id'),args.get('confirm',False),args.get('dry_run',False))
        else:raise ValueError('Unknown tool')
        return result
    # 生成・外部取得を待つツールだけをループ上で動かす。
    async def _mcp_call(name,args,caller):
        if name.startswith('delegate_'):result=await specialist(name[9:],args.get('prompt'),workspace=args.get('workspace'),files=args.get('files'),model=args.get('model'),thinking=args.get('thinking'),budget_class=args.get('budget_class'),budget_seconds=args.get('budget_seconds'),purpose=args.get('purpose'),acceptance=args.get('acceptance'),output_format=args.get('output_format','prose'),session_id=args.get('session_id'),async_mode=args.get('async_mode',False),may_run=not caller.member)
        elif name=='continue_work_session':result=await continue_work_session(args.get('work_session_id'),args.get('prompt'),role=args.get('role'),workspace=args.get('workspace'),files=args.get('files'),model=args.get('model'),thinking=args.get('thinking'),budget_class=args.get('budget_class'),budget_seconds=args.get('budget_seconds'),output_format=args.get('output_format','prose'),previous_outcome=args.get('previous_outcome'),previous_outcome_reason=args.get('previous_outcome_reason'),may_run=not caller.member)
        elif name=='cancel_delegation_session':result=await cancel_delegation_session(args.get('session_id'))
        elif name=='get_vram_status':result=await gpu()
        elif name=='verify_code':result=await verify(args)
        elif name=='read_web_page':result=await web_page(args,False)
        elif name=='summarize_web_page':result=await web_page(args,True)
        elif name=='fetch_url_raw':result=await web_raw(args)
        elif name=='get_vram_policy':result=await refresh_policy()
        elif name=='benchmark_vram':result=await benchmark(args)
        else:result=await LANES.run(mcp_lane(name),name,_mcp_sync,name,args,caller,limit=mcp_limit(name))
        return result
    @app.post('/mcp')
    # MCP入口。認証は既存のBearerミドルウェアが担い、ここではOrigin確認、
    # 本体サイズ上限、JSON-RPC形式の検証を行う。通知（id無し）は202で受ける。
    # 未知ツール・未知メソッドはエラーとして返し、黙って無視しない。
    async def mcp(request:Request):
        # Existing bearer middleware applies; no public unauthenticated access.
        if request.headers.get('origin') and request.headers['origin'] not in config.get('mcp_allowed_origins',[]):return Response(status_code=403)
        try:
            raw=await request.body()
            if len(raw)>2_000_000:return Response(status_code=413)
            p=json.loads(raw)
        except ValueError:return JSONResponse({'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Parse error'}},status_code=400)
        if not isinstance(p,dict) or p.get('jsonrpc')!='2.0':return JSONResponse({'jsonrpc':'2.0','id':None,'error':{'code':-32600,'message':'Invalid request'}},status_code=400)
        method=p.get('method');id=p.get('id');params=p.get('params') or {}
        if not isinstance(params,dict):return {'jsonrpc':'2.0','id':id,'error':{'code':-32602,'message':'Invalid params'}}
        if 'id' not in p:return Response(status_code=202)
        def reply(result):return {'jsonrpc':'2.0','id':id,'result':result}
        if method=='initialize':
            version=params.get('protocolVersion');version=version if version in ('2025-03-26','2025-06-18','2025-11-25') else '2025-06-18'
            return reply({'protocolVersion':version,'capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'Local AI Studio','version':APP_VERSION}})
        if method=='ping':return reply({})
        caller=McpCaller(getattr(request.state,'principal',None),jobs,grants)
        if method=='tools/list':return reply({'tools':caller.tools(tools)})
        if method=='tools/call':
            name=params.get('name');args=params.get('arguments') or {};error=False
            # 実行中ツールを停止監視へ登録する。ループが止まったとき、どの
            # ツールの最中だったかを記録に残すため（引数は記録しない）。
            _watch=LOOP_WATCHDOG.begin('mcp',name if isinstance(name,str) else '?')
            try:
                if not isinstance(args,dict):raise ValueError('Invalid arguments')
                # 実行可能ツールは定義済み一覧に限定する。名前の前方一致などで
                # 想定外の処理へ到達する経路を作らないためのホワイトリスト。
                if name not in {t['name'] for t in tools}:raise ValueError('Unknown tool')
                # §56共通判定: 無条件に必要なゲート（gate_mode=all）が
                # 実効無効ならhandler到達前に理由付きで止める。handler内
                # 既存ゲートの必要条件のANDで、実効は変えない。
                # conditional（mode依存）とゲートなしは従来経路のまま。
                # §57機能/操作スイッチの明示無効はgate_modeによらず
                # ここで止まる（未設定は有効、状態読取は対象外）。
                # §61資源×操作の明示拒否も同じ共通判定で止める。
                # 資源は引数から導出し、導出できない入口は従来判定。
                # §63: ジョブID入口はジョブ記録から資源を解決する。
                # 未知・壊れた記録では導出せず従来エラー経路のまま。
                # 判定もDBと登録情報を読むため、ツールと同じ枠で動かす（§73）。
                args,_resources,_decision=await LANES.run(mcp_lane(name),name,_mcp_authorize,name,args,caller)
                if _decision['enforcement']=='common' and not _decision['allowed'] and _hard_block(_decision):raise ValueError('共通判定で停止: '+'; '.join(_decision['reasons']))
                if _decision['confirmation_required'] and not _hard_block(_decision):
                    result=await LANES.run('work',name,_mcp_approval,name,args,_resources,_decision,caller,limit=EXTERNAL_SECONDS)
                    # 本人が「まとめて」を選んだ間の操作は、ここで実行まで進む（§93）。
                    if result.get('by_range'):
                        result=range_outcome(await approvals.settle(result['approval_request_id'],caller.scope,EXTERNAL_SECONDS));error=bool(result.get('error'))
                else:result=await _mcp_call(name,args,caller)
            # 例外は秘匿処理（clean）を通してから返す。エラーメッセージ経由で
            # 鍵や本文が外部へ漏れる経路を塞ぎ、長さにも上限を置く。
            except DelegateFailure as e:result=_delegate_failure_result(e);error=True
            except JobInProgress as e:result=e.reply();error=True
            except Exception as e:result={'error':jobs.events_store.clean(str(e))[:2000]};error=True
            except BaseException:
                # 取消等で抜けるときも実行中扱いを残さない
                LOOP_WATCHDOG.end(_watch,'cancelled');raise
            LOOP_WATCHDOG.end(_watch,'error' if error else 'ok')
            return reply({'content':[{'type':'text','text':json.dumps(result,ensure_ascii=False)}],'isError':error})
        return {'jsonrpc':'2.0','id':id,'error':{'code':-32601,'message':'Method not found'}}
    # チャットエージェント段階1〜3の実行器。engine が S.dev_jobs 経由で使う。
    # 実処理は既存 jobs / git / grants / remote / promotion への委譲のみ。
    # 正式反映は既存 promote_candidate（diff_hash一致・release_guard）を
    # そのまま通し、イベント記録も開発画面の承認と同じ形で残す。
    # admin 判定・確認提示・ユーザーの明示承認は chat_agent 側のゲート。
    def chat_promote(id,diff_hash):
        jobs.require_possible(id,'release.apply',('ALREADY_APPLIED',));result=promote_candidate(base,id,diff_hash)
        jobs.events_store.add(id,'promoted',changed=result.get('changed',[]),already_promoted=result.get('already_promoted',False),via='chat_agent')
        return result
    # 段階3の監査は SSH executor と同じ監査ログへ残す（検索APIでも引ける）。
    from .audit_api import audit_log_path
    from .remote_ops import AuditLog
    from .retention import DEFAULT_AUDIT_RETENTION_DAYS
    _remote_cfg=((config.get('development') or {}).get('remote') or {})
    chat_audit=AuditLog(audit_log_path(base),retention_days=_remote_cfg.get('audit_retention_days',DEFAULT_AUDIT_RETENTION_DAYS))
    isolated.audit=chat_audit
    # 承認窓口（§72）。チャットとMCPが同じ保管庫を使い、決定は1か所で行う。
    approvals=ApprovalService(db,config,clean=jobs.events_store.clean,audit=chat_audit,grants=grants.list_for,retention_days=configured_retention(base),roles=lambda user_id:active_role(db,user_id))
    jobs.approvals=approvals
    install_approvals(app,approvals)
    jobs.chat_agent=ChatAgentTools(jobs,git_for,grants,remote,config,health=health,promote=chat_promote,audit=chat_audit,approvals=approvals)
    # ジョブ完了のチャット内通知用ポーリング。画面を開いている間だけ
    # チャットUIが叩く読み取り専用で、権限判定は chat_agent と同じ
    # （admin 全件、operator 本人のみ、chat ロールは空）。
    @app.get('/api/v1/dev/chat-agent/jobs')
    def chat_agent_jobs(request:Request,ids:str='',test_ids:str='',exec_ids:str=''):
        job_ids=[x for x in ids.split(',') if x][:10]
        test_run_ids=[x for x in test_ids.split(',') if x][:10]
        execution_ids=[x for x in exec_ids.split(',') if x][:10]
        return jobs.chat_agent.job_statuses(request_scope(request),job_ids,test_run_ids,execution_ids)
    return jobs
