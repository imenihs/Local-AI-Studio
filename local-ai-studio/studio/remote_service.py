"""外部プロジェクト開発方式 A(SSH) / C(エージェント) / B(GitHub) の統合サービス。

安全上の原則:
- 有効化と権限設定はローカルconfigのみ。MCPからは変更できない。
  Web UIからの設定変更は許可ネットワーク（localhost/LAN/VPN）直接アクセス、
  または admin ユーザセッション（プロキシ経由含む）の場合だけ許可する。
- 初期値はすべて無効。設定がなければ操作は明示的に拒否される。
- 任意シェルは提供せず、固定操作だけを公開する。
- 未実施・失敗を成功として返さない。
"""
from pathlib import Path

from .agent_server import AgentServer, AgentError
from .github_source import GitHubSource, GitHubSourceConfig
from .remote_ops import AuditLog, FilePayload, OpRequest, standard_plan
from .retention import (DEFAULT_AUDIT_RETENTION_DAYS,
                        DEFAULT_WORKTREE_RETENTION_DAYS)
from .ssh_executor import SshExecutor, SshTargetConfig
from .test_runner import host_execution_enabled


class RemoteService:
    """config の development.remote を読み、A/C/B の入口を一箇所に集約する。"""

    def __init__(self, base, config):
        self.base = Path(base)
        self.config = config or {}
        dev = self.config.get('development', {}) if isinstance(self.config, dict) else {}
        self.remote = dev.get('remote', {}) if isinstance(dev, dict) else {}
        if not isinstance(self.remote, dict):
            self.remote = {}
        self._ssh = {}
        self._github = {}
        self._agent_server = None

    # --- 状態確認（秘密情報は出さない） ---
    def status(self):
        ssh = self.remote.get('ssh_targets', {})
        github = self.remote.get('github_sources', {})
        agent = self.remote.get('agent', {})
        return {
            'ssh_enabled': bool(self.remote.get('allow_ssh', False)),
            'ssh_targets': sorted(ssh) if isinstance(ssh, dict) else [],
            'agent_enabled': bool(agent.get('enabled', False)) if isinstance(agent, dict) else False,
            'agents': self._agents(),
            'github_enabled': bool(self.remote.get('allow_github_source', False)),
            'github_sources': sorted(github) if isinstance(github, dict) else [],
            'audit_retention_days': self.remote.get(
                'audit_retention_days', DEFAULT_AUDIT_RETENTION_DAYS),
            'worktree_retention_days': self.remote.get(
                'worktree_retention_days', DEFAULT_WORKTREE_RETENTION_DAYS),
            'host_test_execution_enabled': host_execution_enabled(self.config),
            'permissions_editable_via_api': False,
            'settings_editable_via': 'allowed_network_or_admin_session_web_ui',
        }

    def _agents(self):
        # 状態確認で空DBを作らないよう、既存DBがある場合だけ一覧を返す。
        agent = self.remote.get('agent', {})
        db_path = (agent.get('db_path') if isinstance(agent, dict) else None) or str(self.base.parent / 'runtime' / 'agent-server.sqlite3')
        if self._agent_server is None and not Path(db_path).is_file():
            return []
        try:
            return self.agent_server_for_admin().list_agents()
        except Exception as e:  # 状態確認で全体を落とさない
            return [{'error': str(e)[:500]}]

    def _agent_enabled(self):
        agent = self.remote.get('agent', {})
        return isinstance(agent, dict) and bool(agent.get('enabled', False))

    # --- A: SSH ---
    def ssh_executor(self, target):
        if not self.remote.get('allow_ssh', False):
            raise ValueError('SSH方式は無効です。ローカルconfigの development.remote.allow_ssh を有効化してください')
        targets = self.remote.get('ssh_targets', {})
        if not isinstance(targets, dict) or target not in targets:
            raise ValueError(f'未登録のSSHターゲットです: {target}')
        if target not in self._ssh:
            data = dict(targets[target])
            # 有効化はローカルconfigの allow_ssh とターゲット個別 allowed の両方が必要。
            data['allowed'] = bool(data.get('allowed', False))
            audit_path = self.base.parent / 'runtime' / 'remote-audit.jsonl'
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            self._ssh[target] = SshExecutor(
                SshTargetConfig.from_dict(target, data),
                audit=AuditLog(audit_path, retention_days=self.remote.get(
                    'audit_retention_days', DEFAULT_AUDIT_RETENTION_DAYS)))
        return self._ssh[target]

    def ssh_operation(self, target, operation, params=None, job_id=None, base_sha=None, files=None):
        executor = self.ssh_executor(target)
        request = OpRequest(operation=operation, job_id=job_id, base_sha=base_sha,
                            params=params or {}, files=[f if isinstance(f, FilePayload) else FilePayload(**f) for f in (files or [])])
        return executor.execute(request).to_dict()

    def ssh_plan(self, target, job_id, files, profile=None, base_sha=None):
        # dry-run: 何も送信せず、実行予定の操作列と影響範囲だけを返す。
        executor = self.ssh_executor(target)
        return executor.standard_plan(job_id, files, profile=profile, base_sha=base_sha).to_dict()

    # --- C: エージェント ---
    def agent_server(self):
        if not self._agent_enabled():
            raise ValueError('エージェント方式は無効です。ローカルconfigの development.remote.agent.enabled を有効化してください')
        if self._agent_server is None:
            agent = self.remote.get('agent', {})
            db_path = agent.get('db_path') or str(self.base.parent / 'runtime' / 'agent-server.sqlite3')
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            self._agent_server = AgentServer(db_path, lease_seconds=int(agent.get('lease_seconds', 120)))
        return self._agent_server

    def reload(self, config):
        """設定保存後に新しいconfigを反映する（再起動なしで効かせる）。

        SSH/GitHubのキャッシュは捨てて次回構築し直す。エージェントDBの
        場所やleaseが変わった場合だけサーバーを作り直す。
        """
        old_agent = self.remote.get('agent', {}) if isinstance(self.remote, dict) else {}
        self.config = config or {}
        dev = self.config.get('development', {}) if isinstance(self.config, dict) else {}
        self.remote = dev.get('remote', {}) if isinstance(dev, dict) else {}
        if not isinstance(self.remote, dict):
            self.remote = {}
        self._ssh = {}
        self._github = {}
        new_agent = self.remote.get('agent', {})
        if isinstance(new_agent, dict) and (
                new_agent.get('db_path') != old_agent.get('db_path')
                or new_agent.get('lease_seconds', 120) != old_agent.get('lease_seconds', 120)):
            if self._agent_server is not None:
                try:
                    self._agent_server.close()
                except Exception:
                    pass
                self._agent_server = None
        return self.status()

    def agent_server_for_admin(self):
        """登録・失効用の入口。有効化前でも準備できるよう enabled を問わない。

        呼び出し側（Web UI設定API）で許可ネットワーク／adminセッション限定を保証すること。
        ジョブ投入などの実行系は従来どおり enabled が必須。
        """
        if self._agent_server is None:
            agent = self.remote.get('agent', {})
            if not isinstance(agent, dict):
                agent = {}
            db_path = agent.get('db_path') or str(self.base.parent / 'runtime' / 'agent-server.sqlite3')
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            self._agent_server = AgentServer(db_path, lease_seconds=int(agent.get('lease_seconds', 120)))
        return self._agent_server

    def agent_register(self, name):
        # 平文トークンはこの戻り値で一度だけ返す。保存はハッシュのみ。
        return self.agent_server_for_admin().register_agent(name)

    def agent_revoke(self, agent_id):
        return self.agent_server_for_admin().revoke_agent(agent_id)

    def agent_list(self):
        return self.agent_server_for_admin().list_agents()

    def agent_submit(self, agent_id, operation, args=None, operation_id=None):
        return self.agent_server().submit_job(agent_id, operation, args or {}, operation_id=operation_id)

    def agent_jobs(self, agent_id=None, status=None, limit=50):
        return self.agent_server().list_jobs(agent_id=agent_id, status=status, limit=limit)

    def agent_cancel(self, job_id):
        return self.agent_server().request_cancel(job_id)

    # --- B: GitHub ---
    def github_source(self, name):
        if not self.remote.get('allow_github_source', False):
            raise ValueError('GitHub方式は無効です。ローカルconfigの development.remote.allow_github_source を有効化してください')
        sources = self.remote.get('github_sources', {})
        if not isinstance(sources, dict) or name not in sources:
            raise ValueError(f'未登録のGitHubソースです: {name}')
        if name not in self._github:
            data = dict(sources[name])
            data.setdefault('enabled', True)
            # worktree保持日数: ソース個別指定が無ければ全体設定を使う。
            data.setdefault('worktree_retention_days', self.remote.get(
                'worktree_retention_days', DEFAULT_WORKTREE_RETENTION_DAYS))
            # 取得コードの実行は既存の二重opt-inが揃ったときだけ許可する。
            data['allow_check_execution'] = bool(
                data.get('allow_check_execution', False)) and host_execution_enabled(self.config)
            if not data.get('verification_record_path'):
                record = self.base.parent / 'runtime' / f'github-verifications-{name}.json'
                record.parent.mkdir(parents=True, exist_ok=True)
                data['verification_record_path'] = str(record)
            if not data.get('exit_record_path'):
                record = self.base.parent / 'runtime' / f'github-exit-{name}.json'
                record.parent.mkdir(parents=True, exist_ok=True)
                data['exit_record_path'] = str(record)
            self._github[name] = GitHubSource(GitHubSourceConfig(**data))
        return self._github[name]

    def github_verify(self, name, sha, job_id, profile='default'):
        """指定SHAを取得し、独立worktreeで固定チェックを実行して結果を紐付ける。"""
        source = self.github_source(name)
        fetched = source.fetch_sha(sha)
        source.create_worktree(sha, job_id)
        result = source.run_checks_in_worktree(job_id, profile=profile, expected_sha=sha)
        return {'fetch': fetched, 'verification': result}

    # --- B: 出口実行（固定作業ブランチ1本） ---
    # 書き込み可否はソース設定 allow_github_write と confirm で決まる。
    # ここでは入口を集約するだけで、権限を広げる変換はしない。
    def github_exit_status(self, name, job_id=None, profile='default'):
        return self.github_source(name).exit_status(job_id, profile)

    def github_create_branch(self, name, base_sha, job_id,
                             confirm=False, dry_run=False):
        return self.github_source(name).create_work_branch(
            base_sha, job_id, confirm=confirm, dry_run=dry_run)

    def github_create_pr(self, name, sha, job_id, title, body='',
                         profile='default', confirm=False, dry_run=False):
        return self.github_source(name).create_pull_request(
            sha, job_id, title, body, profile=profile,
            confirm=confirm, dry_run=dry_run)

    def github_merge_pr(self, name, pr_number, sha, job_id,
                        profile='default', method='merge',
                        confirm=False, dry_run=False):
        return self.github_source(name).merge_pull_request(
            pr_number, sha, job_id, profile=profile, method=method,
            confirm=confirm, dry_run=dry_run)

    def github_delete_branch(self, name, sha=None, job_id=None,
                             confirm=False, dry_run=False):
        return self.github_source(name).delete_work_branch(
            sha, job_id, confirm=confirm, dry_run=dry_run)
