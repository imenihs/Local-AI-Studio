# 役割: 標準ライブラリだけで動く対話用CLI。ローカルのStudio APIへ1往復の質問を送る。
# APIキーは環境変数か同階層のapi-key.txtから読み、引数には載せない(履歴・プロセス一覧への漏出回避)。
"""Python standard-library CLI for Local AI Studio v0.6."""
import argparse, json, os, sys, urllib.request, urllib.error
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('prompt',nargs='?',default='');p.add_argument('--mode',default='auto');p.add_argument('--file',type=Path);p.add_argument('--chat-id');p.add_argument('--persist',action='store_true');p.add_argument('--attachment-id',action='append',default=[]);p.add_argument('--url',default=os.getenv('LOCALAI_URL','http://127.0.0.1:8765'));p.add_argument('--stream',action='store_true');p.add_argument('--effort',choices=['none','low','medium','high']);p.add_argument('--allow-cloud',action='store_true');args=p.parse_args()
key=os.getenv('LOCALAI_API_KEY');keyfile=Path(__file__).with_name('api-key.txt')
if not key and keyfile.exists():key=keyfile.read_text().strip()
if not key:p.error('Set LOCALAI_API_KEY')
# 入力は引数・ファイル・標準入力を連結する。空なら送信せずエラーにする。
text=args.prompt
if args.file:text+='\n'+args.file.read_text(encoding='utf-8')
if not sys.stdin.isatty():text+='\n'+sys.stdin.read()
if not text.strip():p.error('Prompt required')
# OpenAI互換のchat/completions形式で組み立てる。クラウド利用は--allow-cloud明示時のみ許可する。
data={'model':args.mode,'messages':[{'role':'user','content':text}],'stream':args.stream}
if args.effort:data['reasoning_effort']=args.effort
if args.allow_cloud:data['localai']={'allow_cloud':True}
if args.chat_id:data['chat_id']=args.chat_id
if args.persist:
    if not args.chat_id:p.error('--persist requires --chat-id')
    data['persist']=True
if args.attachment_id:data['attachment_ids']=args.attachment_id
# 認証はBearerヘッダで送る。既定の宛先はローカル(127.0.0.1)で、外部送信はURL指定時のみ。
req=urllib.request.Request(args.url.rstrip('/')+'/v1/chat/completions',data=json.dumps(data).encode(),headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
# 応答表示。ストリーム時はSSEのdata行だけを拾い、エラーが混ざれば失敗として終了する。
try:
    with urllib.request.urlopen(req,timeout=1800) as r:
        if not args.stream:print(json.load(r)['choices'][0]['message']['content'])
        else:
            for line in r:
                if not line.startswith(b'data: '):continue
                raw=line[6:].strip()
                if raw==b'[DONE]':break
                x=json.loads(raw)
                if 'error' in x:raise RuntimeError(x['error'])
                print(x['choices'][0]['delta'].get('content',''),end='',flush=True)
            print()
except (urllib.error.URLError,RuntimeError) as e:print(e,file=sys.stderr);sys.exit(1)
