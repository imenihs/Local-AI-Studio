"""エージェントの登録・認証・失効。

役割: PCごとのエージェント登録と個別失効、トークン検証。
トークンは発行時に一度だけ平文を返し、保存はSHA-256ハッシュのみ。
失効済みでも既存leaseの結果記録だけは受け付ける例外
（authenticate_token_only）は用途を限定し、新規貸出・投入には使わない。
"""
import hmac
import secrets
import uuid

from .protocol import AgentError, _hash_token


class RegistryMixin:
    """AgentServer に組み込む登録・認証まわりのメソッド群。"""

    # -- エージェント登録・認証・失効 --------------------------------------
    def register_agent(self, name):
        """エージェントを登録し、平文トークンをこの一度だけ返す。"""
        name = str(name or '').strip()
        if not name:
            raise AgentError('rejected', 'agent name is required')
        agent_id = 'agent-' + uuid.uuid4().hex[:16]
        token = secrets.token_urlsafe(32)
        now = self._now()
        with self._lock:
            self._db.execute(
                'INSERT INTO agents(agent_id,name,token_hash,created_at)'
                ' VALUES(?,?,?,?)',
                (agent_id, name, _hash_token(token), now))
            self._db.commit()
        return {'agent_id': agent_id, 'name': name, 'token': token,
                'created_at': now}

    def authenticate(self, agent_id, token):
        """トークン検証（定数時間比較）。失効済み・不明なagentは False。"""
        if not agent_id or not token:
            return False
        with self._lock:
            row = self._agent_row(agent_id)
        if row is None or row['revoked_at'] is not None:
            return False
        return hmac.compare_digest(row['token_hash'], _hash_token(str(token)))

    def require_agent(self, agent_id, token):
        if not self.authenticate(agent_id, token):
            raise AgentError('rejected', 'agent authentication failed')
        return agent_id

    def authenticate_token_only(self, agent_id, token):
        # 失効済みでもトークン自体が一致するかだけを見る。結果記録専用:
        # 失効前にleaseしたジョブの結果を終端化するために使う。新規貸出や
        # 投入には使わないこと（それらは authenticate の失効チェック必須）。
        if not agent_id or not token:
            return False
        with self._lock:
            row = self._agent_row(agent_id)
        if row is None:
            return False
        return hmac.compare_digest(row['token_hash'], _hash_token(str(token)))

    def require_agent_for_result(self, agent_id, token):
        if not self.authenticate_token_only(agent_id, token):
            raise AgentError('rejected', 'agent authentication failed')
        return agent_id

    def rename_agent(self, agent_id, name):
        """登録名だけを変更する。トークン・失効状態・ジョブには触れない。

        名前は表示用の呼び名であり、認証は agent_id とトークンで決まるため、
        変更しても対象PC側の設定変更は不要。
        """
        name = str(name or '').strip()
        if not name:
            raise AgentError('rejected', 'agent name is required')
        if len(name) > 128:
            raise AgentError('rejected', 'agent name is too long')
        with self._lock:
            row = self._agent_row(agent_id)
            if row is None:
                raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
            self._db.execute(
                'UPDATE agents SET name=? WHERE agent_id=?', (name, agent_id))
            self._db.commit()
        return {'agent_id': agent_id, 'name': name}

    def revoke_agent(self, agent_id):
        """個別失効。未実行ジョブはキャンセルし、実行中にはキャンセル要求を立てる。"""
        now = self._now()
        with self._cond:
            row = self._agent_row(agent_id)
            if row is None:
                raise AgentError('not_found', 'unknown agent: ' + str(agent_id))
            if row['revoked_at'] is None:
                self._db.execute(
                    'UPDATE agents SET revoked_at=? WHERE agent_id=?',
                    (now, agent_id))
                self._db.execute(
                    "UPDATE agent_jobs SET status='cancelled', updated_at=?"
                    " WHERE agent_id=? AND status='pending'", (now, agent_id))
                self._db.execute(
                    'UPDATE agent_jobs SET cancel_requested=1, updated_at=?'
                    " WHERE agent_id=? AND status IN ('leased','running')",
                    (now, agent_id))
                self._db.commit()
                self._cond.notify_all()
            return {'agent_id': agent_id, 'revoked_at': row['revoked_at'] or now}

    def list_agents(self):
        """登録一覧（ハッシュ・トークンは含めない）。

        heartbeat途絶を検出できるよう、last_seen_at から online と
        stale_seconds（最終確認からの経過秒）を算出して含める。
        online の閾値は lease_seconds の2倍。未接続（last_seen_at が
        無い）・失効済みエージェントは online=False とし、未接続の
        stale_seconds は None とする。
        """
        now = self._now()
        threshold = float(self.lease_seconds) * 2
        with self._lock:
            rows = self._db.execute(
                'SELECT agent_id,name,created_at,revoked_at,last_seen_at,'
                'agent_version FROM agents ORDER BY created_at').fetchall()
        agents = []
        for row in rows:
            agent = dict(row)
            last_seen = row['last_seen_at']
            if last_seen is None:
                agent['stale_seconds'] = None
                agent['online'] = False
            else:
                # 時計のずれで未来時刻になっても負値にはしない。
                stale = max(0.0, now - float(last_seen))
                agent['stale_seconds'] = stale
                agent['online'] = bool(
                    row['revoked_at'] is None and stale <= threshold)
            agents.append(agent)
        return agents
