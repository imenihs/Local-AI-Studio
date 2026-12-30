# IDE（Continue等）とのプロトコル正規化と、コンテキスト消費量の見積もり。
# FastAPIに依存させず、メッセージ変換と費用計算だけを切り出した層。
"""IDE protocol normalization and context cost, independent of FastAPI."""
import re,json
from .textutil import estimate
# 直近のユーザー発言を取り出す。ツール結果や画像のみの発言は対象にしない。
def ide_latest(messages):
    return next((m['content'] for m in reversed(messages) if m['role']=='user' and isinstance(m.get('content'),str)), '')

def ide_cost(value):
    # Count actual text, not JSON escape sequences (source code contains many newlines).
    # Approximation only; reserve template overhead in context_cost.
    if value is None:return 0
    if isinstance(value,str):return estimate(value)
    if isinstance(value,list):return 2+sum(ide_cost(v)+1 for v in value)
    if isinstance(value,dict):return 2+sum(estimate(str(k))+ide_cost(v)+2 for k,v in value.items())
    return estimate(str(value))

# メッセージ・ツール定義・スキーマ・画像を分けて数え、予算不足時の内訳表示に使える形にする。
# 画像は固定費として見積もる。モデルごとの実寸は engine_inference が vision_input で数え直す。
def context_cost(messages,tools=None,format_schema=None):
    return {'messages':sum(ide_cost({k:v for k,v in m.items() if k!='images'})+12 for m in messages)+32,
            'tools':ide_cost(tools) if tools else 0,'schema':ide_cost(format_schema),
            'images':sum(2048*len(m.get('images',[])) for m in messages)}

# OpenAI形式のツール呼び出しをOllamaネイティブ形式へ変換する。
# 呼び出しと結果の対応が崩れた履歴は、推測で直さずエラーにして早期に気づけるようにする。
def native_ide_messages(messages):
    native=[];names={};pending=set()
    for message in messages:
        m=dict(message)
        if m.get('role')!='tool' and pending:raise ValueError('Missing tool results before next message')
        if m.get('tool_calls'):
            # ツール呼び出しはassistantの発言だけ。形が崩れた履歴はKeyError等の生例外でなく
            # 理由の分かるValueErrorにして、IDE側へ400として返せるようにする。
            if m.get('role')!='assistant':raise ValueError('tool_calls are only allowed on assistant messages')
            if not isinstance(m['tool_calls'],list):raise ValueError('tool_calls must be a list')
            converted=[]
            for call in m['tool_calls']:
                f=call.get('function') if isinstance(call,dict) else None
                if not isinstance(f,dict) or not isinstance(f.get('name'),str) or not f['name']:raise ValueError('Invalid tool call: function.name is required')
                args=f.get('arguments',{});cid=call.get('id')
                if isinstance(args,str):
                    try:args=json.loads(args) if args.strip() else {}
                    except ValueError:raise ValueError('Invalid tool call arguments: not valid JSON')
                if not isinstance(args,dict) or not cid or cid in names:raise ValueError('Invalid or duplicate tool call')
                names[cid]=f['name'];pending.add(cid);converted.append({'function':{'name':f['name'],'arguments':args}})
            m['tool_calls']=converted;m['content']=m.get('content') or ''
        # ツール結果は未回答の呼び出しIDと一致する場合のみ受け付け、重複・未知IDを拒否する。
        if m.get('role')=='tool':
            cid=m.pop('tool_call_id',None)
            if cid not in pending:raise ValueError('Unknown or duplicate tool_call_id')
            pending.remove(cid);m['tool_name']=names[cid]
        native.append(m)
    if pending:raise ValueError('Missing tool results')
    return native

# 過去の読み取り系ツール結果だけを省略マーカーへ置き換え、コンテキストを空ける。
# 最新ラウンド・書き込み・エラー出力は判断材料なので残し、要約による改変もしない。
def compact_ide_results(messages):
    # Only completed historical read-only tool results, never the latest tool round.
    # Keep every call and matching result in place. Do not summarize code or invent facts.
    # Preserve errors, write/terminal outputs, user requests and all assistant messages.
    names={};rounds=[];active=None
    for i,m in enumerate(messages):
        if m.get('tool_calls'):
            active=[];rounds.append(active)
            for c in m['tool_calls']:
                if isinstance(c,dict):names[c.get('id')]=c.get('function') or {}
        elif m.get('role')=='tool' and active is not None:active.append(i)
        else:active=None  # 通常発言を挟んだ後のツール結果は前のラウンドに属さない
    # 実Continueの読み取り系ツール名(file_glob_search/ls/view_diff等)も含める。
    # 書き込み・実行系(create_new_file/run_terminal_command/edit_existing_file等)は入れない。
    allowed={'read_file','read_currently_open_file','read_file_range','view_file','grep_search','file_search','search_files','search_code','glob_search','file_glob_search','list_dir','list_files','ls','view_diff','fetch_url_content','read_skill','search_web'}
    for group in rounds[:-1]:
        for i in group:
            m=messages[i];f=names.get(m.get('tool_call_id'),{});text=m.get('content','')
            if f.get('name') not in allowed or not isinstance(text,str) or len(text)<1200:continue
            # 日本語の後に\bは効かない(エラーが発生…)ため、英語だけ単語境界を付ける。
            if re.search(r'(?im)^\s*(?:(?:error|exception|failed)\b|エラー|失敗)',text):continue
            marker='[Local AI Studio: 過去の読み取り結果を容量確保のため省略。内容は要約・改変していない。必要なら同じツールで再取得し、最新の内容を確認すること。元の文字数: '+str(len(text))+']'
            messages[i]={**m,'content':marker}
            yield i
