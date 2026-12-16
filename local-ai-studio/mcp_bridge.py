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
    # 入出力はバイト列のまま扱う。テキスト入出力だとWindowsのロケール(cp932)で
    # 復号・再符号化され、UTF-8の日本語や絵文字入りRPCが化けたり落ちたりするため。
    for line in sys.stdin.buffer:
        if not line.strip():continue
        # 前行のrequestを持ち越さない。壊れた行で前回のidへエラー応答すると
        # クライアント側の対応付けが崩れる。
        request=None
        try:
            request=json.loads(line);headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
            req=urllib.request.Request(url,data=json.dumps(request,ensure_ascii=False).encode('utf-8'),headers=headers)
            with urllib.request.urlopen(req,timeout=900) as response:
                raw=response.read()
                if raw:
                    sys.stdout.buffer.write(raw if raw.endswith(b'\n') else raw+b'\n')
                    sys.stdout.buffer.flush()
        except Exception as e:
            # idが無い/nullの通知には応答を作らない(JSON-RPC)。
            if isinstance(request,dict) and request.get('id') is not None:
                sys.stdout.buffer.write(json.dumps({'jsonrpc':'2.0','id':request['id'],'error':{'code':-32000,'message':str(e)}}).encode('utf-8')+b'\n')
                sys.stdout.buffer.flush()
            else:
                sys.stderr.buffer.write((str(e)+'\n').encode('utf-8','replace'))
                sys.stderr.buffer.flush()
if __name__=='__main__':main()
