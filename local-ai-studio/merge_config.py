"""Merge an existing v0.6.x configuration into this release's defaults."""
import argparse,json
from pathlib import Path

def merge(default,old):
    if isinstance(default,dict) and isinstance(old,dict):
        out=dict(default)
        for k,v in old.items():out[k]=merge(default[k],v) if k in default else v
        return out
    return old

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('backup',type=Path);a=p.parse_args();dst=Path(__file__).resolve().with_name('config.json');old=json.loads(a.backup.read_text(encoding='utf-8-sig'));new=json.loads(dst.read_text(encoding='utf-8-sig'));out=merge(new,old)
    if not isinstance(out,dict) or not isinstance(out.get('models'),dict) or not all(isinstance(v,str) for v in out['models'].values()):raise ValueError('Expected compatible config with string-valued models')
    temp=dst.with_suffix('.json.tmp');temp.write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');temp.replace(dst);print('Merged existing settings; review development flags before enabling.')
if __name__=='__main__':main()
