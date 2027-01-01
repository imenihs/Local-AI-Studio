# -*- coding: utf-8 -*-
"""ジョブ受付と再試行（Jobs の mixin）。

受付時の検証（権限ゲート・未知フィールド拒否・冪等キー・パッチ事前検証・
親候補の基準確認）をここに集約し、前提不足のジョブは投入時点で弾く。
実行そのものは runner.py が担い、ここは検証とキュー投入まで。
"""
import json, re, sqlite3, time, uuid
from contextlib import closing
from ..delegation import apply_edits
from ..edit_mismatch import EditMismatch
from ..full_regression import is_docs_only
from ..permission_status import effective_permission
from .. import request_trace, work_link
from ..project_instructions import check_decisions
from ..test_runner import resolve_test_profile
from ..tool_lanes import admission, can_spawn, spawn
from ..remote_ops.protocol import MAX_FILES_PER_OP
from .paths import (DETERMINISTIC_MODE, MAX_FILE, PATCH_MODES, digest,
                    is_regression_test, require_editable_file, require_no_inline_secret,
                    safe_name, source_path)
from .remote_verify import normalize_remote_spec


class JobSubmitMixin:
    # 再試行は失敗・キャンセル・中断の終端ジョブだけに限定する。
    # 新規ファイル指定と基準ハッシュは引き継がず、現在の実ソースを
    # 新しい基準として取り直す（古い基準への上書き事故を防ぐ）。
    # 旧 client_request_id は外し、旧ジョブへ吸着しないようにする。
    # 再試行自体の二重送信を防ぎたい場合は overrides に新しい
    # client_request_id を渡す。同一キー・同一内容の再送は、競合
    # した場合も含め既存の再試行ジョブを duplicate として返す。
    def retry(self,id,overrides=None):
        row=self.get(id)
        if row['status'] not in ('failed','cancelled','interrupted'):raise ValueError('Only terminal unsuccessful jobs may be retried')
        req=self.raw_request(id);req['files']=[n for n in req['files'] if n not in req.get('new_files',[])];req.pop('base_hashes',None);req.pop('client_request_id',None);req.pop(request_trace.FIELD,None);req.pop('time_limit_seconds',None)
        # 持ち主は元の記録から取り、上書きを混ぜる前に外す。上書きに書いてあれば、
        # 知らない項目として submit が断る。
        owner_id=req.pop('owner_id',None);reserve=not req.pop('owner_unreserved',False);rules_for=req.pop('local_rules_for',None)
        if overrides is not None:
            if not isinstance(overrides,dict):raise ValueError('Expected override object')
            req.update(overrides)
            if req.get('mode') not in PATCH_MODES:req.pop('patches',None);req.pop('deleted_files',None)
        req['retry_of']=id
        return self.submit(req,owner_id=owner_id,reserve=reserve,rules_for=rules_for)
    # 実行タスクを作り、同時に実行中一覧へ載せる。受付は実行枠の
    # スレッドで動くため、タスク生成だけを元のループへ頼む（§73）。
    def _start(self,id,root,request):
        def register(task):
            self.active[id]=task;task.add_done_callback(lambda _:self.active.pop(id,None))
        spawn(lambda:self.run_timed(id,root,request),register)
    # 冪等キーの既存ジョブを返す共通口。queued のまま実行タスクが
    # このプロセスに無い場合（投入直後の異常終了・別プロセス投入）
    # は、保存済み要求で実行を再開する。実行開始claim（queued→
    # running の原子遷移）があるため、再開が二重実行になることは
    # ない。interrupted 等の終端は勝手に再開せず状態だけを返す。
    def _duplicate_result(self,key,fingerprint):
        with closing(self.db()) as c:old=c.execute('SELECT fingerprint,job_id FROM dev_request_ids WHERE key=?',(key,)).fetchone()
        if not old:return None
        if old[0]!=fingerprint:raise ValueError('client_request_id reused with different request')
        row=self.get(old[1])
        # 実行ループ外からの照会では再開せず、次回の再送に委ねる。
        if row['status']=='queued' and row['id'] not in self.active and can_spawn():
            try:
                req=self.raw_request(row['id']);root=self.workspace_root(req.get('workspace','self'))
                self._start(row['id'],root,req)
                self.events_store.add(row['id'],'resumed_queued')
            except Exception as e:
                try:self.events_store.add(row['id'],'resume_failed',error=self.events_store.clean(str(e))[:1000])
                except Exception:pass
            row=self.get(old[1])
        return {'id':row['id'],'status':row['status'],'duplicate':True}
    # 候補でファイルを消すジョブの受付条件（A-02）。モデルに消すものを選ばせず、
    # 名指しされたものだけを消す。入口が増えても抜けないよう、判定はここで行う。
    def _check_deletion(self,mode,workspace):
        from ..capability_registry import authorize_operation
        if mode not in PATCH_MODES:raise ValueError('deleted_files は patch / deterministic_patch だけで使えます')
        decision=authorize_operation(self.config,'candidate.delete_path',['workspace:'+workspace])
        if not decision['allowed']:raise ValueError('共通判定で停止: '+'; '.join(decision['reasons']))
    # 改名は「古い名前を消し、その中身に編集を当てて新しい名前で作る」と表す。
    @staticmethod
    def _check_rename(name,item,deleted,base_path,deterministic):
        if set(item)!={'from','edits'} or not isinstance(item['edits'],list) or item['from'] not in deleted:
            raise ValueError('改名は {"from": 消す側の名前, "edits": [...]} で、from を deleted_files に入れてください: '+name)
        if item['edits']:
            text=apply_edits(base_path(item['from']).read_text(encoding='utf-8'),item['edits'],max_edits=64 if deterministic else 12,max_new=MAX_FILE if deterministic else 24000,name=item['from'])
            if len(text.encode('utf-8'))>MAX_FILE:raise ValueError('Patched file too large')
    # 受付時の検証をここに集約する。実行開始後に前提不足で落ちるより、
    # 投入時点で弾く方が安全で、キューや候補も汚れない。
    # 未知フィールドの拒否は、権限や対象範囲を広げる項目の混入を防ぐため。
    # rules_for は、だれのローカルルールを使うか（§92）。画面のログインから渡し、
    # 本文からは受け取らない。中身は記録せず、実行するときに読む。
    def submit(self,request,owner_id=None,reserve=True,rules_for=None):
        # owner_idは認証済み主体から渡す内部引数であり、リクエスト本文の
        # owner_idは未知フィールドとして拒否する（偽装防止）。指定時は
        # 対象workspaceの割当予約・ジョブ行・冪等キー・束縛を同一txで
        # 確定し、予約なしにキューへ登録しない。実行入口の解禁ではない。
        # reserve=False は管理者がつないだ外のAI用（§91）。管理者は割当に
        # 縛られないため、だれの作業かだけを残す。
        cfg=self.config.get('development',{})
        if not cfg.get('enabled',False):raise ValueError('Development disabled; enable locally in config.json')
        if not isinstance(request,dict):raise ValueError('Expected object')
        if set(request)-{'goal','files','new_files','deleted_files','instruction_decisions','workspace','mode','plan','acceptance','ranges','patches','local_review','parent_job_id','client_request_id','retry_of','test_profile','full_regression','verification_level','auto_promote','remote','model','thinking'}:raise ValueError('Unknown development request field')
        if len(json.dumps(request,ensure_ascii=False).encode('utf-8'))>1_500_000:raise ValueError('Development request too large')
        # 冪等キー: 同一キー・同一内容の再送は既存ジョブを返し、二重実行を防ぐ。
        # 同一キーで内容が違う場合は、取り違えとして明示的に拒否する。
        key=request.get('client_request_id');fingerprint=digest(json.dumps(request,sort_keys=True,ensure_ascii=False).encode())
        if key is not None:
            if not isinstance(key,str) or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,100}',key):raise ValueError('Invalid client_request_id')
            duplicate=self._duplicate_result(key,fingerprint)
            if duplicate:return duplicate
        if len(self.active)>=max(1,min(16,int(cfg.get('max_queued_jobs',4)))):raise ValueError('Development queue full')
        # model/thinking上書きは投入時点で検証し、未知モデルを後段で代替しない。
        from ..delegation import validate_override
        validate_override(self.config,request.get('model'),request.get('thinking'))
        goal=request.get('goal');files=request.get('files');workspace=request.get('workspace','self');new_files=request.get('new_files',[]);deleted=request.get('deleted_files',[])
        mode=request.get('mode','auto');deterministic=mode==DETERMINISTIC_MODE
        max_files=self.supervisor_patch_max_files() if deterministic else 8
        if not isinstance(goal,str) or not 1<=len(goal)<=8000 or not isinstance(files,list) or not isinstance(new_files,list) or not isinstance(deleted,list) or not 1<=len(files)+len(new_files)+len(deleted)<=max_files:raise ValueError(f'goal and 1–{max_files} explicit files required')
        root=self.workspace_root(workspace)
        test_profile=request.get('test_profile')
        if test_profile is not None and (not isinstance(test_profile,str) or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,64}',test_profile)):raise ValueError('Invalid test_profile name')
        # Resolve now so an unknown profile fails at submission, not after editing.
        # テストプロファイルは投入時点で解決する。未登録名を編集後に知るのでは
        # 遅く、「テスト未実行のまま成功扱い」になる経路も作らない。
        resolved_profile=resolve_test_profile(self.config,workspace,test_profile)
        if mode not in ('auto','direct','patch',DETERMINISTIC_MODE):raise ValueError('Unknown development mode')
        # パッチ系モードは通常の開発許可とは別のローカル許可を要求する。
        # 外部から任意の置換を流し込める経路なので、既定では閉じておく。
        if mode=='patch' and not effective_permission(cfg,'allow_supervisor_patch'):raise ValueError('Supervisor patch mode disabled locally')
        if deterministic and not self.deterministic_patch_enabled():raise ValueError('Deterministic supervisor patch disabled locally; enable development.allow_deterministic_patch in local config')
        files=[safe_name(x) for x in files];new_files=[safe_name(x) for x in new_files];deleted=[safe_name(x) for x in deleted]
        if deleted:self._check_deletion(mode,workspace)
        decisions=check_decisions(request.get('instruction_decisions',[]))
        # project ワークスペース (プロジェクトルート) は start.bat / CLAUDE.md /
        # docs 等のルート側ファイル用。本体配下は self 経由に限定し、回帰保護と
        # スナップショット検証を迂回する経路を作らない。
        if root==self.base.resolve().parent and any(n==self.base.name or n.startswith(self.base.name+'/') for n in files+new_files+deleted):
            raise ValueError('App files must use the self workspace, not project: '+self.base.name+'/')
        if len({n.casefold() for n in files+new_files+deleted})!=len(files)+len(new_files)+len(deleted):raise ValueError('Duplicate paths')
        parent_id=request.get('parent_job_id');parent_root=root;inherited={};plan_parent=None
        if parent_id is not None:
            # 割り当てで動く人は、他人の候補を引き継げない。無い番号と同じに扱う。
            if owner_id is not None and reserve and self.raw_request(parent_id).get('owner_id')!=owner_id:raise KeyError('Unknown job')
            plan_parent=self.parent_plan(parent_id,root,deterministic=deterministic,edit_files=files+deleted)
            parent_root=plan_parent['candidate'];inherited=plan_parent['files']
        inherit_set=set(plan_parent['inherit']) if plan_parent else set(inherited)
        gone={n for n in inherit_set if plan_parent['hashes'][n] is None} if plan_parent else set()
        again=gone&set(files+new_files+deleted)
        if again:raise ValueError('親候補で消したファイルです。扱いを変えるときは、消す前の候補を継承してください: '+', '.join(sorted(again)))
        if len((inherit_set|set(files)|set(new_files)|set(deleted)))>64:raise ValueError('Candidate chain exceeds 64 files; review and promote a checkpoint')
        def base_path(name):
            # Reconciled edit base: inherited candidate content only when the
            # live source has not drifted; otherwise the current live content.
            return source_path(parent_root,name) if name in inherit_set else source_path(root,name)
        base_hashes={}
        for name in new_files:
            if name in inherited or source_path(root,name).exists():raise ValueError('New file already exists: '+name)
            base_hashes[name]=None
        for name in files+deleted:
            p=base_path(name)
            # 決定的パッチで上限以下へ縮小する編集（アーカイブ移動等）は
            # 現行サイズが上限超過でも受け付ける。縮小後のサイズが
            # 上限以下であることは下のパッチ事前検証で確認する。
            require_editable_file(
                p,name,
                allow_oversized=deterministic
                and name in request.get('patches',{}))
            if name not in inherit_set:require_no_inline_secret(p,name)
            # 自プロジェクトの既存回帰テスト編集は、明示許可が無い限り拒否する。
            # 親候補で新規作成されたテストだけは引き継ぎ編集を許す例外扱い。
            if root==self.base.resolve() and is_regression_test(name) and (name not in inherited or inherited[name] is not None) and not effective_permission(cfg,'allow_existing_test_edits'):raise ValueError('Existing regression tests protected: '+name)
            base_hashes[name]=digest(p.read_bytes())
            # 差分に全文を出せないファイルは、消した内容を確認できないので断る。
            if name in deleted:p.read_text(encoding='utf-8')
        plan=request.get('plan');acceptance=request.get('acceptance');ranges=request.get('ranges',{});patches=request.get('patches',{})
        if deterministic:
            # Exact edits are the plan; no local model is consulted.
            if plan is None:plan=goal
            if acceptance is None:acceptance='Deterministic supervisor patch applied exactly as specified; syntax checks and regression tests at the requested verification_level (none=syntax only, related=related tests, full=full suite) must pass. Unrun regressions are not a pass.'
        if mode!='auto' and (not isinstance(plan,str) or not 1<=len(plan)<=8000 or not isinstance(acceptance,str) or not 1<=len(acceptance)<=8000):raise ValueError('Direct/patch mode requires explicit plan and acceptance')
        if not isinstance(ranges,dict) or any(n not in files or not isinstance(r,dict) or set(r)!={'start','end'} or type(r['start'])!=int or type(r['end'])!=int or not 1<=r['start']<=r['end'] for n,r in ranges.items()):raise ValueError('Invalid ranges')
        if mode=='direct':
            for name in files:
                p=base_path(name)
                if len(p.read_text(encoding='utf-8'))>18000 and name not in ranges:raise ValueError('Direct mode requires an exact range for large file: '+name)
        # パッチは宣言ファイルと完全一致する場合のみ受理し、投入時点で
        # アンカーが一意に当たることまで検証する。実行時に初めて失敗して
        # 中途半端な候補が残る事態を避けるための事前検証。
        if mode in PATCH_MODES:
            if not isinstance(patches,dict) or set(patches)!=set(files+new_files):raise ValueError('Patch entries must exactly match declared files')
            def located(call):
                # 比べた中身の出どころを残す。読んでよい相手にだけ、入口が中身を見せる（§97）。
                try:return call()
                except EditMismatch as e:
                    e.workspace,e.candidate=workspace,parent_id if e.file in inherit_set else None
                    if deterministic and plan_parent and e.file in plan_parent['superseded']:e.lead='Baseline drifted and edit anchor does not match current live source exactly once'
                    raise
            for n,item in patches.items():
                if not isinstance(item,dict):raise ValueError('Invalid patch entry')
                if n in new_files and 'from' in item:located(lambda:self._check_rename(n,item,deleted,base_path,deterministic))
                elif n in new_files:
                    if set(item)!={'content'} or not isinstance(item['content'],str) or not item['content'].strip() or len(item['content'].encode('utf-8'))>MAX_FILE:raise ValueError('Invalid new file content')
                else:
                    if set(item)!={'edits'}:raise ValueError('Expected exact edits')
                    original=base_path(n).read_text(encoding='utf-8')
                    updated=located(lambda:apply_edits(original,item['edits'],max_edits=64 if deterministic else 12,max_new=MAX_FILE if deterministic else 24000,name=n))
                    if len(updated.encode('utf-8'))>MAX_FILE:raise ValueError('Patched file too large')
        elif patches:raise ValueError('Patches require patch mode')
        full_regression=request.get('full_regression',False)
        if type(full_regression)!=bool:raise ValueError('full_regression must be boolean')
        # 検証範囲は呼び出し側が指定する。未指定は決定的パッチ=related、
        # それ以外=従来どおり full。full_regression=true は互換のため full。
        verification_level=request.get('verification_level')
        if verification_level is not None and verification_level not in ('none','related','full'):raise ValueError('verification_level must be one of: none, related, full')
        if full_regression:verification_level='full'
        elif verification_level is None:verification_level='related' if deterministic else 'full'
        # 自動適用 (承認なし反映+gitコミット) は決定的パッチで
        # verification_level=none/related の場合だけ。full は従来通り承認待ち。
        # ローカル設定 allow_auto_promote が無効なら投入時点で拒否する。
        auto_promote=request.get('auto_promote',False)
        if type(auto_promote)!=bool:raise ValueError('auto_promote must be boolean')
        if auto_promote:
            if not deterministic:raise ValueError('auto_promote requires deterministic_patch mode')
            if verification_level not in ('none','related'):raise ValueError('auto_promote requires verification_level none or related; full stays approval-waiting')
            if not effective_permission(cfg,'allow_auto_promote'):raise ValueError('Auto promote disabled locally; enable development.allow_auto_promote in local config')
            # §53: 試験なし none の自動適用は docs 配下の .md だけ。
            if verification_level=='none' and not is_docs_only(files+new_files):raise ValueError('verification_level=none auto_promote is limited to docs/**/*.md; use related or full for code, CHANGELOG, or instruction files')
        review=request.get('local_review',mode=='auto')
        if type(review)!=bool:raise ValueError('local_review must be boolean')
        # 決定論パッチはモデルを使わないことが前提のため、レビュー有効化は
        # 矛盾として拒否する。黙って無視すると実行内容の誤解につながる。
        if deterministic and review:raise ValueError('Deterministic supervisor patch never uses the local model; local_review must be false')
        # リモート固定操作列（任意指定）。指定が無い既存ジョブは完全互換。
        # 任意コマンド・任意操作列は受け付けず、対象・固定プロファイル・
        # 基準SHAだけを指定できる。無効・未登録・プロファイル未登録は
        # 投入時点で明示エラーにし、編集後に知る形にしない。
        remote_spec=normalize_remote_spec(request.get('remote'))
        if remote_spec is not None:
            # リモート検証つき候補を黙って正式反映しない。検証結果を
            # 見たローカル承認で反映する運用に固定する。
            if auto_promote:raise ValueError('remote verification cannot be combined with auto_promote; the candidate stops at needs_review for local approval')
            if len(inherit_set|set(files)|set(new_files))>MAX_FILES_PER_OP:raise ValueError(f'remote verification supports at most {MAX_FILES_PER_OP} files including inherited candidate files')
            self.remote_service.validate_remote_job(remote_spec)
        retry_of=request.get('retry_of')
        if deleted or gone:
            # 消す変更は、必ず人が差分を見てから反映する。対象PCへ送る手順は
            # 削除を表せないので、消さないまま「検証済み」にしない。
            if auto_promote:raise ValueError('ファイルを消す候補は auto_promote にできません。差分を見て承認してください')
            if remote_spec is not None:raise ValueError('ファイルを消す候補は、対象PCでの検証（remote）と組み合わせられません')
        request={'goal':goal,'files':files+new_files,'new_files':new_files,'workspace':workspace,'mode':mode,'plan':plan,'acceptance':acceptance,'ranges':ranges,'local_review':review,'base_hashes':base_hashes,'parent_job_id':parent_id,'test_profile':resolved_profile['name'] if resolved_profile else None,'full_regression':full_regression,'verification_level':verification_level,'auto_promote':auto_promote,'model':request.get('model'),'thinking':request.get('thinking')}
        if mode in PATCH_MODES:request['patches']=patches
        if deleted:request['deleted_files']=deleted
        if decisions:
            # 指示書の矛盾をAIが判断した候補は、人がその判断も見てから反映する（§84）。
            if auto_promote:raise ValueError('instruction_decisions を付けた候補は auto_promote にできません。判断と差分を見て承認してください')
            request['instruction_decisions']=decisions
        if remote_spec is not None:request['remote']=remote_spec
        if retry_of:request['retry_of']=retry_of
        if owner_id is not None:
            if not isinstance(owner_id,str) or not owner_id:raise ValueError('Invalid owner_id')
            request['owner_id']=owner_id
            if not reserve:request['owner_unreserved']=True
        if rules_for:request['local_rules_for']=rules_for
        reserve=reserve and owner_id is not None
        if key:request['client_request_id']=key
        request_trace.stamp(request)
        # 作業の残り時間で短くした上限（§114）。本文からは受け取らない。
        limit=work_link.time_limit('job')
        if limit:request['time_limit_seconds']=limit
        id=uuid.uuid4().hex
        with admission(self.admission,'ジョブ'):
            # 待つ間に同じキーの投入が確定していれば、満杯より先に既存を返す。
            if key:
                duplicate=self._duplicate_result(key,fingerprint)
                if duplicate:return duplicate
            if len(self.active)>=max(1,min(16,int(cfg.get('max_queued_jobs',4)))):raise ValueError('Development queue full')
            try:
                with closing(self.db()) as c:
                    # 予約・ジョブ行・束縛・冪等キーは同一トランザクションで
                    # 確定させる。どれか失敗すれば全体rollbackし、予約だけ・
                    # ジョブだけが残る状態を作らない。同時投入の競合では
                    # 主キー制約が最後の防壁になる。
                    c.execute('BEGIN IMMEDIATE')
                    if reserve:
                        # grants実体はJobs初期化時に構築済み。tx内で新規構築すると
                        # 別接続のBEGIN IMMEDIATEが自txと競合しdatabase is lockedになる。
                        reservations=self.grants._reserve_in_tx(c,owner_id,[workspace],f'job:{id}')
                    c.execute('INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,?,?)',(id,'queued','queued',json.dumps(request,ensure_ascii=False),None,None,time.time(),time.time()))
                    if reserve:self.grants.bind_job_in_tx(c,owner_id,reservations,id)
                    if key:c.execute('INSERT INTO dev_request_ids VALUES (?,?,?)',(key,fingerprint,id))
                    c.commit()
            except sqlite3.IntegrityError:
                # 受付検証の間に同一キーの投入が先に確定した。自分の
                # ジョブ行はロールバック済みなので、既存ジョブを
                # duplicate として返す（内容違いは明示拒否）。
                if key:
                    duplicate=self._duplicate_result(key,fingerprint)
                    if duplicate:return duplicate
                raise
            work_link.created('job',id)
            self.events_store.add(id,'queued',mode=mode,files=files+new_files,deleted_files=deleted,parent_job_id=parent_id,retry_of=request.get('retry_of'),remote=({k:remote_spec[k] for k in ('method','target','profile','base_sha')} if remote_spec else None))
            self._start(id,root,request);return {'id':id,'status':'queued'}
