"""外部プロジェクト開発方式 A(SSH) / C(エージェント) / B(GitHub) の統合サービス。

安全上の原則:
- 有効化と権限設定はローカルconfigのみ。MCPからは変更できない。
  Web UIからの設定変更は許可ネットワーク（localhost/LAN/VPN）直接アクセス、
  または admin ユーザセッション（プロキシ経由含む）の場合だけ許可する。
- 初期値はすべて無効。設定がなければ操作は明示的に拒否される。
- 任意シェルは提供せず、固定操作だけを公開する。
- 未実施・失敗を成功として返さない。
"""
import asyncio
import time
import base64
from pathlib import Path

from .agent_reading import AgentReading
from .agent_server import AgentServer, AgentError
from .agent_server.queue import READING
from . import agent_bundle
from .github_source import GitHubSource, GitHubSourceConfig
from .remote_ops import AuditLog, FilePayload, OpRequest, standard_plan
from .retention import (DEFAULT_AUDIT_RETENTION_DAYS,
                        DEFAULT_WORKTREE_RETENTION_DAYS)
from .ssh_executor import SshExecutor, SshTargetConfig
from .target_descriptor import (DESCRIPTOR_VERSION,
                                build_target_descriptors)
from .permission_status import effective_permission, permission_status
from .test_runner import host_execution_enabled

