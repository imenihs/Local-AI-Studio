# ブラウザが離れても回答生成を継続させるための、メモリ上だけの実行管理。
# 回答の永続化は実行エンジン側の責務で、ここはイベント列の保持と再配信に限る。
"""Web UI answers that survive the browser leaving.

The answer used to be generated inside the HTTP response, so a reload, a closed tab or a
phone browser sent to the background cancelled generation and nothing was saved. Now a run
is an asyncio task that keeps every event line; any number of HTTP streams replay it from
the start and follow it live, and the task saves the answer itself (run_engine persist).
Runs live in memory only: a Studio restart drops them, like the GPU job they belong to.
"""
import asyncio
import json
import time
import uuid

from .chat_steer import Steer

KEEP_SECONDS = 900  # finished runs stay replayable this long (the answer is in the DB anyway)


def _line(kind, **kw):
    return json.dumps({'type': kind, **kw}, ensure_ascii=False) + '\n'


# 1回分の生成。イベント行を順序どおり保持し、Conditionで購読者へ新着を通知する。
class ChatRun:
    def __init__(self, chat_id, text, owner_id=None, starter_id=None,
                 steer=None, mode=None):
        self.id = uuid.uuid4().hex
        self.chat_id = chat_id
        self.text = text
        # 所有者分離: 購読・キャンセルできるのは開始者か所有チャットの
        # 所有者（と admin／共有資格）だけ。判定は ownership.Scope 側。
        self.owner_id = owner_id
        self.starter_id = starter_id
        self.steer = steer or Steer()
        self.mode = mode
        self.created = time.time()
        self.finished = None
        self.events = []
        self.changed = asyncio.Condition()
        self.task = None

    def info(self):
        return {'id': self.id, 'chat_id': self.chat_id, 'text': self.text, 'mode': self.mode, 'created': self.created,
                'done': self.finished is not None}

    def kept(self):
        """途中で終わった回答が会話に入っていれば、質問と回答の番号。"""
        for line in reversed(self.events[-3:]):
            event = json.loads(line)
            if event['type'] == 'kept':
                return {k: event[k] for k in ('user_id', 'assistant_id')}
        return None


class ChatRuns:
    def __init__(self):
        self.runs = {}

    # 終了済み実行は一定時間だけ再接続・再表示用に残し、それを過ぎたら破棄してメモリを解放する。
    def _prune(self):
        now = time.time()
        for run_id in [i for i, r in self.runs.items() if r.finished and now - r.finished > KEEP_SECONDS]:
            del self.runs[run_id]

    def active_for(self, chat_id):
        # 言葉を足した直後は、区切りを待つ回答と2つ並ぶ。新しい方を見せる。
        return next((r for r in reversed(self.runs.values()) if r.chat_id == chat_id and r.finished is None), None)

    def get(self, run_id):
        self._prune()
        return self.runs.get(run_id)

    # 生成をHTTP応答から切り離して背景タスク化するのが要点。タブを閉じてもタスクは止まらない。
    def start(self, chat_id, text, lines, owner_id=None, starter_id=None,
              steer=None, mode=None):
        """Run the async iterator of event lines in the background and return the run."""
        self._prune()
        run = ChatRun(chat_id, text, owner_id=owner_id,
                      starter_id=starter_id, steer=steer, mode=mode)
        self.runs[run.id] = run
        run.task = run.steer.task = asyncio.create_task(
            self._pump(run, lines))
        return run

    async def _append(self, run, line):
        async with run.changed:
            run.events.append(line)
            run.changed.notify_all()

    # キャンセルと想定外例外もイベントとして残し、購読側が終了理由を判別できるようにする。
    # finallyで必ず終了時刻を確定させ、待機中の購読者を起こして無限待ちを防ぐ。
    async def _pump(self, run, lines):
        try:
            async for line in lines:
                await self._append(run, line)
        except asyncio.CancelledError:
            await self._append(run, _line('interrupted')
                               if run.steer.requested
                               else _line('cancelled', text='停止しました'))
        except Exception as e:  # run_engine reports its own errors; this is a last resort
            await self._append(run, _line('error', text=str(e) or type(e).__name__))
        finally:
            async with run.changed:
                run.finished = time.time()
                run.changed.notify_all()

    # 途中参加でも最初から再生できるよう、既存分を送ってから新着を追う。複数購読者が同時に読める。
    async def follow(self, run):
        """Replay every event so far, then stream new ones until the run ends."""
        yield _line('run', **run.info())
        sent = 0
        while True:
            async with run.changed:
                while sent == len(run.events) and run.finished is None:
                    await run.changed.wait()
                pending, finished = run.events[sent:], run.finished is not None
            for line in pending:
                yield line
            sent += len(pending)
            if finished and sent == len(run.events):
                return

    # 明示的な停止要求のときだけタスクをキャンセルする。切断だけでは止めない。
    def cancel(self, run_id):
        run = self.runs.get(run_id)
        if run and run.finished is None:
            run.task.cancel()
            return True
        return False
