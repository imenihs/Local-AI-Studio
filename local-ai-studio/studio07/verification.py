"""Non-executing checks. No generated code is imported here."""
import ast, json
from pathlib import Path

def verify_text(name, text):
    ext=Path(name).suffix.lower()
    try:
        if ext=='.py': ast.parse(text,filename=name)
        elif ext=='.json': json.loads(text)
        else: return {'file':name,'status':'unavailable','check':'syntax','detail':'Use the actual IDE toolchain; not executed'}
    except (SyntaxError,ValueError) as e:
        return {'file':name,'status':'fail','check':'syntax','detail':str(e)}
    return {'file':name,'status':'pass','check':'syntax','detail':'Syntax only; no functional test performed'}

def verify_candidate(root,files):
    checks=[verify_text(name,(root/name).read_text(encoding='utf-8')) for name in files]
    return {'status':'fail' if any(c['status']=='fail' for c in checks) else 'partial','checks':checks,'functional_tests':'not_run'}