# エージェントの1操作を待つ長さ。過ぎた操作は、あとから動かさない。
AGENT_WAIT_SECONDS = 900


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
        # チャットからの読取（§131）。
        self.agent_reading = AgentReading(self)
        # 隔離した調査コマンド（AK）。integration が組み立てて束縛する。
        self.isolated = None
        # 判断の済んだ候補の写しの片づけ（I-03）。app が組み立てて束縛する。
        self.copies = None

    # --- 状態確認（秘密情報は出さない） ---
    def status(self):
        ssh = self.remote.get('ssh_targets', {})
        github = self.remote.get('github_sources', {})
        agent = self.remote.get('agent', {})
        result = {
            'ssh_enabled': effective_permission(self.config.get('development', {}) if isinstance(self.config, dict) else {}, 'allow_ssh', self.remote.get('allow_ssh', False)),
            'ssh_targets': sorted(ssh) if isinstance(ssh, dict) else [],
            'agent_enabled': bool(agent.get('enabled', False)) if isinstance(agent, dict) else False,
            'agents': self._agents(),
            'github_enabled': effective_permission(self.config.get('development', {}) if isinstance(self.config, dict) else {}, 'allow_github_source', self.remote.get('allow_github_source', False)),
            'github_sources': sorted(github) if isinstance(github, dict) else [],
            'audit_retention_days': self.remote.get(
                'audit_retention_days', DEFAULT_AUDIT_RETENTION_DAYS),
            'worktree_retention_days': self.remote.get(
                'worktree_retention_days', DEFAULT_WORKTREE_RETENTION_DAYS),
            'host_test_execution_enabled': host_execution_enabled(self.config),
            'permissions': permission_status(self.config),
            'permissions_editable_via_api': False,
            'settings_editable_via': 'allowed_network_or_admin_session_web_ui',
        }
        # 対象・環境の能力表示統一（E/V、委任と調査の設計 §26）。
        # 既存フィールドは互換のため残し、同じ形の対象一覧を足す。
        dev = self.config.get('development', {}) if isinstance(
            self.config, dict) else {}
        workspaces = dev.get('workspaces', {}) if isinstance(dev, dict) else {}
        result['isolated_exec'] = self.isolated.status() \
            if self.isolated is not None else None
        result['candidate_copies'] = self.copies.status() \
            if self.copies is not None else None
        result['descriptor_version'] = DESCRIPTOR_VERSION
        result['targets'] = build_target_descriptors(
            result, workspaces=sorted(workspaces)
            if isinstance(workspaces, dict) else (),
            isolated=result['isolated_exec'])
        return result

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
        if not effective_permission(self.config.get('development', {}) if isinstance(self.config, dict) else {}, 'allow_ssh', self.remote.get('allow_ssh', False)):
            raise ValueError('SSH方式は無効です。ローカルconfigの development.remote.allow_ssh を有効化してください')
        targets = self.remote.get('ssh_targets', {})
        if not isinstance(targets, dict) or target not in targets:
            raise ValueError(f'未登録のSSHターゲットです: {target}')
        if target not in self._ssh:
            data = dict(targets[target])
            # 有効化はローカルconfigの allow_ssh とターゲット個別 allowed の両方が必要。
            data['allowed'] = bool(data.get('allowed', False))
            # worktree保持日数: ターゲット個別指定が無ければ全体設定、
            # それも無ければ既定7日。不正値は SshTargetConfig が明示
            # エラーにする（黙って既定値へ倒さない）。
            data.setdefault('worktree_retention_days', self.remote.get(
                'worktree_retention_days', DEFAULT_WORKTREE_RETENTION_DAYS))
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

    def agent_register_bundle(self, name, server_url, workspaces,
                              test_profiles=None,
                              poll_interval_seconds=None,
                              heartbeat_interval_seconds=None):
        """登録と配置バンドル生成を一体で行う。

        入力は登録前に検証し、生成に失敗したら登録を取り消す
        （平文トークンが一度しか出ないため、トークン不明の孤児
        エージェントを残さない）。トークンはバンドル内設定にだけ
        入り、戻り値の他フィールド・監査へは出さない。
        """
        validated = agent_bundle.validate_bundle_inputs(
            server_url, workspaces, test_profiles,
            poll_interval_seconds, heartbeat_interval_seconds)
        registered = self.agent_register(name)
        try:
            files, manifest = agent_bundle.build_bundle_files(
                registered['agent_id'], registered['token'], validated)
            data = agent_bundle.bundle_zip_bytes(files)
        except Exception:
            # 生成失敗時は登録を失効して孤児を残さない。
            try:
                self.agent_revoke(registered['agent_id'])
            except Exception:
                pass
            raise
        return {'agent_id': registered['agent_id'],
                'name': registered['name'],
                'created_at': registered['created_at'],
                'bundle_filename': agent_bundle.bundle_filename(
                    registered['agent_id']),
                'bundle_base64': base64.b64encode(data).decode('ascii'),
                'manifest': manifest}

    def agent_revoke(self, agent_id):
        return self.agent_server_for_admin().revoke_agent(agent_id)

    def agent_rename(self, agent_id, name):
        # 名前変更は登録・失効と同じ管理入口（呼び出し側でゲート保証）。
        return self.agent_server_for_admin().rename_agent(agent_id, name)

    def agent_list(self):
        return self.agent_server_for_admin().list_agents()

    def agent_submit(self, agent_id, operation, args=None, operation_id=None):
        # つながらないまま残すと、次に対象PCを起動したとき、頼んだ人が忘れた
        # 操作が動く。待つ長さは、ジョブの中の1操作と同じにする。
        if str(operation_id or '').startswith(READING):
            raise ValueError('この操作IDは、チャットの読取だけが使います')
        return self.agent_server().submit_job(
            agent_id, operation, args or {}, operation_id=operation_id,
            expires_in_seconds=AGENT_WAIT_SECONDS)

    def agent_jobs(self, agent_id=None, status=None, limit=50):
        return self.agent_server().list_jobs(agent_id=agent_id, status=status, limit=limit)

    def agent_cancel(self, job_id):
        return self.agent_server().request_cancel(job_id)

    def agent_resource_ids(self):
        """§65: DB登録agent全件（失効済み含む）の資源IDと読取失敗。

        状態確認で空DBを作らない。読取失敗は診断を落とさず
        (ids, error) で返し、拒否設定がある場合の安全側判定は
        共通判定側で行う。
        """
        agents = self._agents()
        ids = ['agent:' + str(a['agent_id']) for a in agents
               if isinstance(a, dict) and a.get('agent_id')]
        error = next((str(a['error']) for a in agents
                      if isinstance(a, dict) and a.get('error')), None)
        return ids, error

    def agent_job_agent_id(self, job_id):
        """§65: 取消用にjob_idからagent_idを解決する。

        未知ジョブ・DB無しは (None, None) で従来エラー経路を
        変えない。読取失敗は (None, error) で返す。
        """
        agent = self.remote.get('agent', {})
        db_path = (agent.get('db_path') if isinstance(agent, dict)
                   else None) or str(
                       self.base.parent / 'runtime'
                       / 'agent-server.sqlite3')
        if self._agent_server is None and not Path(db_path).is_file():
            return None, None
        try:
            return self.agent_server_for_admin().job_agent_id(job_id), None
        except Exception as e:
            return None, str(e)[:500]

    # --- ジョブ本体への固定操作列組み込み（A/C共通の実行口） ---
    # 開発ジョブは方式によらずこの2口だけを使う。操作列の順序と
    # 合格判定は jobs/remote_verify.py 側で固定し、ここは対象の
    # 検証と1操作の転送・結果正規化だけを担う。
    def validate_remote_job(self, spec):
        """ジョブ用remote指定を設定に対して検証する。

        無効・未登録・未許可・（SSHでは）プロファイル未登録は明示
        エラーにする。エージェント側プロファイルは対象PCの設定内に
        しか無いためサーバでは存在確認できず、run_checks で
        unavailable として明示失敗になる（合格にはならない）。
        """
        method = spec.get('method')
        if method == 'ssh':
            if not effective_permission(self.config.get('development', {}) if isinstance(self.config, dict) else {}, 'allow_ssh', self.remote.get('allow_ssh', False)):
                raise ValueError(
                    'SSH方式は無効です。ローカルconfigの '
                    'development.remote.allow_ssh を有効化してください')
            targets = self.remote.get('ssh_targets', {})
            if not isinstance(targets, dict) or spec.get('target') not in targets:
                raise ValueError(f"未登録のSSHターゲットです: {spec.get('target')}")
            data = dict(targets[spec['target']])
            data['allowed'] = bool(data.get('allowed', False))
            # 構築時点で接続先・プロファイル定義まで検証する（接続はしない）。
            config = SshTargetConfig.from_dict(spec['target'], data)
            if not config.allowed:
                raise ValueError(
                    f"SSHターゲット {spec['target']} は allowed=false です。"
                    'ローカルconfigで明示許可してください')
            if spec.get('profile') not in config.test_profiles:
                raise ValueError(
                    f"SSHターゲット {spec['target']} に固定テスト"
                    f"プロファイル {spec.get('profile')} が未登録です"
                    f"（登録済み: {sorted(config.test_profiles)}）")
            return {**spec, 'profile_validation': 'server_config'}
        if method == 'agent':
            server = self.agent_server()  # 無効なら明示エラー
            agents = {a['agent_id']: a for a in server.list_agents()}
            agent = agents.get(spec.get('target'))
            if agent is None:
                raise ValueError(f"未登録のエージェントです: {spec.get('target')}")
            if agent.get('revoked_at') is not None:
                raise ValueError(f"失効済みエージェントです: {spec.get('target')}")
            return {**spec, 'profile_validation': 'client_side'}
        raise ValueError('remote.method must be one of: ssh, agent')

    async def execute_remote_job_operation(self, spec, operation_id,
                                           operation, payload,
                                           timeout_seconds=None):
        """固定操作を1件実行し、方式によらない結果dictへ正規化する。

        operation_id はジョブID＋操作名で固定され、エージェント方式
        では同一ID・同一内容の再投入が既存結果を返す冪等キーになる。
        """
        self.validate_remote_job(spec)
        if spec['method'] == 'ssh':
            return await self._execute_ssh_job_operation(
                spec, operation, payload)
        return await self._execute_agent_job_operation(
            spec, operation_id, operation, payload, timeout_seconds)

    async def _execute_ssh_job_operation(self, spec, operation, payload):
        executor = self.ssh_executor(spec['target'])
        params = {}
        files = None
        if operation in ('read_instructions', 'read_files'):
            params = {'paths': list(payload.get('paths') or [])}
        elif operation == 'run_checks':
            params = {'profile': payload.get('profile')}
        elif operation == 'apply_files':
            files = payload.get('files') or []
        request = OpRequest(
            operation=operation, job_id=payload.get('job_id'),
            base_sha=payload.get('base_sha'), params=params,
            files=[f if isinstance(f, FilePayload) else FilePayload(**f)
                   for f in (files or [])])
        try:
            result = await asyncio.to_thread(executor.execute, request)
        except asyncio.CancelledError:
            # 実行中スレッドへ停止を伝え、キャンセル自体は伝播する。
            executor.cancel()
            raise
        return result.to_dict()

    @staticmethod
    def _agent_args(operation, payload):
        """共通payloadをクライアントエージェントの引数形式へ写す。"""
        workspace = payload.get('workspace')
        worktree_id = payload.get('job_id')
        if operation == 'probe':
            return {}
        if operation == 'repo_state':
            return {'workspace': workspace} if workspace else {}
        if operation == 'read_instructions':
            args = {'files': list(payload.get('paths') or [])}
            if workspace:
                args['workspace'] = workspace
            return args
        if operation == 'create_worktree':
            args = {'worktree_id': worktree_id,
                    'base_sha': payload.get('base_sha')}
            if workspace:
                args['workspace'] = workspace
            return args
        if operation == 'apply_files':
            return {'worktree_id': worktree_id, 'files': [
                {'path': f['path'], 'content': f['content'],
                 'expected_sha256': f.get('expected_sha256'),
                 'must_not_exist': bool(f.get('expect_absent'))}
                for f in payload.get('files') or []]}
        if operation == 'run_checks':
            return {'worktree_id': worktree_id,
                    'profile': payload.get('profile')}
        if operation == 'remove_worktree':
            # 自分が作った隔離worktreeの破棄。候補変更でdirtyなため
            # force が必要（SSH側の remove --force と同じ扱い）。
            return {'worktree_id': worktree_id, 'force': True}
        return {'worktree_id': worktree_id}

    @staticmethod
    def _normalize_agent_result(operation, job):
        """エージェント結果を共通の状態語彙へ写す。未実施を成功にしない。"""
        result = job.get('result') or {}
        data = result.get('data') if isinstance(
            result.get('data'), dict) else {}
        error = result.get('error') or {}
        kind = error.get('kind')
        if result.get('ok'):
            status, error_kind = 'succeeded', None
        elif kind == 'timeout':
            status, error_kind = 'timeout', 'timeout'
        elif kind == 'cancelled':
            status, error_kind = 'cancelled', 'cancelled'
        elif kind == 'unavailable':
            # プロファイル未登録等、検査が実行されていない場合。
            status, error_kind = 'not_executed', 'refused'
        elif kind in ('rejected', 'not_found', 'conflict'):
            status = 'refused'
            error_kind = ('base_mismatch' if kind == 'conflict'
                          else 'refused')
        else:
            status, error_kind = 'failed', 'remote_error'
        return {'operation': operation, 'status': status,
                'exit_code': data.get('exit_code'),
                'duration_ms': None,
                'target_sha': data.get('head') or data.get('base_sha'),
                'file_hashes': {}, 'log': data.get('log_excerpt') or '',
                'log_truncated': bool(data.get('log_truncated')),
                'error_kind': error_kind,
                'error_message': error.get('message'),
                'data': data, 'agent_job_id': job.get('job_id')}

    async def _execute_agent_job_operation(self, spec, operation_id,
                                           operation, payload,
                                           timeout_seconds):
        server = self.agent_server()
        args = self._agent_args(operation, payload)
        wait = max(1.0, float(timeout_seconds if timeout_seconds is not None
                              else AGENT_WAIT_SECONDS))
        # Studio が途中で落ちても、期限を過ぎた操作は動かない。
        job = server.submit_job(spec['target'], operation, args,
                                operation_id=operation_id,
                                expires_in_seconds=wait)
        deadline = time.monotonic() + wait
        try:
            while job['status'] not in ('done', 'failed', 'cancelled'):
                if time.monotonic() >= deadline:
                    # 期限切れはキャンセル要求を出して timeout と明示。
                    # 実行済みかどうか不明な操作を成功とは言わない。
                    try:
                        server.request_cancel(job['job_id'])
                    except Exception:
                        pass
                    return {'operation': operation, 'status': 'timeout',
                            'exit_code': None, 'duration_ms': None,
                            'target_sha': None, 'file_hashes': {},
                            'log': '', 'log_truncated': False,
                            'error_kind': 'timeout',
                            'error_message': 'agent operation timed out; '
                                             'cancellation requested',
                            'data': {}, 'agent_job_id': job['job_id']}
                await asyncio.sleep(0.2)
                job = server.get_job(job['job_id'])
        except asyncio.CancelledError:
            try:
                server.request_cancel(job['job_id'])
            except Exception:
                pass
            raise
        return self._normalize_agent_result(operation, job)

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
