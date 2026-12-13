# 役割: 開発ジョブ/ワークフローをIDEなしで投入・確認・取消・再試行するCLI。
# 正式反映(承認・promote)はここでは行わない。それはrelease_guardのローカル承認に限る。
"""Submit, inspect, recover and chain development jobs without Continue."""
import argparse,json,os,sys,time,urllib.request,urllib.error
from pathlib import Path

# サブコマンド定義。投入系(submit/workflow/retry)と参照系(status/diff/events等)を分ける。
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--url',default=os.getenv('LOCALAI_URL','http://127.0.0.1:8765'));sub=p.add_subparsers(dest='action',required=True)
    s=sub.add_parser('submit');s.add_argument('goal');s.add_argument('files',nargs='*');s.add_argument('--new-file',action='append',default=[]);s.add_argument('--workspace',default='self');s.add_argument('--wait',action='store_true')
    s=sub.add_parser('submit-json');s.add_argument('request',type=Path);s.add_argument('--wait',action='store_true')
    s=sub.add_parser('workflow');s.add_argument('request',type=Path);s.add_argument('--wait',action='store_true')
    for name in ('status','cancel','workflow-status','workflow-resume','workflow-cancel'):sub.add_parser(name).add_argument('id')
    s=sub.add_parser('retry');s.add_argument('id');s.add_argument('--overrides',type=Path);s.add_argument('--wait',action='store_true')
    s=sub.add_parser('events');s.add_argument('id');s.add_argument('--after',type=int,default=0)
    s=sub.add_parser('diff');s.add_argument('id');s.add_argument('--offset',type=int,default=0)
    sub.add_parser('list');sub.add_parser('health');sub.add_parser('workflow-list')
    # APIキーは環境変数か同階層のapi-key.txtから読む。引数には載せない。
    a=p.parse_args();key=os.getenv('LOCALAI_API_KEY') or Path(__file__).with_name('api-key.txt').read_text().strip()
    # Studioの開発APIへの共通リクエスト。認証はBearerヘッダ、宛先は既定でローカル。
    def request(method,path,data=None):
        req=urllib.request.Request(a.url.rstrip('/')+'/api/v1/dev/'+path,method=method,headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'},data=json.dumps(data).encode() if data is not None else None)
        with urllib.request.urlopen(req,timeout=30) as r:return json.load(r)
    def read(path):return json.loads(path.read_text(encoding='utf-8-sig'))
    workflow=a.action.startswith('workflow');collection='workflows' if workflow else 'jobs'
    try:
        if a.action=='submit':result=request('POST','jobs',{'goal':a.goal,'files':a.files,'new_files':a.new_file,'workspace':a.workspace})
        elif a.action in ('submit-json','workflow'):result=request('POST',collection,read(a.request))
        elif a.action=='retry':result=request('POST','jobs/'+a.id+'/retry',read(a.overrides) if a.overrides else {})
        elif a.action in ('list','workflow-list'):result=request('GET',collection)
        elif a.action=='health':result=request('GET','health')
        elif a.action=='events':result=request('GET','jobs/'+a.id+'/events?after='+str(a.after))
        elif a.action=='diff':result=request('GET','jobs/'+a.id+'/diff?offset='+str(a.offset))
        elif a.action=='workflow-resume':result=request('POST','workflows/'+a.id+'/resume',{})
        else:result=request('DELETE' if a.action in ('cancel','workflow-cancel') else 'GET',collection+'/'+a.id)
        # --wait時は完了までポーリングする。経過表示は標準エラーへ出し、結果JSONを汚さない。
        if getattr(a,'wait',False):
            print(json.dumps(result,ensure_ascii=False),file=sys.stderr,flush=True)
            while result['status'] in ('queued','running'):
                time.sleep(2);result=request('GET',collection+'/'+result['id']);print(result.get('stage') or result.get('status'),file=sys.stderr,flush=True)
        print(json.dumps(result,ensure_ascii=False,indent=2));return 1 if isinstance(result,dict) and result.get('status') in ('failed','blocked','interrupted') else 0
    # Ctrl-Cはポーリング停止のみで、サーバ側ジョブは止まらない。取消は明示コマンドで行う。
    except KeyboardInterrupt:
        print('Polling stopped; the server-side job continues. Use cancel explicitly.',file=sys.stderr);return 130
    except urllib.error.HTTPError as e:print(e.read().decode(errors='replace'),file=sys.stderr);return 1
if __name__=='__main__':sys.exit(main())
