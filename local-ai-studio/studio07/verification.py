"""Non-executing checks. No generated code is imported here."""
import ast, json, tomllib
import xml.etree.ElementTree as ElementTree
from pathlib import Path

def verify_text(name, text):
    ext=Path(name).suffix.lower()
    try:
        if ext=='.py': ast.parse(text,filename=name)
        elif ext=='.json': json.loads(text)
        elif ext=='.toml': tomllib.loads(text)
        elif ext in ('.xml','.svg'): ElementTree.fromstring(text)
        else: return {'file':name,'status':'unavailable','check':'syntax','detail':'No non-executing parser for this language; use a fixed test profile (e.g. php -l) or the project toolchain'}
    except (SyntaxError,ValueError,ElementTree.ParseError) as e:
        return {'file':name,'status':'fail','check':'syntax','detail':str(e)}
    return {'file':name,'status':'pass','check':'syntax','detail':'Syntax only; no functional test performed'}

def verify_candidate(root,files):
    checks=[verify_text(name,(root/name).read_text(encoding='utf-8')) for name in files]
    return {'status':'fail' if any(c['status']=='fail' for c in checks) else 'partial','checks':checks,'functional_tests':'not_run'}
