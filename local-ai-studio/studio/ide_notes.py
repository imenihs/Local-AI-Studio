"""IDE の会話に添える参考情報を、調べたときの発言に付けたまま保つ（§127）。

モデルは、前回と先頭から同じ文なら続きだけを読む。参考情報を指示文へ入れると、
質問のたびに先頭が変わり、長い会話を全部読み直す。IDE は毎回、会話の全部を
送り直し、Studio が添えた分は含まない。そのため、何を添えたかをここで覚える。
"""
import hashlib
import threading
from collections import OrderedDict

# 覚えておく発言の数。忘れたら調べ直すだけで、答えは失わない。
KEEP = 2000


class PinnedNotes:
    def __init__(self, keep=KEEP):
        self.keep = keep
        self._notes = OrderedDict()
        self._lock = threading.Lock()

    def notes(self, base, messages, make):
        """{発言の位置: 参考情報}。make(本文, 最初の発言か) で調べる。

        届いたばかりの質問は、必ず調べる。同じ質問をやり直したときに、
        資料の変更が反映されるように。答え終えた質問と、道具を使って
        いる途中の質問は、前に添えた分をそのまま返す。
        """
        out = {}
        said = hashlib.sha256()
        for i, message in enumerate(messages):
            text = message.get('content')
            if message['role'] != 'user' or not (text or '').strip():
                continue
            first = not out
            said.update(hashlib.sha256(text.encode('utf-8', 'replace')).digest())
            key = (base, said.hexdigest())
            with self._lock:
                note = self._notes.get(key)
            if note is None or i == len(messages) - 1:
                note = make(text, first)
            with self._lock:
                self._notes[key] = note
                self._notes.move_to_end(key)
                while len(self._notes) > self.keep:
                    self._notes.popitem(last=False)
            out[i] = note
        return out


def with_notes(messages, notes):
    """参考情報を、それぞれの質問の前に付けた写し。元の会話は変えない。"""
    return [dict(m, content=notes[i] + '\n【質問】\n' + m['content'])
            if notes.get(i) else m for i, m in enumerate(messages)]
