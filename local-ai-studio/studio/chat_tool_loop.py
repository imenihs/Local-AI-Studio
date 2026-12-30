# -*- coding: utf-8 -*-
"""チャットのツールループを支える部品（§74、設計ID C・T）。

- InferenceLock / InferenceTurn: 推論の順番。ツールの結果を待つ間だけ順番を
  譲る。譲らないと、チャットが完了を待っているジョブが推論を始められない。
- ReadLog: 同じ読取を繰り返したときの観測。読取は毎回実行し直し、内容が
  変わらなければ、その事実だけを短く返す。続けるか、別の方法にするか、
  回答するかはモデルが決める。
- make_room: 文脈に収まらなくなったとき、古い結果から省く。
"""
import asyncio
import json
import time
from contextlib import asynccontextmanager

# 変更しない読取。結果の観測だけに使い、実行の可否には関係しない。
READ_TOOLS = frozenset({
    'list_workspace_files', 'read_workspace_source', 'search_workspace_text',
    'run_isolated_command',
    'list_development_jobs', 'get_development_job', 'get_development_diff',
    'get_development_health', 'git_status', 'git_log', 'git_diff',
    'remote_status', 'read_candidate_source', 'get_candidate_test_result',
    'get_execution_result', 'get_approval_request'})
READ_SSH_OPERATIONS = frozenset({
    'list_files', 'read_files', 'read_instructions', 'repo_state', 'probe',
    'collect_diff', 'read_file_page', 'search_text'})
# 背景で進むものに答えが左右される読取。結果の status が進行中なら、変化を
# 待てる。進行中の間は本体の記録を読むだけで終わる。候補の中身・差分・確認も
# ここに入れる。外すと、順番を握ったまま聞き直し、待っている相手が進まない（§98）。
WAITABLE_TOOLS = frozenset({
    'get_development_job', 'get_development_diff', 'read_candidate_source',
    'run_isolated_command', 'get_candidate_test_result',
    'get_execution_result', 'get_approval_request'})
IN_PROGRESS = frozenset({'queued', 'running', 'pending', 'approved'})
# 待つ間の確認間隔。本体のDB・メモリを1件読むだけで、外部へは問い合わせない。
POLL_SECONDS = 1.0
OMITTED = '（文脈の容量のため結果の本文を省略。必要なら同じ操作で再取得できる）'


class InferenceLock(asyncio.Lock):
    """推論を1本に直列化するロック。

    順番を譲って待っている回答も「推論中」に数える。数えないと、待っている
    間に再起動・モデル更新・復元・チャット削除が始まってしまう。
    """

    def __init__(self):
        super().__init__()
        self.waiting_turns = 0

    def locked(self):
        return super().locked() or self.waiting_turns > 0


class InferenceTurn:
    """`async with` で推論の順番を取り、途中で譲れるようにする。"""

    def __init__(self, lock):
        self.lock = lock
        self.held = False

    async def __aenter__(self):
        await self.lock.acquire()
        self.held = True
        return self

    async def __aexit__(self, *_exc):
        if self.held:
            self.held = False
            self.lock.release()

    @asynccontextmanager
    async def yielded(self):
        """順番を譲って待つ。終わったら並び直す。

        途中で取り消されたら並び直さずに抜ける（取消を、他の推論が終わる
        まで待たせない）。その場合 __aexit__ は解放しない。
        """
        self.lock.waiting_turns += 1
        self.lock.release()
        self.held = False
        try:
            yield
            await self.lock.acquire()
            self.held = True
        finally:
            self.lock.waiting_turns -= 1


def read_signature(name, args):
    """観測の対象になる読取なら、同じ呼び出しを見分ける文字列を返す。"""
    if name not in READ_TOOLS and not (
            name == 'ssh_operation' and isinstance(args, dict)
            and args.get('operation') in READ_SSH_OPERATIONS):
        return None
    return json.dumps([name, args], sort_keys=True, ensure_ascii=False,
                      default=str)


