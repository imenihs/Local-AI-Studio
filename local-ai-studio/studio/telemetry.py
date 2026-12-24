# 開発ジョブの実行イベントをSQLiteへ有界に記録するモジュール。
# モデル本文の記録は設定で明示的に有効化した場合のみで、保存前に秘匿情報を伏せる。
# 伏せ字は完全な秘密検出ではないため、本文記録を監査用途の安全保証とはみなさない。
"""Bounded, authenticated development telemetry. Not an audit-grade secret detector."""
import contextvars, json, os, re, time
from contextlib import closing

current = contextvars.ContextVar('development_trace', default=None)

_SECRET = re.compile(r'(?i)(?:bearer\s+[a-z0-9._~+/=-]{8,}|\b(?:sk-[a-z0-9_-]{8,}|gh[pousr]_[a-z0-9_]{8,}|github_pat_[a-z0-9_]{8,})\b|(?:api[_ -]?key|password|secret|access[_ -]?token|authorization)\s*["\']?\s*[:=]\s*["\']?[^\s,;"\'\}\]]{4,})')

# 既知の秘密値の完全一致置換に加え、Bearer・APIキー・秘密鍵ブロック等の定型パターンを伏せる。
# 短すぎる秘密値は通常の文章まで壊すため置換対象から外す。
def redact(value, secrets=()):
    text = str(value)
    for key in secrets:
        if isinstance(key, str) and len(key) >= 6:
            text = text.replace(key, '[REDACTED]')
    text = re.sub(r'-----BEGIN [^-\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-\n]*PRIVATE KEY-----|$)', '[REDACTED PRIVATE KEY]', text)
    return _SECRET.sub('[REDACTED]', text)

