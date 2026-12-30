# -*- coding: utf-8 -*-
"""ジョブの永続化と状態照会（Jobs の mixin）。

SQLite への保存（dev_jobs 等のテーブル作成・更新）と、状態照会時の
表示用派生情報（失敗分類・モデル無通信時間・次の行動）の組み立てを担う。
受付検証は submit.py、実行は runner.py が担当し、ここは保存と読み出しだけ。
"""
import asyncio, json, re, threading, time
from pathlib import Path
from contextlib import closing
from ..capability_resources import resource_ids_for_job_request
from ..inference import MODEL_IDLE_TIMEOUT_SECONDS
from ..promotion import promotion_status as read_promotion
from ..telemetry import Events


# 表示系の読み出しは壊れた保存データで全体を落とさない。手編集・旧版・
# 部分破損で request/result/payload が壊れていても、状態照会と一覧は
# 「どこが壊れているか」(data_corrupt)を明示して劣化表示する。
# 実行系(raw_request)は逆に明示エラーで止める(下記)。
def _loads_dict(raw):
    if not isinstance(raw,str):return None
    try:value=json.loads(raw)
    except ValueError:return None
    return value if isinstance(value,dict) else None

def _num(value):
    # bool は数値として扱わない。欠落・文字列等は None(不明)にする。
    if type(value) not in (int,float):return None
    number=float(value)
    return number if number==number and abs(number)!=float('inf') else None


# ジョブ状態の表示分類。一覧・詳細・絞り込みで共通の判定を1箇所に集約する。
# status=needs_review の中には「真の承認待ち」と、auto_promote や手動承認で
# 既に統合済みのものが混在する。統合済みを承認待ちと表示すると、対応が
# 必要な候補の件数を見誤るため、promotion.json の status=promoted、または
# 統合完了を示す stage の完全一致/接頭辞で integrated に分ける。
# 'auto-promoting' のような処理中 stage や、壊れた promotion.json は
# 統合済みにしない(不明なものを対応不要と誤表示しないため)。
# 残りから、却下済み(rejected)と、元のファイルが変わって反映できない候補
# (outdated)を分ける。判定は review_state.py。outdated は未反映の変更を
# 含むため、破棄可とは表示しない。
CATEGORY_LABELS={'awaiting_review':'承認待ち（真）','integrated':'統合済み',
                 'outdated':'古い候補（反映不可）','rejected':'却下済み',
                 'recovery_required':'要復旧（反映が途中）',
                 'active':'実行中・待機','failed':'失敗','closed':'中止・中断'}
# 状態の名前。画面（dev-core.js の stepStatusLabels）と同じ言葉にする。
STATUS_LABELS={'queued':'待機中','running':'実行中','completed':'完了','needs_review':'承認待ち',
               'failed':'失敗','cancelled':'中止','interrupted':'中断','timeout':'時間上限超過'}

def status_text(status):
    """チャットの記録に残す状態。英語の名前は、画面が状態を追うために残す。"""
    label=STATUS_LABELS.get(status)
    return f'{status}（{label}）' if label else str(status)

# 対応不要・破棄可として表示してよい分類。削除機能は作らず表示のみ。
DISPOSABLE_CATEGORIES=('integrated','rejected','failed','closed')
# needs_review の内訳を示す疑似状態。状態の絞り込みにも使う。
REVIEW_CATEGORIES=('awaiting_review','integrated','outdated','rejected','recovery_required')
# 検索語から分類への対応。日本語の分類名で一覧を絞れるようにする。
CATEGORY_SEARCH={'統合済み':'integrated','承認待ち':'awaiting_review',
                 '承認待ち（真）':'awaiting_review','古い候補':'outdated',
                 '却下済み':'rejected','要復旧':'recovery_required','破棄可':'disposable'}

