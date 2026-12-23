# -*- coding: utf-8 -*-
"""ログインと利用者変更の監査（マルチユーザー設計 §83、設計ID M-03）。

「だれが・いつ・どこから入り、利用者をどう変えたか」を、利用者と同じDBへ
残す。中継（mcp_gateway.py）とローカルCLIも同じ表へ書くので、入口が違っても
1か所で追える。

- 成功は、利用者やセッションの変更と同じトランザクションで書く。記録できない
  変更は、変更ごと取り消す。
- 拒否は独立して書く。記録に失敗しても、拒否を成功に変えない。
- パスワード・キー・コード・セッションは書かない。登録の無い名前も書かない。
  名前の欄にパスワードを打ち間違えることがあるため。
- 公開URLから失敗を繰り返されても表が膨らまないよう、拒否は1時間の件数を
  限る。省いたことは記録に残す。
"""
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

MAX_REFUSED_PER_HOUR = 200
UNKNOWN_NAME = '（登録の無い名前）'
SHARED_KEY = '共有キー'
LOCAL_CLI = {'actor': '設置PCの操作者', 'via': 'ローカルCLI', 'client': None}
WRITE_FAILED = ('記録を書き込めないため、操作を取り消しました。'
                'ディスクの空きとデータベースの状態を確かめて、もう一度行ってください')
_COLUMNS = ('at', 'event', 'status', 'actor', 'target', 'via', 'client',
            'detail')


def request_by(request, name=None):
    """HTTP要求から、だれが・どの入口で・どこから、を取り出す。"""
    who = getattr(request.state, 'principal', None) or {}
    kind = str(who.get('kind') or '')
    actor = name or who.get('username')
    if not actor and kind in ('api_key', 'mcp_key', 'gateway_key'):
        actor = SHARED_KEY
    relayed = kind.startswith('gateway')
    # 中継からの要求は、送信元がいつも自PCに見える。誤った値は残さない。
    return {'actor': actor, 'via': '公開URL' if relayed else '直接',
            'client': request.client.host
            if request.client and not relayed else None}


def configured_retention(base):
    """保存済みの設定から保持日数を読む関数を返す。

    起動時の値を持ち続けない。画面で保持日数を延ばした後に、古い値のまま
    消してしまわないため。読めないときは例外にし、呼び出し側は何も消さない。
    """
    import local_config
    from .retention import DEFAULT_AUDIT_RETENTION_DAYS, validate_retention_days

    def days():
        return validate_retention_days(
            local_config.get(local_config.load(Path(base)),
                             'development.remote.audit_retention_days'),
            'audit_retention_days', default=DEFAULT_AUDIT_RETENTION_DAYS)
    return days


class AccessAudit:
    def __init__(self, db_factory, clock=time.time):
        self.db_factory = db_factory
        self.clock = clock
        # 保持日数を返す関数。Studio 本体だけが設定する。未設定なら消さない。
        self.retention_days = None

    @staticmethod
    def create_table(c):
        c.executescript(
            'CREATE TABLE IF NOT EXISTS auth_audit('
            ' id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,'
            ' event TEXT NOT NULL, status TEXT NOT NULL, actor TEXT,'
            ' target TEXT, via TEXT, client TEXT, detail TEXT);'
            'CREATE INDEX IF NOT EXISTS auth_audit_at ON auth_audit(at);')

    def write(self, c, event, status='succeeded', target=None, detail=None,
              by=None):
        """呼び出し側のトランザクションへ1件足す。確定は呼び出し側が行う。"""
        by = by or {}
        c.execute(
            'INSERT INTO auth_audit(at,event,status,actor,target,via,client,'
            'detail) VALUES (?,?,?,?,?,?,?,?)',
            (self.clock(), event, status, by.get('actor'), target,
             by.get('via'),
             str(by['client'])[:64] if by.get('client') else None,
             str(detail)[:300] if detail else None))
        self.prune(c)

    def prune(self, c):
        """保持期間を過ぎた記録を消す。資源割当の記録も同じ期間にそろえる。"""
        if self.retention_days is None:
            return
        try:
            cutoff = self.clock() - self.retention_days() * 86400
        except Exception:
            return  # 日数が分からないときに消すと、戻せない
        c.execute('DELETE FROM auth_audit WHERE at<?', (cutoff,))
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                     " AND name='dev_grant_audit'").fetchone():
            c.execute('DELETE FROM dev_grant_audit WHERE at<?', (cutoff,))

    def record(self, event, **kw):
        """単独で1件書く。書けなければ例外にし、呼び出し側が操作を止める。"""
        with closing(self.db_factory()) as c:
            self.write(c, event, **kw)
            c.commit()

    def note(self, event, **kw):
        """止めてはいけない操作（ログアウト）の記録。失敗しても進める。"""
        return self._quietly(lambda: self.record(event, **kw))

    def refused(self, event, target=None, detail=None, by=None,
                once_seconds=0):
        """拒否を書く。once_seconds の間は、同じ内容を1件にまとめる。"""
        return self._quietly(lambda: self._refused(
            event, target, detail, by or {}, once_seconds))

    def _refused(self, event, target, detail, by, once_seconds):
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            now = self.clock()
            if once_seconds and c.execute(
                    "SELECT 1 FROM auth_audit WHERE status='refused'"
                    ' AND event=? AND at>? AND target IS ? AND client IS ?'
                    ' AND detail IS ?',
                    (event, now - once_seconds, target, by.get('client'),
                     detail)).fetchone():
                return
            counts = dict(c.execute(
                "SELECT event='refusals_omitted', count(*) FROM auth_audit"
                " WHERE status='refused' AND at>? GROUP BY 1",
                (now - 3600,)).fetchall())
            if counts.get(0, 0) < MAX_REFUSED_PER_HOUR:
                self.write(c, event, 'refused', target, detail, by)
            elif not counts.get(1):
                self.write(c, 'refusals_omitted', 'refused',
                           detail='拒否が続いたため、1時間に%d件を超える分の'
                                  '記録を省いています' % MAX_REFUSED_PER_HOUR)
            c.commit()

    @staticmethod
    def _quietly(action):
        try:
            action()
            return True
        except sqlite3.Error as e:
            print('access audit write failed: ' + type(e).__name__,
                  file=sys.stderr, flush=True)
            return False

    def known(self, username):
        """記録してよい名前にする。登録の無い名前は、そのまま残さない。"""
        try:
            with closing(self.db_factory()) as c:
                row = c.execute('SELECT 1 FROM auth_users WHERE username=?',
                                (username,)).fetchone() \
                    if isinstance(username, str) and len(username) <= 64 \
                    else None
        except (sqlite3.Error, ValueError):
            row = None
        return username if row else UNKNOWN_NAME

    def rows(self, limit):
        """新しい順の記録。検索画面用の読み出し。"""
        with closing(self.db_factory()) as c:
            return [dict(zip(_COLUMNS, tuple(row))) for row in c.execute(
                'SELECT ' + ','.join(_COLUMNS) + ' FROM auth_audit'
                ' ORDER BY id DESC LIMIT ?', (limit,))]