# イベント保存先。1ジョブあたり・全体の件数上限で古い記録を間引き、DB肥大を防ぐ。
class Events:
    def __init__(self, db, config, base):
        self.db, self.config, self.base = db, config, base
        with closing(db()) as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS dev_events(id INTEGER PRIMARY KEY AUTOINCREMENT,job_id TEXT NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS dev_events_job ON dev_events(job_id,id);
                CREATE TABLE IF NOT EXISTS dev_ide_diagnostics(id INTEGER PRIMARY KEY AUTOINCREMENT,payload TEXT NOT NULL,created REAL NOT NULL);''')
            c.commit()
    # 環境変数とapi-key.txtから実在する秘密値を集めて伏せる。読めない場合はパターン伏せのみで続行する。
    def clean(self, value):
        secrets = [v for k,v in os.environ.items() if re.search(r'KEY|TOKEN|SECRET|PASSWORD|AUTH', k, re.I)]
        try: secrets.append((self.base/'api-key.txt').read_text(encoding='utf-8').strip())
        except (OSError,ValueError): pass  # バイナリ混入でも伏せ字処理は続ける
        return redact(value, secrets)
    # 本文記録が無効なら文字数だけを残し、内容そのものは保存しない（既定で漏らさない）。
    # 有効時も伏せ字後に上限で切り、切り捨て有無をメタデータとして残す。
    def text(self, value, cap=12000):
        development=self.config.get('development',{}) if isinstance(self.config,dict) else {}
        if not isinstance(development,dict) or not development.get('log_model_text',False):
            return {'text': None, 'capture':'disabled', 'chars':len(str(value))}
        return {'text':self.clean(value)[:cap], 'capture':'bounded_redacted', 'chars':len(str(value)), 'truncated':len(str(value))>cap}
    # 呼び出し側の上限漏れに備えた最終防衛として、イベント全体のバイト数にも上限を掛ける。
    def add(self, job_id, kind, **payload):
        data=json.dumps(payload,ensure_ascii=False)
        # All body fields are bounded by the caller; reject accidentally huge payloads.
        if len(data.encode('utf-8'))>64000:
            # Keep execution metadata even if captured text exceeds the byte budget.
            for name in ('thinking','answer','plan','acceptance'):
                value=payload.get(name)
                if isinstance(value,dict) and isinstance(value.get('text'),str):
                    value['text']=value['text'][:3000];value['truncated']=True
            if isinstance(payload.get('text'),str):payload['text']=payload['text'][:3000];payload['truncated']=True
            data=json.dumps(payload,ensure_ascii=False)
            if len(data.encode('utf-8'))>64000:data=json.dumps({'truncated':True,'reason':'event size limit'})
        with closing(self.db()) as c:
            c.execute('INSERT INTO dev_events(job_id,kind,payload,created) VALUES (?,?,?,?)',(job_id,kind,data,time.time()))
            c.execute('DELETE FROM dev_events WHERE job_id=? AND id NOT IN (SELECT id FROM dev_events WHERE job_id=? ORDER BY id DESC LIMIT 1000)',(job_id,job_id))
            c.execute('DELETE FROM dev_events WHERE id <= (SELECT id FROM dev_events ORDER BY id DESC LIMIT 1 OFFSET 20000)')
            c.commit()
    # ページング引数は型まで厳密に検証し、boolや浮動小数点の混入を許さない。
    def page(self, job_id, after=0, limit=200):
        if type(after)!=int or type(limit)!=int or after<0 or not 1<=limit<=200:raise ValueError('Invalid event page')
        with closing(self.db()) as c:
            bounds=c.execute('SELECT min(id),max(id) FROM dev_events WHERE job_id=?',(job_id,)).fetchone()
            rows=c.execute('SELECT * FROM dev_events WHERE job_id=? AND id>? ORDER BY id LIMIT ?',(job_id,after,limit+1)).fetchall()
        # 壊れた payload 1件でイベント照会全体を落とさず、破損を明示する。
        def payload_of(raw):
            try:value=json.loads(raw)
            except ValueError:return {'corrupt':True}
            return value if isinstance(value,dict) else {'corrupt':True}
        events=[{'id':r['id'],'kind':r['kind'],'created':r['created'],'payload':payload_of(r['payload'])} for r in rows[:limit]]
        return {'events':events,'next_after':events[-1]['id'] if events else after,'has_more':len(rows)>limit,'oldest_id':bounds[0],'latest_id':bounds[1]}
    # 1種類のイベントだけを、新しい順に返す（§96）。壊れた記録も、消さずに明示する。
    def recent(self, job_id, kind, limit):
        with closing(self.db()) as c:
            rows=c.execute('SELECT payload,created FROM dev_events WHERE job_id=? AND kind=? ORDER BY id DESC LIMIT ?',(job_id,kind,limit)).fetchall()
        found=[]
        for r in rows:
            try:value=json.loads(r['payload'])
            except ValueError:value=None
            found.append({**(value if isinstance(value,dict) else {'corrupt':True}),'at':r['created']})
        return found
    # IDE診断はメタデータ専用で件数も小さく保つ。本文・引数・認証情報はここに入れない。
    def ide(self, **payload):
        # Metadata only; never record IDE prompt, source, arguments or auth.
        with closing(self.db()) as c:
            c.execute('INSERT INTO dev_ide_diagnostics(payload,created) VALUES (?,?)',(json.dumps(payload,ensure_ascii=False),time.time()))
            c.execute('DELETE FROM dev_ide_diagnostics WHERE id <= (SELECT id FROM dev_ide_diagnostics ORDER BY id DESC LIMIT 1 OFFSET 200)');c.commit()
    def ide_history(self):
        with closing(self.db()) as c:
            rows=[]
            for r in c.execute('SELECT payload,created FROM dev_ide_diagnostics ORDER BY id DESC LIMIT 100'):
                try:value=json.loads(r[0])
                except ValueError:value=None
                rows.append({'created':r[1],**(value if isinstance(value,dict) else {'corrupt':True})})
            return rows

# 1回のモデル実行分の思考・回答・速度を集約し、定期的にスナップショットとして記録する。
# 保持する本文は上限で切り、文字数は別に数えることで切り捨て後も実量が分かる。
class Trace:
    def __init__(self, events, job_id, role, structured=False, clock=None):
        self.clock=clock
        self.events,self.job_id,self.role,self.structured=events,job_id,role,structured
        self.started=time.monotonic();self.last_flush=0.;self.last_activity=None;self.model=None;self.attempt=0
        self.thinking='';self.answer='';self.thinking_chars=0;self.answer_chars=0;self.plan=None;self.generation_estimate=0;self.first_output=None;self.first_output_kind=None;self.model_started=None
        # 本人だけに見せる文（ローカルルール）。作業の記録は admin にも見えるため伏せる（§92）。
        self.private=()
    def emit(self, kind, **payload):self.events.add(self.job_id,kind,role=self.role,model=self.model,attempt=self.attempt,**payload)
    # GPUの順番待ちの始まりと終わり。工程の期限は、この間を数えない（§99）。
    def gpu_wait_started(self):
        if self.clock:self.clock.wait_started()
        self.emit('waiting_gpu')
    def gpu_wait_finished(self):
        if self.clock:self.clock.wait_finished()
        self.emit('gpu_acquired')
    def model_start(self, alias, tag, messages, supports_thinking):
        self.model=tag;self.model_started=time.monotonic();self.supports_thinking=supports_thinking
        self.emit('model_input',alias=alias,supports_thinking=supports_thinking,**self.events.text(json.dumps(messages,ensure_ascii=False)))
    def set_plan(self, plan, attempt):
        if attempt!=self.attempt:self.flush(True)
        self.attempt=attempt;self.plan=plan;self.thinking=self.answer='';self.thinking_chars=self.answer_chars=0;self.last_flush=0.;self.generation_estimate=0;self.first_output=None;self.first_output_kind=None;self.model_started=time.monotonic();self.last_activity=None
        self.emit('context_plan',input_estimate=plan['input_estimate'],context=plan['options']['num_ctx'],limit=plan['ceiling'],generation_budget=plan['options']['num_predict'],thinking=plan['think'],estimate=True)
    # ストリームの各フレームから初回出力時刻と生成量の推定を更新する。推定は実測トークン数ではない。
    def frame(self, data):
        self.last_activity=time.time();msg=data.get('message') or {}
        if self.first_output is None:
            has_thinking=isinstance(msg.get('thinking'),str) and bool(msg.get('thinking'))
            has_content=isinstance(msg.get('content'),str) and bool(msg.get('content'))
            if has_thinking or has_content:self.first_output=time.monotonic();self.first_output_kind='both' if has_thinking and has_content else 'thinking' if has_thinking else 'content'
        for attr in ('thinking','answer'):
            val=msg.get('thinking' if attr=='thinking' else 'content') or ''
            if isinstance(val,str):
                if val:
                    
                    self.generation_estimate+=sum(1.0 if ord(ch)>127 else .38 for ch in val)
                setattr(self,attr+'_chars',getattr(self,attr+'_chars')+len(val))
                setattr(self,attr,(getattr(self,attr)+val)[:12000])
        if data.get('done'):
            self.flush(True)
            def rate(count,duration):
                return round(data[count]*1e9/data[duration],2) if isinstance(data.get(count),(int,float)) and isinstance(data.get(duration),(int,float)) and data[duration]>0 else None
            self.emit('model_metrics',prompt_tokens=data.get('prompt_eval_count'),generation_tokens=data.get('eval_count'),prompt_tps=rate('prompt_eval_count','prompt_eval_duration'),generation_tps=rate('eval_count','eval_duration'),finish_reason=data.get('done_reason'),load_seconds=data['load_duration']/1e9 if isinstance(data.get('load_duration'),(int,float)) else None,measured=True)
        elif time.monotonic()-self.last_flush>=1:self.flush(False)
    def flush(self, final=False):
        # Cumulative bounded snapshots, not raw fragments. Hide a suffix during streaming
        # to reduce leakage of credentials split across model chunks. Not foolproof.
        self.last_flush=time.monotonic()
        def view(body, count):
            clipped=body if final else body[:-128] if len(body)>128 else ''
            for text in self.private:clipped=clipped.replace(text,'（ローカルルール）')
            return {**self.events.text(clipped),'chars':count,'truncated':count>len(clipped)}
        now=time.monotonic();elapsed_generation=now-self.first_output if self.first_output is not None else 0
        no_output_seconds=round(now-(self.model_started or self.started),2) if self.first_output is None else None
        first_output_seconds=round(self.first_output-(self.model_started or self.started),2) if self.first_output is not None else None
        self.emit('model_output',generation_estimate=round(self.generation_estimate),generation_tps_estimate=round(self.generation_estimate/elapsed_generation,2) if elapsed_generation>=1 else None,thinking=view(self.thinking,self.thinking_chars),answer=view(self.answer,self.answer_chars),thinking_available=bool(self.thinking_chars),first_output_seconds=first_output_seconds,first_output_kind=self.first_output_kind,no_output_seconds=no_output_seconds,elapsed=round(now-self.started,2),last_model_activity=self.last_activity,final=final)
