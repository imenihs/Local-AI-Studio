# 役割から担当モデルを選ぶ対応表と、モデル出力の厳密な解析。
# モデルが提示したコマンド等をここで実行することは決してない。
"""Role selection and strict parsing; never executes model-provided commands."""
import json
ROLES={'general':'qwen','planning':'qwen','code':'mellum','design':'gemma','review':'gemma','test_design':'gemma'}

# 未知の役割や未設定モデルは黙って代替せず、エラーにして設定不備に気づけるようにする。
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
