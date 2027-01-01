# -*- coding: utf-8 -*-
"""エージェントでつないだPCのソースを、チャットから読む（実行能力設計 §131、J-07）。

道具と判定はSSHと同じものを使う（chat_ssh_tools・chat_agent）。ここでは、対象の
一覧を作り、1つの操作を頼んで待ち、返事をSSHと同じ形にそろえる。読むだけで、
変更と実行は頼まない。受け取った中身は、Studio のDBに残さない。
"""
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from .agent_server.queue import READING
from .remote_ops import AuditLog
from .retention import DEFAULT_AUDIT_RETENTION_DAYS

READS = ('read_instructions', 'list_files', 'read_files', 'read_file_page',
         'search_text')
# チャットの道具1回の上限（30秒）より短くし、理由を返せるようにする。
WAIT_SECONDS = 25
# エージェントは、頼みが無い間、5秒の間を置いて見に来る。
PROBE_SECONDS = 6
KNOWN_SECONDS = 600


def split(target):
    """「番号/作業フォルダー」を分ける。"""
    agent_id, slash, workspace = str(target or '').partition('/')
    return agent_id, workspace if slash else ''


def _as_ssh(operation, data):
    """返事の項目を、SSHの固定操作と同じ名前にする。"""
    if operation == 'read_instructions':
        return {'files': data.get('instructions') or []}
    if operation == 'search_text':
        return {**{k: v for k, v in data.items() if k != 'hits'},
                'matches': data.get('hits') or []}
    if operation == 'read_file_page':
        return {**data, 'content': data.get('text') or ''}
    return data


class AgentReading:
    def __init__(self, service):
        self.service = service
        self._known = {}  # 番号 -> (覚えた時刻, [作業フォルダーの名前])
        self._lock = threading.Lock()
        self._audit = None

    # --- 対象の一覧 -----------------------------------------------------------
    def _agents(self):
        return [a for a in self.service.agent_server().list_agents()
                if a.get('revoked_at') is None]

    def _workspaces(self, agent):
        """作業フォルダーの名前。分からなければ None。"""
        agent_id = agent['agent_id']
        with self._lock:
            at, names = self._known.get(agent_id, (None, None))
        if not agent.get('online') or (
                at is not None and time.monotonic() - at < KNOWN_SECONDS):
            return names
        result = self._ask(agent_id, 'probe', {}, PROBE_SECONDS)
        found = result['data'].get('workspaces') \
            if result['status'] == 'succeeded' else None
        if not isinstance(found, dict):
            agent['online'] = False  # 電源を切った直後は、まだ online と出る
            return names
        names = [n for n, state in found.items()
                 if isinstance(state, dict) and state.get('exists')]
        with self._lock:
            self._known[agent_id] = (time.monotonic(), names)
        return names

    def targets(self):
        """チャットで選ぶ対象。つながっていないPCも、選べない状態で出す。"""
        if not self.service._agent_enabled():
            return []
        agents = self._agents()
        if not agents:
            return []
        with ThreadPoolExecutor(min(8, len(agents))) as pool:
            names = list(pool.map(self._workspaces, agents))
        found = []
        for agent, workspaces in zip(agents, names):
            usable = bool(agent.get('online'))
            found += [{'value': '%s/%s' % (agent['agent_id'], name),
                       'label': '%s / %s' % (agent['name'], name),
                       'usable': usable} for name in workspaces or []]
            if not workspaces:
                found.append({'value': agent['agent_id'],
                              'label': agent['name'], 'usable': False})
        return found

    def _find(self, target):
        agent_id, workspace = split(target)
        if not self.service._agent_enabled() or not workspace:
            return None
        return next((a for a in self._agents()
                     if a['agent_id'] == agent_id), None)

    def available(self, target):
        """登録されていて、失効していないか。つながっているかは見ない。"""
        return self._find(target) is not None

    def label(self, target):
        """画面とモデルに見せる名前。"""
        agent = self._find(target)
        return '%s / %s' % (agent['name'], split(target)[1]) \
            if agent else str(target)

    # --- 読取 -----------------------------------------------------------------
    def read(self, target, operation, params=None):
        """読む操作を1つ頼み、SSHの固定操作と同じ形の結果を返す。"""
        if operation not in READS:
            raise ValueError('エージェントでつないだPCでは、読む操作だけ'
                             '使えます: %s' % operation)
        agent = self._find(target)
        if agent is None:
            raise ValueError('選んだPCは、登録されていないか、失効しています')
        if not agent.get('online'):
            raise ValueError('「%s」がつながっていません。PCの電源と、'
                             'エージェントが動いているかを確かめてください'
                             % agent['name'])
        args = {k: v for k, v in (params or {}).items() if v is not None}
        if 'paths' in args:
            args['files'] = args.pop('paths')
        args['workspace'] = split(target)[1]
        # 先に書く。監査に残せないなら、読みに行かない（J-03）。
        self._record('started', target, operation)
        started = time.monotonic()
        result = self._ask(agent['agent_id'], operation, args, WAIT_SECONDS,
                           agent['name'])
        self._record('finished', target, operation, status=result['status'],
                     duration_ms=int((time.monotonic() - started) * 1000),
                     detail=result['error_message'])
        return {**result, 'target': target, 'impact': 'read'}

    def _ask(self, agent_id, operation, args, seconds, name=''):
        server = self.service.agent_server()
        job = server.submit_job(agent_id, operation, args,
                                operation_id=READING + uuid.uuid4().hex,
                                # Studio が途中で落ちても、後から動かさない。
                                expires_in_seconds=seconds + 5)
        try:
            job = server.wait_result(job['job_id'], seconds)
            if job['status'] not in ('done', 'failed', 'cancelled'):
                # 頼んだまま残すと、次につながったときに動く。
                busy = server.busy(agent_id)
                server.request_cancel(job['job_id'])
                message = (
                    f'「{name}」が別の操作を動かしているため、読めませんでした。'
                    '終わってから、もう一度頼んでください' if busy else
                    f'「{name}」から{seconds}秒返事がありません。PCの電源と、'
                    'エージェントが動いているかを確かめてください')
                return {'status': 'timeout', 'data': {},
                        'error_message': message}
            result = self.service._normalize_agent_result(operation, job)
        finally:
            server.forget_reading(job['job_id'])
        if 'unknown operation' in str(result['error_message']):
            result['error_message'] = (
                '「%s」のエージェントが古く、この操作を知りません。'
                '/remote でファイルを作り直し、配布し直してください' % name)
        return {'status': result['status'],
                'error_message': result['error_message'],
                'data': _as_ssh(operation, result['data'])}

    def _record(self, event, target, operation, **details):
        """監査に残す。読んだ中身と探した言葉は書かない。"""
        if self._audit is None:
            self._audit = AuditLog(
                self.service.base.parent / 'runtime' / 'remote-audit.jsonl',
                retention_days=self.service.remote.get(
                    'audit_retention_days', DEFAULT_AUDIT_RETENTION_DAYS))
        self._audit.record(event, operation, target='agent:' + str(target),
                           **details)
