# 生成コードを実行せずに構文だけを検証する層。候補コードをimportすることは決してない。
"""Non-executing checks. No generated code is imported here."""
import ast, json, tomllib
import xml.etree.ElementTree as ElementTree
from pathlib import Path

# 構文という概念が無い文書・プレーンテキスト系。チェック不要 (not_applicable) であり、
# 「実施して合格」でも「未実施」でもない。未実施を成功扱いしない原則とは別区分で明示する。
# .bat/.ps1/.sh 等のスクリプトは実行可能コードなのでここには含めず、パーサが無い間は
# unavailable (未検証) のままにする。
NOT_APPLICABLE_EXTS={'.md','.rst','.txt','.csv'}

# 拡張子ごとに標準パーサで解析する。パーサの無い言語は「未検証」として正直に返し、
# 合格と偽らない。機能の正しさはここでは保証しない。
def verify_text(name, text):
    ext=Path(name).suffix.lower()
    if ext in NOT_APPLICABLE_EXTS:
        return {'file':name,'status':'not_applicable','check':'syntax','detail':'Document/text file: no syntax check applies (not a pass; content not verified)'}
    try:
        # 先頭のBOMは Python が受け付けるので、構文エラーにしない。
        if ext=='.py': ast.parse(text.removeprefix('\ufeff'),filename=name)
        elif ext=='.json': json.loads(text)
        elif ext=='.toml': tomllib.loads(text)
        elif ext in ('.xml','.svg'): ElementTree.fromstring(text)
        else: return {'file':name,'status':'unavailable','check':'syntax','detail':'No non-executing parser for this language; use a fixed test profile (e.g. php -l) or the project toolchain'}
    except (SyntaxError,ValueError,ElementTree.ParseError) as e:
        return {'file':name,'status':'fail','check':'syntax','detail':str(e)}
    return {'file':name,'status':'pass','check':'syntax','detail':'Syntax only; no functional test performed'}

# 1件でも構文エラーがあれば全体をfailとし、それ以外はpartial（機能テスト未実施）と明示する。
def verify_candidate(root,files):
    checks=[verify_text(name,(root/name).read_text(encoding='utf-8')) for name in files]
    return {'status':'fail' if any(c['status']=='fail' for c in checks) else 'partial','checks':checks,'functional_tests':'not_run'}
