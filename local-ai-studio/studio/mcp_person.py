# -*- coding: utf-8 -*-
"""MCPを呼んだのがだれの接続かで、使える範囲を決める（§91、設計ID M-04）。

- 共有キーの接続: 今までどおり。作業の持ち主はいない。
- 本人のログインでつないだ接続: 作業の持ち主はその人。持ち主は認証済みの
  主体から決め、呼び出しの引数からは受け取らない。
  - 管理者の接続は、共有キーと同じツールを使える。
  - ほかの人の接続は、画面で本人に開いている範囲だけ。割り当てられた対象と
    本人のジョブにしか触れない。

どちらの接続も、本人のログインとはみなさない。承認も決定もできない。
"""
import hashlib
import hmac

from .ownership import SHARED, Scope
from .user_auth import CONNECTED_KIND

_JOB_TOOLS = frozenset({
    'get_development_job', 'get_development_diff', 'get_development_events',
    'read_candidate_source', 'cancel_development_job',
    'retry_development_job'})
_SOURCE_TOOLS = frozenset({
    'list_workspace_files', 'search_workspace_text', 'read_workspace_source'})
_SUBMIT_TOOLS = frozenset({
    'submit_development_job', 'submit_supervisor_patch'})
_DELEGATE_TOOLS = frozenset({
    'delegate_planning', 'delegate_code', 'delegate_design',
    'delegate_review', 'delegate_test_design', 'continue_work_session'})
# 持ち主は、記録を読む側（current_owner_scope）で本人に絞られる。
_OWN_RECORD_TOOLS = frozenset({
    'list_delegation_sessions', 'get_delegation_session',
    'cancel_delegation_session', 'reject_delegation_session',
    'record_delegation_outcome', 'list_work_sessions', 'get_work_session',
    'list_development_jobs', 'get_approval_request',
    'start_work', 'list_works', 'get_work', 'cancel_work'})
_OPEN_TOOLS = frozenset({
    'get_development_health', 'verify_code', 'read_web_page',
    'summarize_web_page'})
MEMBER_TOOLS = (_JOB_TOOLS | _SOURCE_TOOLS | _SUBMIT_TOOLS | _DELEGATE_TOOLS
                | _OWN_RECORD_TOOLS | _OPEN_TOOLS)


# 中継が、どの接続からかを Studio へ伝えるヘッダ。値は「番号.署名」（§93）。
CONNECTION_HEADER = 'x-localai-connection'


def sign_connection(api_key, connection_id, username, timestamp):
    message = f'connection.{connection_id}.{username}.{int(timestamp)}'
    return hmac.new(api_key.encode('utf-8'), message.encode('utf-8'),
                    hashlib.sha256).hexdigest()


def signed_connection(api_key, value, username, timestamp):
    """署名の合う接続の番号。無い・合わないときは None。

    時刻の新しさは、同じ時刻を使う利用者の署名の検証で確かめてある。
    """
    ident, _, signature = value.partition('.')
    return ident if ident and hmac.compare_digest(
        signature, sign_connection(api_key, ident, username, timestamp)) \
        else None


class McpCaller:
    """1回の要求の呼び出し元。"""

    def __init__(self, principal, jobs, grants):
        person = principal if isinstance(principal, dict) \
            and principal.get('kind') == CONNECTED_KIND else None
        self.jobs, self.grants = jobs, grants
        self.owner_id = person['user_id'] if person else None
        self.member = bool(person) and person.get('role') != 'admin'
        self.scope = Scope(
            'user', owner_id=self.owner_id, username=person.get('username'),
            role=person.get('role')) if person else SHARED
        # まとめての許可（§93）が効く「同じ接続」。共有キーは、だれの接続かを
        # 分けられないので、同じキーの全部を1つとみなす。
        if person:
            ident = person.get('connection_id')
            self.source = 'connection:' + ident if ident else None
        else:
            self.source = (principal or {}).get('kind')

    def tools(self, tools):
        """一覧にも、使えないツールを出さない。"""
        return [t for t in tools if t['name'] in MEMBER_TOOLS] \
            if self.member else tools

    @property
    def owner(self):
        """新しいジョブの持ち主。管理者は、割当の予約なしで記録だけする。"""
        return {'owner_id': self.owner_id, 'reserve': self.member} \
            if self.owner_id else {}

    @property
    def only_owner(self):
        """一覧を絞る相手。管理者と共有キーは絞らない（画面と同じ）。"""
        return self.owner_id if self.member else None

    def _require_workspace(self, name):
        if name not in self.grants.list_for(self.owner_id):
            raise ValueError('この対象は、つないだ人に割り当てられていません')

    def _require_own_job(self, job_id):
        try:
            owner = self.jobs.raw_request(job_id).get('owner_id')
        except (KeyError, ValueError):
            owner = None
        if owner != self.owner_id:
            raise ValueError('Unknown job')

    def check(self, name, args):
        """本人に開いていない操作を、実行の前に止める。"""
        if not self.member:
            return
        if name not in MEMBER_TOOLS:
            raise ValueError('このツールは、管理者がつないだ接続だけで使えます')
        extra = args.get('overrides') if name == 'retry_development_job' \
            else args if name in _SUBMIT_TOOLS else None
        if isinstance(extra, dict) and (
                extra.get('auto_promote') or extra.get('remote')):
            raise ValueError('この接続では auto_promote / remote を使えません')
        if name in _JOB_TOOLS:
            self._require_own_job(args.get('id'))
        elif name in _SOURCE_TOOLS or name in _SUBMIT_TOOLS:
            self._require_workspace(args.get('workspace', 'self'))
        elif name in _DELEGATE_TOOLS or name == 'start_work':
            if args.get('workspace') is not None:
                self._require_workspace(args['workspace'])
            elif args.get('files'):
                self._require_workspace('self')