def _job_category(status,stage,promotion_status=None,rejected=False,outdated=False):
    if status in ('queued','running'):return 'active'
    if status=='needs_review':
        stage=stage if isinstance(stage,str) else ''
        # 途中で止まった反映は、ほかの分類より先に知らせる（A-02）。
        if promotion_status=='recovery_required':return 'recovery_required'
        # 自動適用の stage は戻した後も残るので、戻した記録を優先する。
        if promotion_status=='promoted' or (promotion_status!='rolled_back' and (stage=='auto-promoted' or stage.startswith('auto-promoted '))):
            return 'integrated'
        if rejected:return 'rejected'
        return 'outdated' if outdated else 'awaiting_review'
    if status=='failed':return 'failed'
    if status in ('cancelled','interrupted'):return 'closed'
    return 'active'

def promotion_status(base,id):
    # 一覧分類とバックアップの対象選びで使う軽量判定。壊れた journal は
    # 'unknown' とし、統合済みにしない。読み方は promotion.py の1か所にする。
    return (read_promotion(base,id) or {}).get('status')

def _category_fields(status,stage,promotion_status=None,rejected=False,outdated=False):
    category=_job_category(status,stage,promotion_status,rejected,outdated)
    return {'category':category,'category_label':CATEGORY_LABELS[category],
            'disposable':category in DISPOSABLE_CATEGORIES}


