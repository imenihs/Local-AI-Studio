# 役割から担当モデルを選ぶ対応表と、モデル出力の厳密な解析。
# モデルが提示したコマンド等をここで実行することは決してない。
"""Role selection and strict parsing; never executes model-provided commands."""
import json
import time
ROLES={'general':'qwen','planning':'qwen','code':'mellum','design':'gemma','review':'gemma','test_design':'gemma'}

# 未知の役割や未設定モデルは黙って代替せず、エラーにして設定不備に気づけるようにする。
def validate_override(config,model=None,thinking=None,role=None):
    """model/thinking上書きを検証する。未知モデルは代替せず明示エラー。

    modelは設定済みエイリアス（config['models']）のみ。thinkingはboolのみで、
    thinking非対応モデル（thinking_models外）へのTrue指定は明示エラー。
    戻り値は (解決済みモデル or None, thinking or None)。
    """
    if model is not None and (not isinstance(model,str) or model not in config.get('models',{})):
        raise ValueError('Unknown model override: '+repr(model)+' (allowed: '+','.join(sorted(config.get('models',{})))+')')
    if thinking is not None and not isinstance(thinking,bool):
        raise ValueError('thinking must be true or false')
    resolved=model
    if resolved is None and role is not None:
        resolved=model_for(role,config)
    if thinking is True and resolved is not None and resolved not in config.get('thinking_models',['qwen','gemma']):
        raise ValueError('Model '+resolved+' does not support thinking; specify thinking=false or a thinking-capable model')
    return model,thinking

def model_for(role,config):
    alias=config.get('delegation_roles',{}).get(role,ROLES.get(role))
    if role not in ROLES or alias not in ('qwen','gemma','mellum') or alias not in config['models']:
        raise ValueError('Unknown or unavailable local role')
    return alias

# コードフェンス付きJSONだけを許容して剥がし、オブジェクト以外（配列・数値等）は拒否する。
def parse_object(text):
    text=text.strip()
    if text.startswith('```') and text.endswith('```') and '\n' in text:
        text=text.split('\n',1)[1].rsplit('```',1)[0].strip()
    obj=json.loads(text)
    if not isinstance(obj,dict):raise ValueError('Expected JSON object')
    return obj

# 編集は「旧文字列がちょうど1回だけ一致する」場合にのみ適用する。曖昧な置換で誤爆しないため。
# 件数と新規テキスト量にも上限を掛け、暴走した出力をそのまま書き込ませない。
def apply_edits(text,edits,max_edits=12,max_new=24000):
    if not isinstance(edits,list) or not 1<=len(edits)<=max_edits:raise ValueError(f'Expected 1–{max_edits} exact edits')
    for edit in edits:
        if not isinstance(edit,dict) or set(edit)!= {'old','new'}:raise ValueError('Invalid edit fields')
        old,new=edit['old'],edit['new']
        if not isinstance(old,str) or not isinstance(new,str) or not old or text.count(old)!=1:raise ValueError('Edit anchor must match exactly once')
        if len(new)>max_new:raise ValueError('Edit too large')
        text=text.replace(old,new,1)
    return text

# 委任（delegate_*）失敗の原因分類。deadline超過・モデル無通信・生成上限・
# 空応答・上流切断を区別し、呼び出し側が次の一手（短縮/thinking=false/
# 開発ジョブ化）を選べる文言にする。
#
# 部分結果保持（担当Z）: complete() はバッファ方式のため、従来は deadline
# 取消や上流失敗で生成途中の回答が丸ごと消えていた。呼び出し側が作る
# partial_sink（下記 dict）を engine.checked まで通し、content フレームが
# 届くたびに上限付きで追記する。取消はタスク終了後に sink を読む形になる
# （asyncio 単一スレッドで、wait_for が例外を返す時点で書込み側は停止済み）。
# thinking は回答ではないため含めない。再試行時は試行開始時にリセットし、
# 旧試行と新試行の本文が混ざらないようにする。
PARTIAL_ANSWER_MAX_CHARS = 65536

class DelegateFailure(ValueError):
    """delegate 失敗。文言に加え原因コードと部分回答を構造化して運ぶ。

    MCP 入口は str(e) を秘匿処理後 2000 字で切るため、部分回答を文言へ
    埋めると大半が切り捨てられる。属性として分け、入口で partial_answer
    フィールドへそのまま（秘匿処理・上限付きで）載せる。
    """
    def __init__(self, message, code, partial_answer='', partial_truncated=False):
        super().__init__(message)
        self.code = code
        self.partial_answer = partial_answer
        self.partial_truncated = bool(partial_truncated)

def new_partial_sink():
    return {'parts': [], 'chars': 0, 'truncated': False}

def reset_partial_answer(sink):
    if sink is not None:
        sink['parts'].clear(); sink['chars'] = 0; sink['truncated'] = False

def record_partial_answer(sink, text):
    if sink is None or not isinstance(text, str) or not text:
        return
    room = PARTIAL_ANSWER_MAX_CHARS - sink['chars']
    if room <= 0:
        sink['truncated'] = True; return
    if len(text) > room:
        text = text[:room]; sink['truncated'] = True
    sink['parts'].append(text); sink['chars'] += len(text)

