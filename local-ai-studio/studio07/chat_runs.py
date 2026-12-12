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

KEEP_SECONDS = 900  # finished runs stay replayable this long (the answer is in the DB anyway)


def _line(kind, **kw):
    return json.dumps({'type': kind, **kw}, ensure_ascii=False) + '\n'


class ChatRun:
    def __init__(self, chat_id, text):
        self.id = uuid.uuid4().hex
        self.chat_id = chat_id
        self.text = text
        self.created = time.time()
        self.finished = None
        self.events = []
        self.changed = asyncio.Condition()
        self.task = None

    def info(self):
        return {'id': self.id, 'chat_id': self.chat_id, 'text': self.text, 'created': self.created,
                'done': self.finished is not None}


class ChatRuns:
    def __init__(self):
        self.runs = {}

    def _prune(self):
        now = time.time()
        for run_id in [i for i, r in self.runs.items() if r.finished and now - r.finished > KEEP_SECONDS]:
            del self.runs[run_id]

    def active_for(self, chat_id):
        return next((r for r in self.runs.values() if r.chat_id == chat_id and r.finished is None), None)

    def get(self, run_id):
        self._prune()
        return self.runs.get(run_id)

    def start(self, chat_id, text, lines):
        """Run the async iterator of event lines in the background and return the run."""
        self._prune()
        run = ChatRun(chat_id, text)
        self.runs[run.id] = run
        run.task = asyncio.create_task(self._pump(run, lines))
        return run

    async def _append(self, run, line):
        async with run.changed:
            run.events.append(line)
            run.changed.notify_all()

    async def _pump(self, run, lines):
        try:
            async for line in lines:
                await self._append(run, line)
        except asyncio.CancelledError:
            await self._append(run, _line('cancelled', text='停止しました'))
        except Exception as e:  # run_engine reports its own errors; this is a last resort
            await self._append(run, _line('error', text=str(e) or type(e).__name__))
        finally:
            async with run.changed:
                run.finished = time.time()
                run.changed.notify_all()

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

    def cancel(self, run_id):
        run = self.runs.get(run_id)
        if run and run.finished is None:
            run.task.cancel()
            return True
        return False