class JobStoreMixin:
    def __init__(self,db,base,config,ask,remote_service=None):
        self.db=db;self.base=base;self.config=config;self.ask=ask;self.active={};self.admission=threading.Lock();self.run_gate=asyncio.Lock();self.events_store=Events(db,config,base)
        # リモート固定操作列の実行口。統合側からは設定保存と共有する
        # RemoteService 実体を注入し、テストでは差し替えられる。
        # 未注入時は config から構築する（構築自体に接続副作用はない）。
        if remote_service is None:
            from ..remote_service import RemoteService
            remote_service=RemoteService(base,config)
        self.remote_service=remote_service
        with closing(db()) as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS dev_jobs(id TEXT PRIMARY KEY,status TEXT NOT NULL,stage TEXT,request TEXT NOT NULL,result TEXT,error TEXT,created REAL,updated REAL); CREATE TABLE IF NOT EXISTS agent_steps(id INTEGER PRIMARY KEY,job_id TEXT,role TEXT,status TEXT,elapsed REAL,created REAL); CREATE TABLE IF NOT EXISTS verification_results(id INTEGER PRIMARY KEY,job_id TEXT,result TEXT,created REAL); CREATE TABLE IF NOT EXISTS vram_measurements(id INTEGER PRIMARY KEY,measurement TEXT,created REAL);''')
            c.execute('CREATE TABLE IF NOT EXISTS dev_job_times(job_id TEXT PRIMARY KEY,started REAL NOT NULL,worked REAL)')
            c.execute('CREATE TABLE IF NOT EXISTS dev_request_ids(key TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,job_id TEXT NOT NULL)')
            self._init_review_state(c)
            # 一覧 (created降順・status絞り) とステップ照会の索引。ジョブが
            # 数千件に増えても全件走査+整列にならないようにする。
            c.executescript('CREATE INDEX IF NOT EXISTS dev_jobs_created ON dev_jobs(created DESC); CREATE INDEX IF NOT EXISTS dev_jobs_status_created ON dev_jobs(status,created DESC); CREATE INDEX IF NOT EXISTS agent_steps_job ON agent_steps(job_id,id);');c.commit()
        # 再起動時の終了照合: queued/runningジョブは勝手に再開せず
        # interruptedとして明示し、束縛予約は未起動確定分だけ解放、
        # running系は終了証拠が揃うまでdrainingで保持する。
        from ..resource_grants import WorkspaceGrants
        self.grants=WorkspaceGrants(db,base,config)
        self.restart_reconciliation=self.grants.reconcile_restart()
    # 状態遷移は「遷移元状態」を条件にした単一UPDATEで原子的に行う。
    # 読み取り→判定→更新の間に別プロセス／別タスクが割り込んでも、
    # 終端状態（needs_review/failed/cancelled/interrupted）を後勝ちで
    # 上書きしたり、同じジョブを二重に実行開始したりしない。
    # 既定の遷移元は非終端（queued/running）のみ。戻り値は遷移が
    # 実際に起きたかどうかで、呼び出し側は False なら実行・反映を
    # 続けてはならない（既に誰かが終端化・実行開始している）。
    def update(self,id,from_statuses=('queued','running'),**kw):
        if not kw or set(kw)-{'status','stage','result','error'}:raise ValueError('Invalid job update fields')
        if not from_statuses or any(s not in ('queued','running','needs_review','failed','cancelled','interrupted') for s in from_statuses):raise ValueError('Invalid from_statuses')
        kw['updated']=time.time()
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                cur=c.execute('UPDATE dev_jobs SET '+','.join(k+'=?' for k in kw)+' WHERE id=? AND status IN ('+','.join('?'*len(from_statuses))+')',(*kw.values(),id,*from_statuses))
                if cur.rowcount==1 and kw.get('status') in ('needs_review','failed','cancelled','interrupted'):
                    # 終端と予約の後始末（held解放／running→draining）を
                    # 同一txで確定する。解放自体は終了証拠が別途必要。
                    self.grants._job_terminal_in_tx(c,id)
                c.commit();return cur.rowcount==1
            except BaseException:
                c.rollback();raise
    # 実行開始claim: queued→runningと束縛予約held→runningを同一txで
    # 確定する。予約がheldでない・割当が失効している場合は全体を
    # rollbackして例外とし、予約なし実行や二重実行を作らない。
    def claim(self,id):
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                cur=c.execute("UPDATE dev_jobs SET status='running',stage='snapshot',updated=? WHERE id=? AND status='queued'",(time.time(),id))
                if cur.rowcount!=1:
                    c.rollback();return False
                self.grants._claim_job_in_tx(c,id)
                c.commit();return True
            except BaseException:
                c.rollback();raise
    # 状態照会は表示用の派生情報（失敗分類・モデル無通信時間・次の行動）を
    # ここで組み立てる。保存済みの生データは書き換えない読み取り専用処理。
    def get(self,id):
        with closing(self.db()) as c:
            row=c.execute('SELECT * FROM dev_jobs WHERE id=?',(id,)).fetchone()
            if not row:raise KeyError('Unknown job')
            result=dict(row);corrupt=[]
            request=_loads_dict(result['request'])
            if request is None:corrupt.append('request');request={}
            result['request']=request
            raw_result=result['result']
            parsed_result=_loads_dict(raw_result) if raw_result else None
            if raw_result and parsed_result is None and str(raw_result).strip()!='null':corrupt.append('result')
            result['result']=parsed_result;result['data_corrupt']=corrupt
            result['steps']=[dict(r) for r in c.execute('SELECT role,status,elapsed,created FROM agent_steps WHERE job_id=? ORDER BY id',(id,))]
            for step in result['steps']:
                if step['status']=='running':
                    created=_num(step['created']);step['elapsed']=max(0,time.time()-created) if created is not None else 0
            latest=c.execute('SELECT kind,created,payload FROM dev_events WHERE job_id=? ORDER BY id DESC LIMIT 1',(id,)).fetchone()
            activity=c.execute("SELECT created,payload FROM dev_events WHERE job_id=? AND kind='model_output' ORDER BY id DESC LIMIT 1",(id,)).fetchone()
            result['latest_event']={'kind':latest[0],'created':latest[1]} if latest else None
            result['failure_kind']=None
            # 失敗理由は文字列マッチで分類するだけの表示用ラベルであり、
            # 再試行可否などの制御判断には使わない（誤分類の影響を限定する）。
            if result['status']=='failed':
                error_text=result.get('error') if isinstance(result.get('error'),str) else ''
                if 'Job time budget exhausted' in error_text:result['failure_kind']='job_timeout'
                elif 'GPU wait limit reached' in error_text:result['failure_kind']='gpu_wait_timeout'
                elif 'Ollama stream idle timeout' in error_text:result['failure_kind']='model_idle_timeout'
                elif re.search(r'timeout after [0-9]+ seconds',error_text,re.I):result['failure_kind']='step_timeout'
                elif error_text:result['failure_kind']='step_error'
            result['current_model_idle_seconds']=None
            result['current_model_idle_timeout_seconds']=MODEL_IDLE_TIMEOUT_SECONDS
            activity_payload=_loads_dict(activity[1]) if activity else None
            if activity and activity_payload is None:corrupt.append('event_payload')
            result['last_model_activity']=_num(activity_payload.get('last_model_activity')) if activity_payload else None
            created_at=_num(result['created']);updated_at=_num(result['updated'])
            end_at=time.time() if result['status'] in ('queued','running') else (updated_at if updated_at is not None else created_at)
            result['elapsed_seconds']=max(0,end_at-created_at) if created_at is not None and end_at is not None else 0
            result['active_in_process']=id in self.active
            running=next((step for step in reversed(result['steps']) if step['status']=='running'),None)
            result['current_deadline_seconds']=self.step_deadline(running['role']) if running else None
            result['current_gpu_wait_seconds']=0
            result['current_model_state']=None
            running_created=_num(running['created']) if running else None
            if running and running_created is not None:
                # 現在の実行ステップ内だけを参照し、前のモデル出力を混ぜない。
                frame=c.execute("SELECT kind,payload FROM dev_events WHERE job_id=? AND created>=? AND kind IN ('waiting_gpu','gpu_acquired','context_plan','model_output','model_metrics') ORDER BY id DESC LIMIT 1",(id,running_created)).fetchone()
                result['current_model_state']={'waiting_gpu':'waiting_gpu','gpu_acquired':'loading_or_prefill','context_plan':'loading_or_prefill','model_output':'generating','model_metrics':'finishing'}.get(frame[0],'starting') if frame else 'starting'
                result['current_gpu_wait_seconds']=self._gpu_wait(c,id,running_created)
                if not activity or (_num(activity[0]) is None or activity[0]<running_created):result['last_model_activity']=None
                if result['current_model_state'] in ('loading_or_prefill','generating'):
                    plan=c.execute("SELECT created FROM dev_events WHERE job_id=? AND created>=? AND kind='context_plan' ORDER BY id DESC LIMIT 1",(id,running_created)).fetchone()
                    baselines=[]
                    if plan and _num(plan[0]) is not None:baselines.append(float(plan[0]))
                    if result['last_model_activity'] is not None:baselines.append(result['last_model_activity'])
                    if baselines:
                        idle_seconds=max(0,time.time()-max(baselines))
                        result['current_model_idle_seconds']=round(idle_seconds,1)
                        if idle_seconds>=MODEL_IDLE_TIMEOUT_SECONDS:result['current_model_state']='model_idle_timeout'
            if result['status']=='queued':result['queue_ahead']=c.execute("SELECT count(*) FROM dev_jobs WHERE status IN ('queued','running') AND created<?",(result['created'],)).fetchone()[0]
            # 正式反映済みかは promotion.json で判定し、画面のボタン状態に使う。
            result['promotion']=read_promotion(self.base,id)
            promotion_status=(result.get('promotion') or {}).get('status')
            result['rejection']=self.rejection(id) if result['status']=='needs_review' else None
            result['outdated']=self._is_outdated(id,result['status'],result.get('stage'),promotion_status)
            result.update(_category_fields(result['status'],result.get('stage'),promotion_status,
                                           bool(result['rejection']),result['outdated']))
            result['next_action']=self.next_action(result)
            # パッチ本文は照会応答へ返さない。大きな本文や秘密を含み得る内容を
            # 状態確認のたびに外部へ流さないための秘匿であり、実体はDBに残る。
            if isinstance(result['request'].get('patches'),dict):result['request']['patches']={n:'[stored candidate edit]' for n in result['request']['patches']}
            return result
    # 今の工程で、GPUの順番を待った秒数。工程の期限には数えない（§99）。
    @staticmethod
    def _gpu_wait(c,id,since):
        total=0;began=None
        for kind,at in c.execute("SELECT kind,created FROM dev_events WHERE job_id=? AND created>=? AND kind IN ('waiting_gpu','gpu_acquired') ORDER BY id",(id,since)):
            if _num(at) is None:continue
            if kind=='waiting_gpu':began=at
            elif began is not None:total+=max(0,at-began);began=None
        return round(total+(max(0,time.time()-began) if began is not None else 0),1)
    @staticmethod
    # 次の行動は自動実行せず、人間／監督側への案内文だけを返す。
    # 特にタイムアウト系は「同じジョブの単純再送」を勧めず、原因確認を促す。
    def next_action(result):
        status=result['status'];error=result.get('error') if isinstance(result.get('error'),str) else '';stage=result.get('stage') if isinstance(result.get('stage'),str) else ''
        if result.get('category')=='integrated':return '統合済みのため対応不要です。候補は破棄可の表示のみで、削除機能はありません。差分と検証結果は履歴として確認できます。'
        if result.get('category')=='recovery_required':return '正式反映が途中で止まっています。今のファイルは、反映の前と後が混ざっている可能性があります。「反映を元に戻す」を押すと、反映する前の内容へ戻します。'
        if result.get('category')=='rejected':return '却下済みの候補です。理由: '+((result.get('rejection') or {}).get('reason') or '記録なし')+('。元のファイルも変わっているため、直す場合は新しいジョブで作り直してください。' if result.get('outdated') else '。直す場合は「候補を継承」で新しいジョブを作ると、この理由がモデルへ渡ります。')
        if result.get('category')=='outdated':return '候補の作成後に元のファイルが変わったため、このままでは正式反映も継承もできません。必要な変更なら、差分を参考に今のファイルに対して新しいジョブを作ってください。不要なら「却下」で理由を残せます。'
        if status=='queued':return 'GPU/development queue: inspect current job or cancel queued job.'
        if status=='running' and result.get('current_model_state')=='model_idle_timeout':return f'モデル応答が{MODEL_IDLE_TIMEOUT_SECONDS}秒間停止。モデルとサーバの状態を確認し、必要ならキャンセル後に手動再試行。'
        if status=='running':return 'Inspect events and last model activity; stage deadlines are enforced.'
        if result.get('failure_kind')=='model_idle_timeout':return f'Ollamaストリームが{MODEL_IDLE_TIMEOUT_SECONDS}秒間無通信。モデルとサーバの状態を確認してから手動再試行。'
        if result.get('failure_kind')=='step_timeout':return '役割別の処理期限を超過。対象ステップと最終モデル活動を確認してから手動再試行。'
        if result.get('failure_kind')=='gpu_wait_timeout':return 'ほかの推論がGPUを使い続け、このジョブの順番が来なかった。その推論が終わってから、手動で再試行。'
        if result.get('failure_kind')=='job_timeout':return 'ジョブ全体の実行時間上限を超過。最終候補とイベントを確認してから手動再試行。'
        if status=='needs_review':return '変更差分タブで差分を確認し、問題なければ「正式反映」ボタンで承認できます（許可ネットワーク直接アクセス、またはadminログイン時）。候補を継承する場合は parent_job_id を指定してください。'
        if '指示書に未解決の点' in error:return '対象の指示書を読んで、どちらに従うかを決めてください。「再試行設定」の「指示書の判断」に、エラーに出ている番号と判断を書くと、続きから作り直せます。読めない指示書は、先に直してください。'
        if 'remote verification' in error.lower():return 'リモート検証が合格していないため候補は未承認。検証タブのリモート結果（段階・保持worktree）を確認し、原因を直してから再試行してください。'
        if status=='interrupted':return 'Inspect candidate/checkpoint; retry with explicit request after restart. No silent resume.'
        if status=='cancelled':return 'Inspect partial diff; submit a fresh bounded job if needed.'
        if 'timeout' in error.lower() or 'budget' in error.lower():return 'Inspect timed-out role and events; use direct mode with supervisor plan/ranges or patch mode rather than repeat the same job.'
        if 'JSON' in error or 'Expecting' in error or 'edit' in error.lower():return 'Inspect failed response/anchor; use explicit range, structured direct mode or supervisor patch.'
        if 'source changed' in error.lower():return 'Re-read live source and submit against the new baseline.'
        return 'Inspect error, verification and partial diff; retry with corrected explicit inputs.'
    # owner_id 指定時は本人条件をSQLのWHEREでLIMIT/OFFSETより前に
    # 効かせる。直近N件を取ってから絞ると、他人の新しいジョブで
    # 本人の古いジョブが一覧から押し出されてしまうため。
    def _promotion_status(self,id):
        return promotion_status(self.base,id)
    def _is_outdated(self,id,status,stage,promotion_status,hashes=None):
        # 反映の途中・記録が壊れた候補は、ファイルが変わっていて当然か判断
        # できないため対象外にする。取り消し済みは元へ戻っているので照合する。
        if _job_category(status,stage,promotion_status)!='awaiting_review' or stage=='auto-promoting' or promotion_status not in (None,'rolled_back'):return False
        return self._candidate_outdated(id,hashes)
    def list(self,limit=30,offset=0,status=None,q=None,owner_id=None,hidden=None):
        # hidden は、対象の資源IDを受けて、一覧に出さない行を決める関数（§86）。
        if type(limit)!=int or type(offset)!=int or not 1<=limit<=100 or offset<0:raise ValueError('Invalid job page')
        if status is not None and status not in ('queued','running','needs_review','failed','cancelled','interrupted',*REVIEW_CATEGORIES):raise ValueError('Invalid job status')
        if owner_id is not None and (not isinstance(owner_id,str) or not owner_id):raise ValueError('Invalid job owner')
        if q is not None and (not isinstance(q,str) or len(q)>200):raise ValueError('Invalid search query')
        # 検索語は空白(全角含む)区切りの複数語AND。分類名(統合済み/
        # 承認待ち/破棄可)は分類後に絞り、他の語と併用できる。
        # 明示statusは分類語より優先せず両方をANDで効かせる。
        tokens=q.replace('\u3000',' ').split() if isinstance(q,str) else []
        if len(tokens)>8:raise ValueError('Invalid search query')
        category_filters=[]
        if status in REVIEW_CATEGORIES:category_filters.append(status)
        for token in tokens:
            if token in CATEGORY_SEARCH and CATEGORY_SEARCH[token] not in category_filters:
                category_filters.append(CATEGORY_SEARCH[token])
        search_tokens=[t for t in tokens if t not in CATEGORY_SEARCH]
        category_filter=bool(category_filters)
        with closing(self.db()) as c:
            # 性能: request 全文 (パッチ本文を含む大容量JSON) を取得して
            # Python で parse せず、表示に要る goal/mode と破損判定だけを
            # SQLite の JSON 関数で抜く。壊れた request・非object・
            # goal/mode 非文字列の劣化表示 (data_corrupt/''/'auto') は維持。
            # 合成計測 (2000件・request 60KB): 183ms→29ms、索引併用で0.8ms。
            sql=("SELECT id,status,stage,created,updated,error,"
                 "CASE WHEN json_valid(request) AND json_type(request)='object' THEN 0 ELSE 1 END AS _corrupt,"
                 "CASE WHEN json_valid(request) AND json_type(request,'$.goal')='text' THEN json_extract(request,'$.goal') ELSE '' END AS goal,"
                 "CASE WHEN json_valid(request) AND json_type(request,'$.mode')='text' THEN json_extract(request,'$.mode') ELSE 'auto' END AS mode"
                 +(",CASE WHEN json_valid(request) AND json_type(request)='object' THEN json_object('workspace',json_extract(request,'$.workspace'),'remote',json_extract(request,'$.remote')) END AS _target" if hidden else "")+
                 " FROM dev_jobs");params=[];clauses=[]
            if owner_id is not None:
                # json_extract は壊れたJSONで例外になるため json_valid で守る
                # (壊れた1件で本人一覧全体が落ちないようにする)。
                clauses.append("json_valid(request) AND json_extract(request,'$.owner_id')=?");params.append(owner_id)
            if status in REVIEW_CATEGORIES or (not status and any(f in REVIEW_CATEGORIES for f in category_filters)):
                clauses.append('status=?');params.append('needs_review')
            elif status:clauses.append('status=?');params.append(status)
            for token in search_tokens:
                # status/modeも対象にし「failed deterministic_patch」等で絞れる。
                # 壊れた request 1件で検索全体を落とさない(json_valid で守る)。
                clauses.append("instr(lower(id||' '||status||' '||coalesce(stage,'')||' '||coalesce(error,'')||' '||coalesce(CASE WHEN json_valid(request) THEN json_extract(request,'$.goal') END,'')||' '||coalesce(CASE WHEN json_valid(request) THEN json_extract(request,'$.mode') END,'')||' '||coalesce(CASE WHEN json_valid(request) THEN json_extract(request,'$.http_request_id') END,'')),lower(?))>0");params.append(token)
            if clauses:sql+=' WHERE '+' AND '.join(clauses)
            # 分類で絞る場合は LIMIT 前に分類する必要があるため全件取得してから切る。
            # 対象は needs_review 等に限られ、件数は運用規模(数百件)で問題ない。
            # 止めた対象を除くときも、除いた後でページに分ける。
            if category_filter or hidden:
                cursor=c.execute(sql+' ORDER BY created DESC',params)
            else:
                cursor=c.execute(sql+' ORDER BY created DESC LIMIT ? OFFSET ?',(*params,limit,offset))
            rows=[];rejected=self._rejected_ids(c);hashes={}
            for r in cursor:
                row=dict(r);target=row.pop('_target',None)
                # 壊れた記録は対象が分からないので、今までどおり出す。
                if hidden and target and hidden(resource_ids_for_job_request(json.loads(target))):continue
                row['data_corrupt']=['request'] if row.pop('_corrupt') else []
                promotion_status=self._promotion_status(row['id']) if row['status']=='needs_review' else None
                row.update(_category_fields(row['status'],row.get('stage'),promotion_status,row['id'] in rejected,
                                            self._is_outdated(row['id'],row['status'],row.get('stage'),promotion_status,hashes)))
                rows.append(row)
                if hidden and not category_filter and len(rows)>=offset+limit:break
            for category in category_filters:
                if category=='disposable':
                    rows=[row for row in rows if row['disposable']]
                else:
                    rows=[row for row in rows if row['category']==category]
            if category_filter or hidden:rows=rows[offset:offset+limit]
            return rows
    def events(self,id,after=0,limit=200):
        self.get(id);return self.events_store.page(id,after,limit)
    def raw_request(self,id):
        with closing(self.db()) as c:
            row=c.execute('SELECT request FROM dev_jobs WHERE id=?',(id,)).fetchone()
        if not row:raise KeyError('Unknown job')
        # 実行系は劣化させない。壊れた request でジョブを再開・再試行
        # すると意図しない対象を触り得るため、明示エラーで止める。
        request=_loads_dict(row[0])
        if request is None:raise ValueError('Stored job request is corrupt; refusing to execute from it')
        return request