def partial_answer_of(sink):
    if sink is None:
        return '', False
    return ''.join(sink['parts']), bool(sink['truncated'])

# phase遷移履歴（§34）。現在値だけでは「どこで長く止まったか」が
# 後から辿れないため、遷移先と時刻を上限付きで積む。同一phaseの
# 反復では増やさない。thinking本文は保存せず文字数だけを進展とする。
PHASE_HISTORY_MAX = 50

def record_phase(sink, name):
    if sink is None or sink.get('phase') == name:
        return
    now = time.time()
    sink['phase'] = name
    sink['phase_since'] = now
    history = sink.setdefault('phase_history', [])
    history.append({'phase': name, 'at': now})
    del history[:-PHASE_HISTORY_MAX]

def record_thinking(sink, chars):
    if sink is None:
        return
    if isinstance(chars, int) and chars > 0:
        sink['thinking_chars'] = sink.get('thinking_chars', 0) + chars
    record_phase(sink, 'thinking')

def progress_summary(sink, partial_chars=0, elapsed_seconds=0.0):
    """思考量と予算残量を並べた進捗要約（§35）。

    待つべきかの自動判定はせず、回収側が判断できる材料だけを出す。
    budget_seconds は現試行の上限で、延長は確定した時点から含む。
    資源待ちは budget_counted_seconds に数えない（§29）。
    """
    sink = sink or {}
    limit = float(sink.get('budget_limit_seconds') or 0.0)
    counted = float(sink.get('budget_counted_seconds') or 0.0)
    thinking = int(sink.get('thinking_chars') or 0)
    elapsed = float(elapsed_seconds or 0.0)
    return {
        'phase': sink.get('phase'),
        'thinking_chars': thinking,
        'partial_chars': int(partial_chars or 0),
        'elapsed_seconds': round(elapsed, 3),
        'budget_seconds': round(limit, 3),
        'budget_counted_seconds': round(counted, 3),
        'budget_remaining_seconds': round(max(limit - counted, 0.0), 3),
        'budget_used_percent': (round(counted / limit * 100, 1)
                                if limit > 0 else None),
        'budget_extended': bool(sink.get('budget_extended')),
        'budget_extension_reason': sink.get(
            'budget_extension_reason'),
        'thinking_chars_per_minute': (round(thinking / elapsed * 60, 1)
                                      if elapsed >= 1.0 else None),
    }

def classify_delegate_failure(error):
    """例外から (原因コード, 再試行案内) を返す。未知は model_error。"""
    text=str(error);low=text.lower();name=type(error).__name__
    if name=='ModelIdleTimeout' or 'idle timeout' in low:
        return ('model_idle','モデルから一定時間応答がありませんでした。GPU/モデル読込状態を確認し、短いプロンプトで再試行してください。')
    if 'generation/context limit' in low or 'retry exhausted' in low:
        return ('output_limit','生成/文脈上限に達しました。プロンプトを短縮・分割するか、回答量を絞って再試行してください。')
    if 'empty response' in low:
        return ('empty_response','空応答でした。依頼を具体化して再試行してください。')
    if 'upstream stream ended' in low or 'abnormal finish' in low:
        return ('upstream_ended','上流ストリームが異常終了しました。少し待って再試行し、繰り返す場合はモデル状態を確認してください。')
    return ('model_error','モデル呼び出しが失敗しました。プロンプトを短縮して再試行し、繰り返す場合は有界な開発ジョブ（submit_development_job）を使ってください。')

def delegate_failure_message(role,model,thinking,deadline_seconds,prompt_chars,elapsed_seconds,error=None,partial_chars=0):
    """deadline超過（error=None）とその他失敗を、記録可能な1行文言にする。

    役割・モデル・thinking・期限・経過・プロンプト長を含め、後から
    「長すぎたのか/thinkingが重かったのか」を切り分けられるようにする。
    """
    if error is None:
        code='deadline_exceeded';head='Specialist deadline exceeded'
        guidance='期限内に完了しませんでした。プロンプトを短縮・分割するか、有界な開発ジョブ（submit_development_job）を使ってください。'
    else:
        code,guidance=classify_delegate_failure(error)
        head='Specialist failed ('+code+')'
    hints=[]
    if thinking is not False:
        hints.append('thinking=falseで再試行すると速くなる場合があります。')
    if isinstance(prompt_chars,int) and prompt_chars>8000:
        hints.append('プロンプトが長い（8000字超）ため、分割・短縮が有効です。')
    return (head+': role='+str(role)+' model='+str(model)
            +' thinking='+('default' if thinking is None else str(thinking).lower())
            +' deadline_seconds='+str(deadline_seconds)
            +' elapsed_seconds='+format(float(elapsed_seconds),'.1f')
            +' prompt_chars='+str(prompt_chars)
            +' partial_answer_retained='+('true' if partial_chars else 'false')
            +' partial_chars='+str(int(partial_chars or 0))+'. '+guidance
            +(' partial_answerに途中までの回答を保持しています。' if partial_chars else '')
            +(' '+' '.join(hints) if hints else ''))
