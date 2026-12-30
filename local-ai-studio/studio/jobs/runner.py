# -*- coding: utf-8 -*-
"""ジョブ実行本体（Jobs の mixin）。

候補スナップショット作成→編集→検証→レビューの順に進め、どの段階で
失敗しても実ソースには触れず候補と差分だけを残す。モデル呼び出しの
予算・期限管理（call）と全体の時間上限・直列実行ゲート（run_timed）も
ここに置き、呼び出し側が個別に上限を破れないようにする。
"""
import asyncio, difflib, json, re, subprocess, time
from contextlib import closing
from ..delegation import apply_edits, edit_prompt, parse_object
from ..edit_mismatch import EditMismatch
from ..history import History
from ..job_work import current_work, in_thread, job_work
from ..project_instructions import collect_instructions, instruction_scope, require_decided
from ..promotion import _git
from ..telemetry import Trace, current
from ..test_runner import (resolve_test_profile, run_test_profile,
                           snapshot_self, snapshot_workspace)
from ..tool_lanes import cancel_task
from ..verification import verify_candidate
from .paths import (ACTIVE, DETERMINISTIC_MODE, MAX_FILE, PATCH_MODES, digest,
                    TEST_EDIT_RULE, is_regression_test, source_path)
from .remote_verify import run_remote_verification
from .work_time import GpuWaitTimeout, WorkClock, current_clock, within


# 互換のための差し替え口: 分割前は studio.jobs.run_regressions を
# patch して回帰実行を差し替えるテストがあった。実行時にパッケージ
# 属性を引くことで、その差し替え口を分割後もそのまま保つ。
async def run_regressions(candidate, config, timeout, changed_files=None, full_regression=False, verification_level=None):
    from . import run_regressions as _impl
    return await _impl(candidate, config, timeout, changed_files=changed_files, full_regression=full_regression, verification_level=verification_level)


# 設定の数値検証。JSON の数値と数値文字列は従来通り受け付け、bool・
# None・配列・非数値文字列は不明瞭な TypeError ではなく、どの設定が
# 悪いか分かる ValueError にする(担当G/I の不正設定=明示エラー方針)。
def _config_int(value,default,label):
    if value is None and default is not None:raise ValueError(f'Invalid config {label}: null is not allowed')
    if isinstance(value,bool) or isinstance(value,(list,dict)):raise ValueError(f'Invalid config {label}: expected a number')
    try:number=int(value)
    except (TypeError,ValueError,OverflowError):raise ValueError(f'Invalid config {label}: expected a number') from None
    if isinstance(value,float) and value!=number:raise ValueError(f'Invalid config {label}: expected an integer')
    return number

def _development_config(config):
    cfg=config.get('development',{}) if isinstance(config,dict) else None
    if not isinstance(cfg,dict):raise ValueError('Invalid config development: expected an object')
    return cfg


def make_diff(original,updated,name,is_new=False,is_deleted=False):
    """Unified diff with explicit line terminators.

    splitlines() alone erases a change that only adds/removes the final
    newline, so the candidate looked unchanged ("No source changes").
    Keeping line endings (splitlines(True)) makes that a real diff, and a
    content line without a trailing newline gets git's
    "\\ No newline at end of file" marker instead of merging with the
    next diff line (e.g. "-a+b"). CRLF/CR are normalised first, matching
    the checkpoint path, so line-ending style alone is not a change here.
    """
    original=original.replace('\r\n','\n').replace('\r','\n')
    updated=updated.replace('\r\n','\n').replace('\r','\n')
    # 空のファイルを消す変更は、中身の差が無くても差分に出す。
    if original==updated:return f'--- a/{name}\n+++ /dev/null\n' if is_deleted else ''
    lines=difflib.unified_diff(original.splitlines(True),updated.splitlines(True),fromfile='/dev/null' if is_new else 'a/'+name,tofile='/dev/null' if is_deleted else 'b/'+name,lineterm='\n')
    return ''.join(line if line.endswith('\n') else line+'\n\\ No newline at end of file\n' for line in lines)


def source_revision(root):
    """候補を作った時点のコミット。Git管理でない・調べられないときは None。

    反映の可否はファイルのハッシュで決める。これは後から経緯を追うための記録。
    """
    try:return _git(root,'rev-parse','HEAD',timeout=10).strip() or None
    except (OSError,RuntimeError,subprocess.SubprocessError):return None


def verify_scope(candidate,scope,deletes):
    """残すファイルだけ構文を調べ、消すファイルは「検査の対象外」と明記する。"""
    result=verify_candidate(candidate,[n for n in scope if n not in deletes])
    result['checks']+=[{'file':n,'status':'not_applicable','check':'deletion','detail':'候補で消すファイル。構文検査の対象外（合格ではない）。参照の残りは回帰テストか差分で確認する'} for n in scope if n in deletes]
    return result


