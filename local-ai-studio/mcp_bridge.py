# 役割: stdioで話すMCPクライアント(Continue/Codex)と、HTTPのStudio MCP口をつなぐ橋渡し。
# 標準出力はRPC専用とし、ログやエラー文を混ぜるとプロトコルが壊れるため標準エラーへ分ける。
"""Continue/Codex stdio MCP bridge. All logs go to stderr, RPC to stdout."""
import json, os, sys, urllib.request, urllib.error
from pathlib import Path

# APIキーは環境変数か同階層のapi-key.txtから読む。宛先は既定でローカルStudio。
def main():
    key=os.getenv('LOCALAI_MCP_API_KEY') or os.getenv('LOCALAI_API_KEY')
    if not key:
        key=(Path(__file__).resolve().parent/'api-key.txt').read_text(encoding='utf-8').strip()
    url=os.getenv('LOCALAI_URL','http://127.0.0.1:8765').rstrip('/')+'/mcp'
    # 1行=1リクエストとして転送する。失敗時はidが分かる場合のみJSON-RPCエラーで返し、
    # 通知(idなし)への応答は作らない。
    for line in sys.stdin:
        try:
            request=json.loads(line);headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
            req=urllib.request.Request(url,data=json.dumps(request).encode(),headers=headers)
            with urllib.request.urlopen(req,timeout=900) as response:
                raw=response.read()
                if raw:print(raw.decode(),flush=True)
        except Exception as e:
            if isinstance(locals().get('request'),dict) and 'id' in request:print(json.dumps({'jsonrpc':'2.0','id':request['id'],'error':{'code':-32000,'message':str(e)}}),flush=True)
            else:print(str(e),file=sys.stderr,flush=True)
if __name__=='__main__':main()
