"""Transport only. The caller resolves policy and owns the GPU lock."""
import json, asyncio
from .telemetry import current
MODEL_IDLE_TIMEOUT_SECONDS = 90


class ModelIdleTimeout(RuntimeError):
    """Ollamaストリームの無通信タイムアウト。"""

async def native_chat(h,url,model,messages,stream=False,**extra):
    async with h.stream('POST',url+'/api/chat',json={'model':model,'messages':messages,'stream':stream,**extra}) as r:
        r.raise_for_status()
        lines=r.aiter_lines().__aiter__()
        while True:
            try:
                line=await asyncio.wait_for(lines.__anext__(),MODEL_IDLE_TIMEOUT_SECONDS) if current.get() else await lines.__anext__()
            except StopAsyncIteration:break
            except asyncio.TimeoutError:raise ModelIdleTimeout(f'Ollama stream idle timeout: no frame for {MODEL_IDLE_TIMEOUT_SECONDS} seconds') from None
            if line:
                data=json.loads(line)
                if data.get('error'):raise RuntimeError(data['error'])
                yield data