class JobRunnerMixin:
    # 役割ごとの期限は設定で調整できるが、上下限で挟んで極端な値を無効化する。
    # モデル無通信タイムアウト（inference側）とは別に、ステップ全体の上限を持つ。
    def step_deadline(self,role):
        timeouts=_development_config(self.config).get('step_timeout_seconds',{})
        # 役割固定deadlineは廃止（設計ID T）。既定は予算クラスstandard=300秒。
        default=300
        # スカラー指定は全役割共通の期限として扱う(設定ミスで照会を落とさない)。
        if isinstance(timeouts,dict):value=timeouts.get(role,default)
        elif timeouts is None:raise ValueError('Invalid config development.step_timeout_seconds: null is not allowed')
        else:value=timeouts
        return max(5,min(1800,_config_int(value,default,'development.step_timeout_seconds')))
    # ジョブ1件が働ける時間の上限（秒）。順番待ちは含まない。
    def job_limit(self):
        return max(30,min(7200,_config_int(_development_config(self.config).get('job_timeout_seconds',1800),1800,'development.job_timeout_seconds')))
    # 働いた時間の記録（§114）。始めた印だけで終わりが無ければ、途中で本体が
    # 止まったということ。書けなくても、ジョブは止めない。
    def _time_started(self,id):
        try:
            with closing(self.db()) as c:c.execute('INSERT OR REPLACE INTO dev_job_times VALUES (?,?,NULL)',(id,time.time()));c.commit()
        except Exception:pass
    def _time_finished(self,id,clock):
        try:
            with closing(self.db()) as c:c.execute('UPDATE dev_job_times SET worked=? WHERE job_id=?',(round(clock.worked(),3),id));c.commit()
        except Exception:pass
    # 動き始めていなければ None。
    def job_time(self,id):
        with closing(self.db()) as c:row=c.execute('SELECT started,worked FROM dev_job_times WHERE job_id=?',(id,)).fetchone()
        return {'started':row[0],'worked':row[1]} if row else None
    # モデル呼び出しの共通口。委任回数の予算・期限・ステップ記録を一元管理し、
    # 呼び出し側が個別に上限を破れないようにする。失敗も必ず記録してから伝播。
    async def call(self,id,role,text,structured=False):
        cfg=_development_config(self.config)
        with closing(self.db()) as c:count=c.execute('SELECT COUNT(*) FROM agent_steps WHERE job_id=?',(id,)).fetchone()[0]
        if count>=max(1,min(40,_config_int(cfg.get('max_delegations',20),20,'development.max_delegations'))):raise ValueError('Delegation budget exhausted')
        if not self.update(id,stage=role):raise RuntimeError('Job is no longer active; model call not started')
        # 期限は、GPUの順番待ちを除いた時間で数える（§99）。
        clock=current_clock.get() or WorkClock();waited=clock.waited()
        start=time.monotonic();status='failed';trace=Trace(self.events_store,id,role,structured,clock);token=current.set(trace)
        deadline=self.step_deadline(role)
        with closing(self.db()) as c:
            step=c.execute('INSERT INTO agent_steps(job_id,role,status,elapsed,created) VALUES (?,?,?,?,?)',(id,role,'running',0,time.time())).lastrowid;c.commit()
        try:
            trace.emit('step_started',deadline_seconds=deadline)
            req=self.raw_request(id);ov={k:req.get(k) for k in ('model','thinking') if req.get(k) is not None}
            result=await within(self.ask(role,text,**ov) if ov else self.ask(role,text),clock,deadline);status='completed';return result
        except asyncio.TimeoutError:
            status='timeout';trace.emit('step_timeout',deadline_seconds=deadline);raise RuntimeError(role+' timeout after '+str(deadline)+' seconds') from None
        except asyncio.CancelledError:status='cancelled';raise
        except Exception as e:
            trace.emit('step_error',error_type=type(e).__name__,error=self.events_store.clean(str(e))[:1000]);raise
        finally:
            # 待ったまま止めた工程の待ちを、次の工程へ持ち越さない。
            clock.wait_finished();waited=clock.waited()-waited
            current.reset(token)
            # 後始末の失敗(DB競合等)で取消・本来の例外を覆い隠さない。
            # 取消が伝播しないとジョブが running のまま残るため。
            try:
                with closing(self.db()) as c:c.execute('UPDATE agent_steps SET status=?,elapsed=? WHERE id=?',(status,time.monotonic()-start,step));c.commit()
                trace.flush(True);trace.emit('step_finished',status=status,elapsed=round(time.monotonic()-start,3),gpu_wait_seconds=round(waited,3))
            except Exception:pass
    # ジョブ全体の時間上限と直列実行ゲート。タイムアウト・キャンセル・例外は
    # いずれも状態へ記録して終端させ、running のまま残さない。
    async def run_timed(self,id,root,req):
        # 残ったスレッドやプロセスも終わってから、対象の予約を解放する（§94）。
        with job_work(id,self.grants.finish_job,self.grants.mark_uncontained):
            await self._run_timed(id,root,req)
    async def _run_timed(self,id,root,req):
        try:
            async with self.run_gate:
                if self.get(id)['status']!='queued':return
                # 作業の残り時間で短くした上限は、投入時の記録にある（§114）。
                limit=min(self.job_limit(),req.get('time_limit_seconds') or 7200)
                # GPUの順番待ちは作業の時間に数えない。待ちの合計にも、同じ長さの上限を置く（§99）。
                clock=WorkClock();token=current_clock.set(clock);self._time_started(id)
                try:await within(self.run(id,root,req),clock,limit,wait_seconds=limit)
                finally:current_clock.reset(token);self._time_finished(id,clock)
        except GpuWaitTimeout:
            # 下の時間切れと同じ理由で、cancelled からも遷移を許す。
            if self.update(id,from_statuses=('queued','running','cancelled'),status='failed',error='GPU wait limit reached',stage='timeout'):self.events_store.add(id,'gpu_wait_timeout',wait_limit_seconds=limit)
        except asyncio.TimeoutError:
            # run側のキャンセル処理が先に cancelled を書く場合があるため
            # cancelled からも遷移を許し、タイムアウトを最終結果にする。
            # needs_review/failed 等の確定済み終端は上書きしない。
            if self.update(id,from_statuses=('queued','running','cancelled'),status='failed',error='Job time budget exhausted',stage='timeout'):self.events_store.add(id,'job_timeout')
        except asyncio.CancelledError:
            # 状態書込に失敗しても取消自体は必ず伝播させる。
            try:self.update(id,status='cancelled',stage='cancelled')
            except Exception:pass
            raise
        except Exception as e:
            if self.update(id,status='failed',error=self.events_store.clean(str(e))[:2000]):self.events_store.add(id,'job_failed',error=self.events_store.clean(str(e))[:2000])
    # 現在の候補と基準との差分をファイルへ原子的に書き出す（tmp経由の置換）。
    # 途中失敗やキャンセル時でも、その時点の部分差分を確認できるようにする。
    # deleted は、消すと宣言したファイル。宣言の無い欠落は差分に出さない。
    def checkpoint(self,id,folder,candidate,originals,root=None,deleted=()):
        changes=[]
        for name,raw in originals.items():
            path=source_path(candidate,name)
            if not path.is_file():
                if name in deleted and (raw or ((root or self.base)/name).is_file()):changes.append({'file':name,'diff':make_diff(raw.decode('utf-8'),'',name,is_deleted=True)})
                continue
            original=raw.decode('utf-8').replace('\r\n','\n');updated=path.read_text(encoding='utf-8')
            diff=make_diff(original,updated,name,is_new=not raw and not ((root or self.base)/name).is_file())
            if diff:changes.append({'file':name,'diff':diff})
        diff=''.join(x['diff'] for x in changes);temp=folder/'changes.diff.tmp';temp.write_text(diff,encoding='utf-8');temp.replace(folder/'changes.diff')
        return changes,diff
    def diff(self,id,offset=0,limit=12000):
        row=self.get(id)
        active=row['status'] in ACTIVE
        if type(offset)!=int or type(limit)!=int or offset<0 or not 1<=limit<=24000:raise ValueError('Invalid page range')
        file=self.base/'.localai-work'/id/'changes.diff'
        if not file.is_file() and not active:raise ValueError('No completed diff')
        text=file.read_text(encoding='utf-8') if file.is_file() else '';end=min(len(text),offset+limit)
        return {'offset':offset,'total_chars':len(text),'next_offset':end if end<len(text) else None,'text':text[offset:end],'complete':row['status']=='needs_review','status':row['status'],**({'note':'候補を作っている途中。差分はまだそろっていない'} if active else {})}
    # 検証テストの実行範囲を決める。verification_level は呼び出し側指定で、
    # none は固定プロファイルも回さない (未実行を合格と表示しない)。
    # 旧ジョブ (level未記録) は決定的パッチ=related、それ以外=full の従来動作。
    async def _run_verification_tests(self,candidate,profile,timeout,scope,req,deterministic):
        level=req.get('verification_level') or ('related' if deterministic else 'full')
        if req.get('full_regression'):level='full'
        # §53: 自動適用候補は、記録なし・前回失敗・10回・12時間超で
        # 検証を全件へ自動昇格する。文書のみ候補は免除して持ち越す。
        escalated=None
        if req.get('auto_promote') and not profile and level in ('none','related'):
            from ..full_regression import escalation_reason,is_docs_only,load_state
            if not is_docs_only(scope):
                escalated=escalation_reason(load_state(self.base))
                if escalated:level='full'
        if level=='none':
            reason='verification_level=none 明示指定のため回帰テスト未実行 (合格ではない)。構文チェックのみ実施'
            return {'status':'not_applicable','test_count':0,'test_scope':'none','selected_tests':[],'selection_reason':reason,'verification_level':'none','detail':reason}
        if profile:
            # プロファイル選択時は全体の test_timeout_seconds で上書きせず、
            # プロファイル自身の timeout_seconds を効かせる (timeout=None)。
            # 修復後の再実行もこの経路を通るため同じ扱いになる。
            result=await run_test_profile(candidate,self.config,profile,None)
            result.setdefault('verification_level',level);result.setdefault('test_scope','profile')
            return result
        result=await run_regressions(candidate,self.config,timeout,changed_files=scope,full_regression=(level=='full'),verification_level=level)
        # §53: 全件実行の結果は永続記録し、失敗時は合格まで昇格を続ける。
        if result.get('test_scope')=='full' and result.get('status') in ('pass','fail','error','timeout'):
            from ..full_regression import record_full_result
            try:record_full_result(self.base,result)
            except Exception as e:result['full_regression_record_error']=str(e)[:500]
        if escalated:
            result['full_regression_escalated']=escalated
            result['requested_verification_level']=req.get('verification_level')
        return result
    # 実行本体。候補スナップショット作成→編集→検証→レビューの順に進み、
    # どの段階で失敗しても実ソースには触れず、候補と差分だけが残る。
    async def run(self,id,root,req):
        folder=self.base/'.localai-work'/id;candidate=folder/'candidate';manifest={};originals={};changes=[];history=None
        # 実行開始は queued→running の原子遷移でclaimする。再開・再送・
        # 別プロセスと競合しても、claimできた1つだけが実行し、他は
        # 何もせず戻る（二重実行防止の要）。
        try:
            if not self.claim(id):return
            if current_work():current_work().claimed()
        except Exception as e:
            # 予約・割当の再照合に失敗したら実行せず終端化する。
            self.update(id,from_statuses=('queued',),status='failed',stage='reservation',error=str(e)[:1000]);return
        try:
            candidate.mkdir(parents=True)
            # For self-development, provide dependencies and baseline tests in an isolated snapshot.
            self_job=root.resolve()==self.base.resolve()
            # project ワークスペース: プロジェクトルート (start.bat/CLAUDE.md/docs)
            # の候補。候補レイアウトはルート相対のままとし、回帰テスト用に
            # 本体スナップショットを候補内の本体ディレクトリへ置く。
            project_job=root.resolve()==self.base.resolve().parent
            test_candidate=candidate if self_job else candidate/self.base.name
            profile=resolve_test_profile(self.config,req.get('workspace','self'),req.get('test_profile'))
            # 対象プロジェクトの指示ファイル（CLAUDE.md等）を収集し、ハッシュを
            # 記録する。どの規約で編集したかを後から検証できるようにするため。
            removing=req.get('deleted_files',[]);moved={}
            rules_root,rule_paths=instruction_scope(self.config,self.base,root,[*req['files'],*removing])
            instructions=collect_instructions(rules_root,rule_paths)
            self.events_store.add(id,'project_instructions',workspace=req.get('workspace','self'),missing=instructions['missing'],state=instructions['state'],conflict_check=instructions['conflict_check'],conflicts=instructions['conflicts'],unresolved=instructions['unresolved'],files=[{k:f[k] for k in ('path','sha256','scope','truncated','error') if k in f} for f in instructions['files']])
            # 読めない指示書や、判断の無い矛盾があれば、モデルを呼ばずに変更を保留する。
            # 規約が無いだけなら続ける。意味の矛盾は機械では見つけられない（§84）。
            instructions=require_decided(instructions,req.get('instruction_decisions'))
            snapshot=None
            if self_job:snapshot_self(root,candidate,self.config)
            elif project_job:snapshot_self(self.base,test_candidate,self.config)
            elif profile:snapshot=await in_thread(snapshot_workspace,root,candidate)
            # Bind edits to submission source; inherit only a verified parent candidate.
            deterministic=req.get('mode')==DETERMINISTIC_MODE
            parent_root=root;inherited={};parent_hashes={};inherit_set=set();reconciliation={'superseded':[],'dropped':[]}
            if req.get('parent_job_id'):
                plan_parent=self.parent_plan(req['parent_job_id'],root,deterministic=deterministic,edit_files=[n for n in req['files'] if n not in req.get('new_files',[])])
                parent_root=plan_parent['candidate'];inherited=plan_parent['files'];parent_hashes=plan_parent['hashes']
                inherit_set=set(plan_parent['inherit']);reconciliation={'superseded':plan_parent['superseded'],'dropped':plan_parent['dropped']}
                if reconciliation['superseded'] or reconciliation['dropped']:
                    self.events_store.add(id,'parent_reconciled',parent_job_id=req['parent_job_id'],parent_status=plan_parent['status'],**reconciliation)
            # Dropped inheritance stays out of scope so promotion can never
            # overwrite newer live source with a stale candidate file.
            # 編集範囲は「引き継ぐ親ファイル＋今回の宣言ファイル」に固定する。
            # ドリフトで引き継ぎを落としたファイルは範囲外に置き、昇格時に
            # 新しい実ソースを古い候補で上書きする経路を断つ。
            scope=list(dict.fromkeys([*[n for n in inherited if n in inherit_set],*req['files'],*removing]))
            # 今回消すファイルと、親候補が消したファイル（ハッシュが None）。
            deletes=set(removing)|{n for n in inherit_set if parent_hashes[n] is None}
            for name in scope:
                p=source_path(root,name);old=p.read_bytes() if p.is_file() else b'';old_hash=digest(old) if p.is_file() else None
                originals[name]=old;manifest[name]=old_hash
                if name in req['files'] or name in removing:
                    src=source_path(parent_root,name) if name in inherit_set else p
                    actual=digest(src.read_bytes()) if src.is_file() else None
                    # 投入時から基準が変わっていたら即中止する。古い前提で作った
                    # 編集を新しいソースへ当てる事故を、ハッシュ照合で防ぐ。
                    if actual!=req['base_hashes'][name] or (actual is None and src.exists()):raise ValueError('Source changed since submission: '+name)
                src=source_path(parent_root,name)
                raw=(src.read_bytes() if src.is_file() else None) if name in inherit_set else old
                if name in inherit_set and ((None if raw is None else digest(raw))!=parent_hashes[name] or old_hash!=inherited[name]):raise ValueError('Parent or live source changed while copying: '+name)
                dest=source_path(candidate,name)
                # 写しに入っている分も含めて候補から消す。改名の元になる中身は控える。
                if name in deletes:moved[name]=raw;dest.unlink(missing_ok=True);continue
                dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(raw)
            (folder/'manifest.json').write_text(json.dumps({'root':str(root),'workspace':req.get('workspace','self'),'files':manifest,'deleted':sorted(deletes),'source_revision':await in_thread(source_revision,root),'parent_job_id':req.get('parent_job_id'),'test_profile':profile['name'] if profile else None,'project_instructions':instructions['files'],'project_instruction_conflicts':instructions['conflicts'],'instruction_root':str(rules_root),'instruction_directories':instructions['searched'],'snapshot':snapshot},indent=2),encoding='utf-8')
            history=await in_thread(History,folder,self.config.get('development',{}).get('candidate_git',True))
            await in_thread(history.commit,root,[n for n in scope if manifest[n] is not None],'基準ソース')
            self.events_store.add(id,'git_checkpoint',**(await in_thread(history.report)))
            if inherit_set:
                inherit_message='レビュー済み候補を継承 '+req['parent_job_id'][:8] if plan_parent['status']=='needs_review' else '失敗候補を継承 '+req['parent_job_id'][:8]
                await in_thread(history.commit,candidate,[n for n in scope if n in inherit_set],inherit_message)
            if removing:await in_thread(history.commit,candidate,removing,'削除: '+', '.join(removing)[:200])
            self.checkpoint(id,folder,candidate,originals,root,deletes)
            goal=req['goal'];mode=req.get('mode','auto');degraded=[];rules=instructions['text']
            if any(is_regression_test(n) for n in req['files']):rules+='\n'+TEST_EDIT_RULE
            # 却下された候補を継承した場合は、理由を要求に続けて全工程へ渡す（§77）。
            rejections=await in_thread(self.rejection_notes,req.get('parent_job_id'))
            if rejections:
                goal+='\n\n継承元の候補が却下された理由（同じ問題を残さない）:\n'+'\n'.join(rejections)
                self.events_store.add(id,'rejection_reasons_applied',count=len(rejections))
            # auto は計画・テスト設計をモデルに委ねるが、失敗しても全体を
            # 落とさず degraded として記録し、要求文自体を計画として続行する。
            # ただし劣化したことは結果に残し、成功と区別できるようにする。
            if mode=='auto':
                try:plan=await self.call(id,'planning','開発計画を簡潔に作成。要求: '+goal+'\n対象: '+', '.join(req['files'])+'\n変更範囲と受入条件を明記。\n'+rules)
                except (RuntimeError,ValueError) as e:
                    plan=goal;degraded.append('planning: '+str(e));self.events_store.add(id,'fallback',role='planning',reason=self.events_store.clean(str(e)))
                try:test_plan=await self.call(id,'test_design','実装を見ずに要求から受入テスト条件を簡潔に設計。コード実行はしない。要求:'+goal+'\n'+rules)
                except (RuntimeError,ValueError) as e:
                    test_plan='Independent test design unavailable. Supervisor must verify requirements: '+goal;degraded.append('test_design: '+str(e));self.events_store.add(id,'fallback',role='test_design',reason=self.events_store.clean(str(e)))
            else:
                plan=req['plan'];test_plan=req['acceptance'];self.events_store.add(id,'supervisor_plan',mode=mode,plan=self.events_store.text(plan),acceptance=self.events_store.text(test_plan))
            max_rounds=max(1,min(3,int(self.config.get('development',{}).get('max_revision_rounds',2))))
            for name in req['files']:
                path=candidate/name;raw=path.read_bytes();original=raw.decode('utf-8');newline='\r\n' if b'\r\n' in raw else '\n';original=original.replace('\r\n','\n');text=original;feedback=reason=''
                self.events_store.add(id,'file_started',file=name,mode=mode)
                if mode in PATCH_MODES:
                    entry=req['patches'][name];origin=entry.get('from')
                    if origin is not None:
                        # 改名: 消す側の中身に編集を当てる。編集が無ければ1バイトも変えない。
                        raw=moved[origin];original=raw.decode('utf-8');newline='\r\n' if b'\r\n' in raw else '\n';original=original.replace('\r\n','\n')
                    modified=entry['content'] if 'content' in entry else original if entry['edits']==[] and origin is not None else apply_edits(original,entry['edits'],max_edits=64 if deterministic else 12,max_new=MAX_FILE if deterministic else 24000,name=origin or name)
                    path.write_bytes(raw if origin is not None and modified==original else modified.replace('\n',newline).encode('utf-8'))
                    check=verify_candidate(candidate,[name]);self.checkpoint(id,folder,candidate,originals,root,deletes)
                    if check['status']=='fail':raise ValueError('Supervisor patch syntax failed: '+name+' '+json.dumps(check,ensure_ascii=False))
                    await in_thread(history.commit,candidate,[name],'監督パッチ: '+name)
                    self.events_store.add(id,'git_checkpoint',**(await in_thread(history.report)))
                    self.events_store.add(id,'file_finished',file=name,verification=check['status']);continue
                # 大きなファイルは範囲を絞ってモデルへ渡す。全文を渡すと
                # コンテキスト圧迫と無関係な箇所の改変リスクが増えるため。
                # 範囲外（prefix/suffix）は機械的に保持し、モデルは触れない。
                # Direct mode uses supervisor-selected source ranges; auto mode uses bounded planner.
                if len(text)>18000 or name in req.get('ranges',{}):
                    lines=text.splitlines(keepends=True);outline='\n'.join(f'{i+1}: {line.strip()[:120]}' for i,line in enumerate(lines) if re.match(r'\s*(?:async def |def |class |function |@app\.|export |public |private |protected |func |fn )',line))[:10000]
                    choice=req.get('ranges',{}).get(name)
                    if choice is None:
                        for range_attempt in range(2):
                            try:
                                choice=parse_object(await self.call(id,'planning',f'要求:{goal}\n計画:{plan}\n{rules}\nファイル:{name}\n全{len(lines)}行。編集すべき連続行範囲をJSON {{"start":1,"end":50}} だけで回答。\n{outline}',structured=True))
                                a,b=choice.get('start'),choice.get('end')
                                if type(a)!=int or type(b)!=int or not 1<=a<=b<=len(lines) or len(''.join(lines[a-1:b]))>18000:raise ValueError('Invalid or oversized source range')
                                break
                            except (RuntimeError,ValueError,TypeError) as e:
                                self.events_store.add(id,'range_rejected',file=name,attempt=range_attempt+1,reason=self.events_store.clean(str(e))[:500])
                                if range_attempt==1:raise ValueError('Range selection failed; provide exact ranges in direct mode: '+name) from e
                    start,end=choice.get('start'),choice.get('end')
                    if type(start)!=int or type(end)!=int or not 1<=start<=end<=len(lines):raise ValueError('Invalid source range')
                    prefix=''.join(lines[:start-1]);segment=''.join(lines[start-1:end]);suffix=''.join(lines[end:])
                    if len(segment)>18000:raise ValueError('Selected source range too large; narrow task')
                else:prefix='';segment=text;suffix=''
                # 編集試行は上限回数まで。構文検証に落ちた候補は元の内容へ
                # 戻してから再試行し、壊れた状態を次試行の前提にしない。
                # 「変更なし」の応答も失敗として扱い、空振りを成功にしない。
                for attempt in range(max_rounds):
                    spec=edit_prompt(goal,plan,test_plan,rules,name,feedback,segment)
                    self.events_store.add(id,'edit_attempt',file=name,attempt=attempt+1,max_attempts=max_rounds)
                    try:
                        if name in req['new_files']:
                            proposed=parse_object(await self.call(id,'code',f'要求:{goal}\n計画:{plan}\n受入条件:{test_plan}\n{rules}\n対象新規ファイル:{name}\n前回指摘:{feedback}\nJSON {{"content":"新規ファイルの全内容"}} のみ。',structured=True))
                            modified=proposed.get('content')
                            if not isinstance(modified,str) or not modified.strip() or len(modified)>MAX_FILE:raise ValueError('Invalid new file content')
                        else:
                            proposed=parse_object(await self.call(id,'code',spec,structured=True));edits=proposed.get('edits');modified=segment if edits==[] else apply_edits(segment,edits,name=name)
                            if modified==segment:raise ValueError('No actual change to selected source')
                        text=prefix+modified+suffix
                        if len(text.encode('utf-8'))>MAX_FILE:raise ValueError('Candidate file too large')
                        path.write_bytes(text.replace('\n',newline).encode('utf-8'))
                        result=verify_candidate(candidate,[name]);feedback=reason=json.dumps(result,ensure_ascii=False)
                        if result['status']!='fail':break
                        path.write_bytes(raw)
                        self.events_store.add(id,'edit_rejected',file=name,reason='syntax check failed')
                    except (ValueError,TypeError,KeyError,RuntimeError) as e:
                        # 担当のモデルには同じソースを渡しているので、違う所まで返す。記録には中身を残さない（§97）。
                        reason=self.events_store.clean(str(e));feedback=self.events_store.clean(e.explain(True)) if isinstance(e,EditMismatch) else reason
                        self.events_store.add(id,'edit_rejected',file=name,reason=reason[:1000]);continue
                else:raise ValueError('Edit/verification failed: '+name+' '+reason[:500])
                diff=make_diff(original,text,name,is_new=name in req['new_files'])
                if diff:changes.append({'file':name,'diff':diff})
                self.checkpoint(id,folder,candidate,originals,root,deletes)
                await in_thread(history.commit,candidate,[name],'実装: '+name)
                self.events_store.add(id,'git_checkpoint',**(await in_thread(history.report)))
                self.events_store.add(id,'file_finished',file=name,verification=result['status'])
            # 全ファイル編集後に候補全体を検証する。テスト実行は固定プロファイル
            # または自プロジェクトの回帰スイートのみで、任意コマンドは受け付けない。
            # プロファイル未設定の外部プロジェクトは構文確認のみとし、その旨を明記する。
            verification=verify_scope(candidate,scope,deletes)
            self.update(id,stage='verification')
            self.events_store.add(id,'verification_started',files=scope)
            timeout=self.config.get('development',{}).get('test_timeout_seconds',180)
            if verification['status']!='fail' and (profile or self_job or project_job):
                verification['regressions']=await self._run_verification_tests(test_candidate if (self_job or project_job) and not profile else candidate,profile,timeout,scope,req,deterministic)
                repairs=[]
                # Only bounded functional repair when local execution has been explicitly enabled.
                # Qwen selects an already authorised file; no extra paths or shell commands.
                # 回帰失敗の自動修復は auto のみ、回数上限付き。修復対象は
                # 宣言済みファイル内に限られ、回帰テスト自体の改変は禁止する。
                # 監督指定モード（direct/patch）では勝手に直さず失敗として返す。
                for _ in range(max_rounds if mode=='auto' else 0):
                    if verification['regressions']['status']!='fail':break
                    self.update(id,stage='repair regression failure')
                    try:
                        log=verification['regressions'].get('log_tail','')[-6500:]
                        outline=[]
                        for n in req['files']:
                            text=(candidate/n).read_text(encoding='utf-8');lines=text.splitlines();defs=[f'{i+1}: {x.strip()[:100]}' for i,x in enumerate(lines) if re.match(r'\s*(?:async def |def |class |function |@app\.|export |public |private |protected |func |fn )',x)]
                            outline.append(n+f' ({len(lines)} lines)\n'+'\n'.join(defs)[:1600])
                        choice=parse_object(await self.call(id,'planning',f'要求:{goal}\n{rules}\nテスト失敗ログ（参考情報）:\n{log}\n許可対象:\n'+ '\n'.join(outline)[:7500]+'\n修正対象1個と行範囲をJSON {"file":"相対パス","start":1,"end":20,"reason":"原因"} のみで出力。既存回帰試験を弱めない。',structured=True))
                        name=choice.get('file');start=choice.get('start');end=choice.get('end')
                        if name not in req['files'] or is_regression_test(name):raise ValueError('Repair outside implementation scope')
                        path=source_path(candidate,name);raw=path.read_bytes();text=raw.decode('utf-8').replace('\r\n','\n');lines=text.splitlines(keepends=True)
                        if type(start)!=int or type(end)!=int or not 1<=start<=end<=len(lines):raise ValueError('Invalid repair range')
                        segment=''.join(lines[start-1:end])
                        if len(segment)>16000:raise ValueError('Repair range too large')
                        proposed=parse_object(await self.call(id,'code',f'要求:{goal}\n{rules}\n原因候補:{choice.get("reason", "")}\n失敗ログ（参考情報）:{log}\n対象:{name}\nこの範囲だけ修正。JSON {{"edits":[{{"old":"完全一致文字列","new":"置換後"}}]}} のみ。\n---SOURCE---\n{segment}',structured=True))
                        modified=apply_edits(segment,proposed.get('edits'),name=name);updated=''.join(lines[:start-1])+modified+''.join(lines[end:]);newline='\r\n' if b'\r\n' in raw else '\n'
                        path.write_bytes(updated.replace('\n',newline).encode('utf-8'));check=verify_candidate(candidate,[name])
                        if check['status']=='fail':path.write_bytes(raw);raise ValueError('Repair syntax check failed')
                        repairs.append({'file':name,'status':'applied_to_candidate'})
                        self.checkpoint(id,folder,candidate,originals,root,deletes);await in_thread(history.commit,candidate,[name],'回帰試験の修復: '+name)
                        verification=verify_scope(candidate,scope,deletes);verification['regressions']=await self._run_verification_tests(test_candidate if (self_job or project_job) and not profile else candidate,profile,timeout,scope,req,deterministic)
                    except (ValueError,TypeError,KeyError,RuntimeError) as e:repairs.append({'status':'failed','detail':str(e)[:500]})
                verification['repairs']=repairs
                if verification['regressions']['status'] in ('fail','error','timeout'):verification['status']='fail'
            elif req.get('verification_level')=='none' and verification['status']!='fail':
                verification['regressions']=await self._run_verification_tests(test_candidate if (self_job or project_job) and not profile else candidate,profile,timeout,scope,req,deterministic)
            else:verification['regressions']={'status':'skipped','test_scope':'skipped','verification_level':req.get('verification_level'),'detail':('Syntax checks only: no test profile configured for workspace '+repr(req.get('workspace','self'))+' (development.test_profiles in local config), so no project tests were run.' if not self_job else 'Syntax checks failed; regression suite not run.')}
            self.events_store.add(id,'verification_finished',verification=verification)
            with closing(self.db()) as c:c.execute('INSERT INTO verification_results(job_id,result,created) VALUES (?,?,?)',(id,json.dumps(verification,ensure_ascii=False),time.time()));c.commit()
            changes,diff=self.checkpoint(id,folder,candidate,originals,root,deletes)
            # New files are compared to an absent source in the final manifest. Empty diffs never pass.
            # 差分が空なら検証結果によらず失敗。何も変えていない候補を
            # needs_review に上げて承認判断を誤らせることを防ぐ。
            if not changes:verification['status']='fail';verification['reason']='No source changes'
            # リモート固定操作列: ローカル検証を通った候補だけを対象PCの
            # 独立worktreeで検証する。不合格・未実施・拒否・タイムアウト・
            # キャンセルはいずれもジョブを合格扱いにしない。
            remote_result=None
            if req.get('remote'):
                if verification['status']=='fail':
                    remote_result={'status':'not_executed','method':req['remote'].get('method'),'target':req['remote'].get('target'),'profile':req['remote'].get('profile'),'base_sha':req['remote'].get('base_sha'),'steps':[],'worktree_kept':None,'reason':'local verification failed; remote verification not executed'}
                    self.events_store.add(id,'remote_verification_finished',status='not_executed',reason=remote_result['reason'])
                else:
                    self.update(id,stage='remote_verification')
                    # 比較対象は候補範囲全体（継承ファイルの親ディレクトリ分も含む）。
                    remote_result=await run_remote_verification(self.remote_service,id,req['remote'],scope,candidate,manifest,{**collect_instructions(root,scope),'decided':[a['id'] for a in instructions['applied']]},lambda kind,**kw:self.events_store.add(id,kind,**kw))
                verification['remote']=remote_result
                if remote_result['status']!='pass':
                    verification['status']='fail'
                    verification['reason']='Remote verification '+remote_result['status']+' (not a pass)'
            review='Supervisor review required';review_status='external_required'
            if req.get('local_review') and changes and verification['status']!='fail':
                try:
                    review=await self.call(id,'review','独立レビュー。要求:'+goal+'\n受入条件:'+test_plan+'\n'+rules+'\n変更差分（抜粋）:\n'+diff[:12000]+'\n検証:'+json.dumps(verification,ensure_ascii=False)[:3000]+'\n未確認事項と問題を明示。');review_status='completed'
                except (ValueError,RuntimeError) as e:review=self.events_store.clean(str(e));review_status='failed_external_review_required'
            with closing(self.db()) as c:model_steps=c.execute('SELECT COUNT(*) FROM agent_steps WHERE job_id=?',(id,)).fetchone()[0]
            result={'plan':plan,'test_plan':test_plan,'files':[x['file'] for x in changes],'diff_chars':len(diff),'verification':verification,'review':review,'review_status':review_status,'degraded_steps':degraded,'candidate':str(candidate),'diff_preview':diff[:12000],'candidate_hashes':{n:None if n in deletes else digest((candidate/n).read_bytes()) for n in scope},'deleted_files':sorted(deletes),'source_revision':json.loads((folder/'manifest.json').read_text(encoding='utf-8'))['source_revision'],'diff_hash':digest(diff.encode('utf-8')),'git':await in_thread(history.report),'parent_job_id':req.get('parent_job_id'),'deterministic':deterministic,'model_used':model_steps>0,'parent_reconciliation':reconciliation,'workspace':req.get('workspace','self'),'test_profile':profile['name'] if profile else None,'project_instructions':instructions['files'],'project_instructions_missing':instructions['missing'],'project_instruction_conflicts':instructions['conflicts'],'project_instruction_conflict_check':instructions['conflict_check'],'project_instruction_state':instructions['state'],'project_instruction_unresolved':instructions['unresolved'],'project_instruction_decisions':instructions['applied'],'remote_verification':remote_result,'snapshot':snapshot}
            # 終端は needs_review か failed のどちらか。ここで実ソースへの
            # 反映は決して行わず、最終判断は差分を見た人間側に残す。
            status='needs_review' if verification['status']!='fail' else 'failed'
            stage='awaiting local review' if status=='needs_review' else ('remote verification failed' if remote_result and remote_result['status']!='pass' and remote_result['status']!='not_executed' else 'verification failed')
            # 自動適用: none/related 合格時のみ承認なしで反映+gitコミット。
            # 結果は先にDBへ書く (release_guard が needs_review と結果を読むため)。
            # 失敗したら候補は needs_review のまま残し、明示エラーにする。
            if not self.update(id,status=status,stage=stage,error=None if status=='needs_review' else verification.get('reason','Verification failed'),result=json.dumps(result,ensure_ascii=False)):
                # 実行中にキャンセル／中断で終端化されていた。結果で
                # 上書きせず、自動適用もしない（候補は残る）。
                self.events_store.add(id,'job_finished_superseded',status=status);return
            # リモート指定時は投入時拒否に加え実行側でも自動適用しない。
            if status=='needs_review' and req.get('auto_promote') and not req.get('remote'):
                from ..promotion import auto_promote_candidate
                try:
                    applied=await in_thread(auto_promote_candidate,self.base,id,result['diff_hash'],req.get('goal',''),req.get('verification_level',''),work_branch=(self.config.get('development',{}) or {}).get('work_branch'))
                    result['auto_promotion']=applied;stage='auto-promoted and committed'
                    self.events_store.add(id,'auto_promoted',commit=applied.get('commit'),changed=applied.get('changed',[]),verification_level=req.get('verification_level'))
                except Exception as e:
                    result['auto_promotion']={'auto_promoted':False,'error':self.events_store.clean(str(e))[:1000]}
                    stage='awaiting local review (auto-promote failed)'
                    self.events_store.add(id,'auto_promote_failed',error=self.events_store.clean(str(e))[:1000])
                self.update(id,from_statuses=('needs_review',),status=status,stage=stage,result=json.dumps(result,ensure_ascii=False))
            self.events_store.add(id,'job_finished',status=status,verification=verification['status'],review_status=review_status)
        except asyncio.CancelledError:
            if originals and candidate.is_dir():self.checkpoint(id,folder,candidate,originals,root,deletes)
            self.update(id,status='cancelled',stage='cancelled');self.events_store.add(id,'job_cancelled');raise
        except Exception as e:
            if originals and candidate.is_dir():
                try:self.checkpoint(id,folder,candidate,originals,root,deletes)
                except (OSError,ValueError):pass
            error=self.events_store.clean(str(e))[:2000];self.update(id,status='failed',error=error);self.events_store.add(id,'job_failed',error=error)
    # キャンセルは実行中タスクへの通知と状態記録のみ。候補と部分差分は
    # 消さずに残し、どこまで進んだかを確認できるようにする。
    def cancel(self,id):
        self.get(id)  # 未知ジョブはここで明示エラーにする
        # 先に終端状態を原子的にclaimしてからタスクへ通知する。完了
        # 処理と競合しても、どちらか一方の終端だけが残る。タスクが
        # このプロセスに無い queued（投入直後の異常終了等）も、
        # cancelled にしておけば後続のclaimで実行されない。
        if self.update(id,status='cancelled',stage='cancelled'):
            t=self.active.get(id)
            if t:cancel_task(t)
        return self.get(id)
