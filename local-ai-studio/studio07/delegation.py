"""Role selection and strict parsing; never executes model-provided commands."""
import json
ROLES={'general':'qwen','planning':'qwen','code':'mellum','design':'gemma','review':'gemma','test_design':'gemma'}

def model_for(role,config):
    alias=config.get('delegation_roles',{}).get(role,ROLES.get(role))
    if role not in ROLES or alias not in ('qwen','gemma','mellum') or alias not in config['models']:
        raise ValueError('Unknown or unavailable local role')
    return alias

def parse_object(text):
    text=text.strip()
    if text.startswith('```') and text.endswith('```') and '\n' in text:
        text=text.split('\n',1)[1].rsplit('```',1)[0].strip()
    obj=json.loads(text)
    if not isinstance(obj,dict):raise ValueError('Expected JSON object')
    return obj

def apply_edits(text,edits,max_edits=12,max_new=24000):
    if not isinstance(edits,list) or not 1<=len(edits)<=max_edits:raise ValueError(f'Expected 1–{max_edits} exact edits')
    for edit in edits:
        if not isinstance(edit,dict) or set(edit)!= {'old','new'}:raise ValueError('Invalid edit fields')
        old,new=edit['old'],edit['new']
        if not isinstance(old,str) or not isinstance(new,str) or not old or text.count(old)!=1:raise ValueError('Edit anchor must match exactly once')
        if len(new)>max_new:raise ValueError('Edit too large')
        text=text.replace(old,new,1)
    return text