def _comparable(result):
    # 残り秒数は内容が同じでも毎回変わるので、比較から外す。裏で動く命令の
    # 途中の出力も外す。増えるたびに起こすと、終わりを待てない（AK-01）。
    if isinstance(result, dict):
        moving = {'expires_in_seconds'} | (
            {'elapsed_seconds', 'stdout_tail', 'stderr_tail', 'stdout_bytes',
             'stderr_bytes'} if result.get('status') == 'running' else set())
        result = {k: v for k, v in result.items() if k not in moving}
    return json.dumps(result, sort_keys=True, ensure_ascii=False, default=str)


def in_progress(name, result):
    if name not in WAITABLE_TOOLS or not isinstance(result, dict):
        return False
    return (result.get('approval_status') or result.get('status')) \
        in IN_PROGRESS


class ReadLog:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.entries = {}
        self.calls = 0

    def unchanged(self, signature, result):
        entry = self.entries.get(signature)
        return entry is not None and entry['content'] == _comparable(result)

    def text(self, signature, result, text, waited=0):
        """モデルへ返す文。前回と同じ内容なら、短くなる場合だけ要点にする。"""
        self.calls += 1
        if signature is None:
            return text
        now = time.strftime('%H:%M:%S', time.localtime(self.clock()))
        entry = self.entries.get(signature)
        if entry is None or entry['content'] != _comparable(result):
            self.entries[signature] = {
                'content': _comparable(result), 'call': self.calls,
                'at': now, 'times': 1, 'message': None}
            return text
        entry['times'] += 1
        if isinstance(result, dict) and result.get('error'):
            return text  # 失敗の理由は省かない
        shown = entry['message']
        if shown is None or shown.get('content') == OMITTED:
            entry['message'] = None
            return text  # 前の本文が文脈に無いので、もう一度全文を渡す
        note = {'unchanged': True, 'same_as_call': entry['call'],
                'first_seen_at': entry['at'], 'checked_at': now,
                'times_read': entry['times'],
                'note': '再取得したが、内容は same_as_call 回目のツール'
                        '呼び出しの結果と同じ。'}
        if isinstance(result, dict) and result.get('status'):
            note['status'] = result['status']
        if waited:
            note['waited_seconds'] = round(waited)
        short = json.dumps(note, ensure_ascii=False)
        return short if len(short) < len(text) else text

    def remember(self, signature, message):
        """全文を載せたメッセージを覚える（後で省略されたか確かめるため）。"""
        entry = self.entries.get(signature)
        if entry is not None and entry['message'] is None:
            entry['message'] = message


def should_wait(log, signature, name, result):
    """前回と同じ「進行中」か。1回目の読取や、終わったものは待たない。"""
    return in_progress(name, result) and log.unchanged(signature, result)


def moves_by_itself(result):
    """人の決定を待たずに進むものか。どれも、自分の時間の上限で必ず終わる。"""
    return (result.get('approval_status') or result.get('status')) \
        != 'pending'


async def watch(log, signature, result, read, seconds):
    """変化を待つ。戻り値は (最新の結果, 変わったか)。順番を譲ってから呼ぶ。"""
    started = time.monotonic()
    while True:
        left = seconds - (time.monotonic() - started)
        if left <= 0:
            return result, False
        await asyncio.sleep(min(POLL_SECONDS, left))
        result = await read()
        if not log.unchanged(signature, result):
            return result, True


def make_room(messages, unread=True):
    """文脈を空ける。古いツール結果の本文から省き、尽きたら古い往復を外す。

    最後の1件は残す。モデルがまだ読んでいない結果だから。この回答でまだ
    ツールを使っていなければ（unread が偽）、あるのは前の会話の分だけなので、
    最後の1件も空ける。空けられなければ False。messages はその場で書き換える。
    """
    tools = [m for m in messages if m.get('role') == 'tool']
    for message in tools[:-1] if unread else tools:
        if len(message.get('content') or '') > len(OMITTED):
            message['content'] = OMITTED
            return True
    rounds = [i for i, m in enumerate(messages) if m.get('tool_calls')]
    if len(rounds) < (2 if unread else 1):
        return False
    # 外すのは呼び出しと結果だけ。前の会話の呼び出し（§117）との間には、
    # 今の質問が挟まる。
    end = rounds[0] + 1
    while end < len(messages) and messages[end].get('role') == 'tool':
        end += 1
    for message in messages[rounds[0]:end]:
        message['content'] = OMITTED  # 参照先が消えたことを ReadLog に伝える
    del messages[rounds[0]:end]
    return True
