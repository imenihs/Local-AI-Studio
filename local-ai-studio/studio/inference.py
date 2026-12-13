# Ollamaへの送信とストリーム受信だけを担う輸送層。方針決定とGPUロックは呼び出し側の責務。
"""Transport only. The caller resolves policy and owns the GPU lock."""
import json, asyncio
from .telemetry import current
MODEL_IDLE_TIMEOUT_SECONDS = 90


# 無通信タイムアウト専用の例外型。GPU待機や通常エラーと区別して扱えるようにする。
class ModelIdleTimeout(RuntimeError):
    """Ollamaストリームの無通信タイムアウト。"""

# ネイティブ形式でチャットを送り、フレームを順に返す。
# 開発トレース有効時のみ無通信タイムアウトを掛け、固まった生成を検知して打ち切れるようにする。
async def native_chat(h,url,model,messages,stream=False,**extra):
    async with h.stream('POST',url+'/api/chat',json={'model':model,'messages':messages,'stream':stream,**extra}) as r:
        r.raise_for_status()
        lines=r.aiter_lines().__aiter__()
        while True:
            try:
                line=await asyncio.wait_for(lines.__anext__(),MODEL_IDLE_TIMEOUT_SECONDS) if current.get() else await lines.__anext__()
            except StopAsyncIteration:break
            except asyncio.TimeoutError:raise ModelIdleTimeout(f'Ollama stream idle timeout: no frame for {MODEL_IDLE_TIMEOUT_SECONDS} seconds') from None
            # 空行は読み飛ばし、上流が返したエラーは例外にして部分応答を正常扱いしない。
            if line:
                data=json.loads(line)
                if data.get('error'):raise RuntimeError(data['error'])
                yield data
