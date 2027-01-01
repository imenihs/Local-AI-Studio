# -*- coding: utf-8 -*-
"""チャットエージェント段階1〜3: 読み取り・候補編集・テスト・承認・実行系。

設計は docs/設計/確定設計/チャットエージェント設計.md。ここはツール定義・権限判定・実行の
薄い層で、実処理は既存の jobs / git / grants / remote / promotion /
test_runner へ委譲する。新しい実行経路・権限体系は作らない:

- admin ユーザーと共有資格（従来互換）は読み取り全種＋ジョブ投入＋
  候補の承認（正式反映）。operator は割当済みワークスペースと本人の
  ジョブだけ。投入・候補編集・テスト実行・再試行は既存の家族限定
  解禁と同じく実行前確認必須で、auto_promote / remote は引数自体が
  存在しない。operator に正式反映は開かない。
- 候補編集は決定的パッチ経路（mode=deterministic_patch、候補方式）
  のみ。実ソースの直接書き換えはどのツールでも行わない。
- テスト実行は候補スナップショットに対する固定テストプロファイル
  （名前指定のみ）か関係回帰のみ。任意コマンドは受け付けない。
  ホスト実行の二重オプトイン・資源上限は test_runner 側の既存判定。
- 承認・却下は confirmation_required → 画面の承認ボタンの2段階（§72）。
  会話の文面やモデルの confirm=true では成立しない。要求は300秒で
  失効し、引数全体・候補差分に束縛され、承認後にサーバが保持した内容を
  1回だけ実行する（studio/approvals.py）。正式反映は既存
  promotion（diff_hash 一致必須）を通し、検証失敗候補は反映しない。
  auto_promote は無承認自動反映のゲートであり、手動承認経路では
  使わない（迂回もしない）。
- chat ロールには読み取りも含めて一切開かない（従来どおり）。
- 段階3: SSH 固定操作（remote_ops の固定操作のみ、任意コマンドなし）と
  git 実行系（commit/fetch/pull/push、既存 git_tools 経由のみ、force・
  remote・ref 指定の引数自体が無い）を admin・共有資格だけに開く。
  operator は既存の家族限定方針どおり git/remote 閉鎖のまま。
  読み取り系 SSH 操作は即時実行し、実行系・破壊的操作は承認・却下と
  同じ承認要求（画面の承認ボタン）を通す。実行は背景
  スレッドで進み、結果・失敗理由は get_execution_result と完了通知
  ポーリングでチャットへ流れる。監査は SSH executor の既存監査に加え、
  チャット経由の確認提示・実行開始・終了を同じ監査ログへ残す
  （記録できない場合は実行しない fail-closed）。エージェント固定操作
  （C方式）は有効化が範囲外のため開かない。候補削除も開かない。

実行結果は例外でなく dict で返す（失敗は {'error': ...}）。呼び出し側
（engine のツールループ）がモデルへ戻し、モデルが説明・再試行できる。
"""
import json
import threading
from pathlib import Path

from .approval_context import ApprovalNeeded, approved_operation, is_approved
from .chat_agent_confirmation import ApprovedTurn, ConfirmationMixin
from .chat_agent_context import ContextMixin
from .chat_agent_decision import CandidateDecisionMixin
from .chat_agent_definitions import (ADMIN_ONLY_TOOLS, ALL_TOOLS,
                                     OPERATOR_TOOLS, SSH_OPERATIONS,
                                     SSH_PARAM_KEYS, SSH_READ_OPERATIONS,
                                     SSH_WRITE_OPERATIONS, SYSTEM_GUIDANCE,
                                     TOOL_DEFINITIONS, _B, _I, _S, _schema,
                                     access_level, allowed_tool_names,
                                     chat_agent_config, parse_tool_call,
                                     tool_definitions)
from .chat_agent_execution import ExecutionMixin
from .chat_agent_jobs import JobSubmitMixin
from .chat_agent_tests import CandidateTestsMixin
from . import candidate_check, chat_ssh_tools
from .candidate_contract import CHAT
from .edit_mismatch import EditMismatch
from .jobs.paths import JobInProgress
from .line_numbers import clean_arguments
from .tool_pages import fit as fit_page
from .git_targets import judge_git
from .hidden_rows import hidden_check
from .isolated_runs import CHAT_NOTE, wants_background, with_hint
from .works import Works
from .capability_registry import (authorize_both, authorize_operation,
                                  lookup_alias,
                                  resource_ids_for_alias,
                                  resource_ids_for_job_request)

# 機能分割後も既存 import（engine・integration・tests 等）がそのまま
# 使えるよう、公開シンボルはこのモジュールから再 export する。
# 実体は chat_agent_definitions と各 mixin にあり、ここは接続・権限の
# 実判定・要約・ツール振り分けと状態保持だけを持つ。
__all__ = [
    'ADMIN_ONLY_TOOLS', 'ALL_TOOLS', 'OPERATOR_TOOLS', 'SSH_OPERATIONS',
    'SSH_PARAM_KEYS', 'SSH_READ_OPERATIONS', 'SSH_WRITE_OPERATIONS',
    'SYSTEM_GUIDANCE', 'TOOL_DEFINITIONS', 'ChatAgentTools',
    'access_level', 'allowed_tool_names', 'chat_agent_config',
    'parse_tool_call', 'tool_definitions',
]


# §58共通判定への対応表。同名ツールはMCP alias、チャット固有ツールは
# operation_idで判定する。未設定時は実効不変で、既存の権限・確認判定
# へのANDとしてだけ働く。
_CAPABILITY_OPERATIONS = {
    'run_candidate_tests': 'exec.test',
    'get_candidate_test_result': 'task.read',
    'reject_candidate_job': 'task.reject',
    'approve_candidate_job': 'release.apply',
    'get_execution_result': 'task.read',
    # SSHの読取と同じ能力で判定する（§131）。
    'agent_read': 'exec.inspect',
}
_CAPABILITY_ALIASES = {'submit_candidate_patch': 'submit_supervisor_patch'}


class ChatAgentTools(ConfirmationMixin, JobSubmitMixin,
                     CandidateTestsMixin, CandidateDecisionMixin,
                     ExecutionMixin, ContextMixin):
    """既存サブシステムへの委譲実行器。integration が組み立てて jobs へ束縛する。"""

    def __init__(self, jobs, git_for, grants, remote, config, health=None,
                 promote=None, test_executor=None, audit=None,
                 approvals=None):
        self.jobs = jobs
        self.git_for = git_for
        self.grants = grants
        self.remote = remote
        self.config = config
        self.health = health
        # 正式反映の実体は integration が既存 promotion へ束縛して渡す。
        # 未束縛なら承認ツールは明示エラーにし、黙って成功扱いしない。
        self.promote = promote
        # テスト実行の差し替え口（単体テスト用）。既定は候補
        # スナップショットへの固定プロファイル／関係回帰の再実行。
        self.test_executor = test_executor
        # 段階3の監査連携。integration が SSH executor と同じ監査ログ
        # （remote-audit）へ束縛して渡す。未束縛なら監査記録なしで
        # 進むが、束縛されていて書けない場合は実行しない。
        self.audit = audit
        # 段階3の背景実行（SSH実行系・git実行系）の状態。テスト実行と
        # 同じくプロセス内のみで、再起動後は未知IDとして明示エラー。
        self._executions = {}
        self._execution_lock = threading.Lock()
        # 承認窓口（§72）。integration が渡す。未束縛なら、確認が要る
        # 操作は実行せず明示エラーにする。
        self.approvals = approvals
        # 却下の記録（候補削除はしない）。イベント記録と併用し、
        # 却下済み候補の正式反映を止める。
        # チャットから開始したテスト実行の状態（プロセス内のみ。
        # 再起動で消える場合は get で明示エラーにし、成功扱いしない）。
        self._test_runs = {}
        self._test_lock = threading.Lock()

    @staticmethod
    def _operation_id(name):
        """ツール名から正規操作IDを引く（承認要求の記録用）。"""
        if name in _CAPABILITY_OPERATIONS:
            return _CAPABILITY_OPERATIONS[name]
        found = lookup_alias(_CAPABILITY_ALIASES.get(name, name))
        return found['descriptor']['operation_id'] \
            if found['registered'] else None

    def definitions(self, scope):
        return tool_definitions([n for n in self._offered(
            scope, allowed_tool_names(scope, self.config))
            if n != 'agent_read'])

    def _offered(self, scope, names):
        """止めるものが無い間は、取消の道具を渡さない（説明も文脈を使う）。"""
        runs = getattr(self.jobs, 'isolated_runs', None)
        if runs is not None and runs.running(scope):
            return names
        return [n for n in names if n != 'cancel_isolated_command']

    def connection_options(self, scope):
        """選択可能な登録名だけ返す。パス、資格情報は返さない。"""
        level = access_level(scope)
        result = {'can_develop': bool(level), 'local': [], 'ssh': []}
        if not allowed_tool_names(scope, self.config):
            return result
        roots = self.config.get('development', {}).get('workspaces', {})
        names = self.grants.list_for(scope.owner_id) if level == 'operator' else (
            set(roots if isinstance(roots, dict) else ()) | {'self', 'project'})
        for name in sorted(n for n in names if isinstance(n, str) and n):
            try:
                if Path(self.jobs.workspace_root(name)).is_dir():
                    result['local'].append(name)
            except (OSError, ValueError, KeyError):
                continue
        if level == 'admin':
            remote = getattr(self.remote, 'remote', {})
            if isinstance(remote, dict) and remote.get('allow_ssh'):
                targets = remote.get('ssh_targets', {})
                if isinstance(targets, dict):
                    result['ssh'] = sorted(n for n, v in targets.items()
                                           if isinstance(n, str) and isinstance(v, dict)
                                           and v.get('allowed') is True)
        return result

    def agent_options(self, scope):
        """エージェントでつないだPCの作業フォルダー（§131）。admin だけ。

        つながっているPCに聞くので、数秒かかることがある。一覧を出すときだけ呼ぶ。
        """
        reading = getattr(self.remote, 'agent_reading', None)
        if reading is None or access_level(scope) != 'admin' \
                or 'agent_read' not in allowed_tool_names(scope, self.config):
            return []
        return reading.targets()

    def validate_connection(self, scope, connection):
        method, target = connection.get('method'), connection.get('target')
        if method == 'none' and target is None:
            return
        if method == 'agent':
            reading = getattr(self.remote, 'agent_reading', None)
            if reading is None or access_level(scope) != 'admin' \
                    or not reading.available(target):
                raise ValueError('RESOURCE_NOT_AVAILABLE')
            return
        if method not in ('local', 'ssh') or not isinstance(target, str) or not target:
            raise ValueError('接続方式と対象プロジェクトを選択してください')
        if target not in self.connection_options(scope)[method]:
            raise ValueError('RESOURCE_NOT_AVAILABLE')

    def connection_definitions(self, scope, connection, every=False):
        self.validate_connection(scope, connection)
        method = connection['method']
        if method == 'none':
            return []
        ssh = {'ssh_operation', 'ssh_plan', 'get_execution_result',
               'get_approval_request'}
        excluded = {'ssh_operation', 'ssh_plan', 'remote_status', 'agent_read',
                    'get_development_health', 'list_development_jobs'}
        if method == 'agent':
            # 読む道具だけを見せる。その中身の agent_read は、実行の判定にだけ使う。
            if 'agent_read' not in allowed_tool_names(scope, self.config):
                return []
            return chat_ssh_tools.views() + tool_definitions(
                ['get_approval_request'] + (['agent_read'] if every else []))
        names = [n for n in allowed_tool_names(scope, self.config)
                 if (n in ssh if method == 'ssh' else n not in excluded)]
        if not every:
            names = self._offered(scope, names)
        definitions = json.loads(json.dumps(tool_definitions(names)))
        if method == 'ssh':
            definitions = chat_ssh_tools.offer(definitions)
        for definition in definitions:
            props = definition['function']['parameters']['properties']
            for key in ('workspace', 'target'):
                if key in props:
                    props[key]['enum'] = [connection['target']]
        return definitions

    def _connection_args(self, scope, level, name, args, connection):
        # モデルの指定で対象を変更させず、ID指定も同じ対象に限定する。
        names = {d['function']['name'] for d in self.connection_definitions(
            scope, connection, every=True)}
        if name not in names:
            raise ValueError('選択中の接続方式ではこの操作を利用できません')
        method, target = connection['method'], connection['target']
        args = dict(args)
        key = 'workspace' if method == 'local' else 'target'
        if key in TOOL_DEFINITIONS[name][1]['properties']:
            if key in args and args[key] != target:
                raise ValueError('選択中のプロジェクトと操作対象が一致しません')
            args[key] = target
        if method == 'local':
            for key in ('id', 'parent_job_id', 'candidate_id'):
                if args.get(key) is not None:
                    self._require_own_job(scope, level, args[key])
                    if self.jobs.raw_request(args[key]).get('workspace', 'self') != target:
                        raise ValueError('選択中のプロジェクトのジョブではありません')
            if name == 'get_candidate_test_result':
                with self._test_lock:
                    record = self._test_runs.get(args.get('test_run_id'))
                    if not record or record.get('workspace') != target:
                        raise ValueError('選択中のプロジェクトのテストではありません')
        if name in ('get_execution_result', 'cancel_isolated_command'):
            found = self._command_workspace(scope, args)
            if found and (method != 'local' or found != target):
                raise ValueError('選択中のプロジェクトの実行ではありません')
        if name == 'get_execution_result' and not found:
            with self._execution_lock:
                record = self._executions.get(args.get('execution_id'))
                summary = (record or {}).get('summary') or {}
                if summary.get('workspace' if method == 'local' else 'target') != target:
                    raise ValueError('選択中のプロジェクトの実行ではありません')
        return args

    def _resolve_target(self, scope, level, name, args, connection):
        """実行用引数と対象資源IDを、共通判定より先に確定する（§71）。

        選択中の接続先と既定の workspace を引数へ入れ、記録側に対象が
        ある入口は記録から引く。戻り値の引数だけを判定・確認・実行に
        使い、判定後に対象を変えない。割当・所有者の照合を先に行い、
        他人の対象が拒否理由に出ないようにする。
        """
        args = dict(args)
        properties = TOOL_DEFINITIONS[name][1]['properties']
        if connection is not None:
            args = self._connection_args(scope, level, name, args, connection)
        elif 'candidate_id' in properties and args.get('candidate_id'):
            # 候補を確かめる命令の対象は、候補の記録から決める（§96）。
            self._require_own_job(scope, level, args['candidate_id'])
            args.setdefault('workspace', candidate_check.workspace_of(
                self.jobs, args['candidate_id']))
        elif 'workspace' in properties:
            args.setdefault('workspace', 'self')
        if 'workspace' in properties:
            self._require_workspace(scope, level, self._workspace(args))
        if 'id' in properties:
            if args.get('id') is None:
                return args, []  # 引数不足は _check_args が説明する
            self._require_own_job(scope, level, args['id'])
            return args, self._job_resources(args['id'])
        if name == 'get_candidate_test_result':
            with self._test_lock:
                record = dict(self._test_runs.get(
                    args.get('test_run_id')) or {})
            if not record or (level == 'operator' and
                              record.get('owner_id') != scope.owner_id):
                return args, []  # 実行側が従来の非存在応答を返す
            return args, self._job_resources(record.get('job_id'))
        if name in ('get_execution_result', 'cancel_isolated_command'):
            found = self._command_workspace(scope, args)
            if found:
                self._require_workspace(scope, level, found)
                return args, ['workspace:' + found]
            if name == 'cancel_isolated_command':
                return args, []  # 実行側が「無い」と答える
            with self._execution_lock:
                record = self._executions.get(args.get('execution_id')) or {}
                summary = record.get('summary') or {}
            return args, [kind + ':' + str(summary[key]) for kind, key in (
                ('workspace', 'workspace'), ('ssh', 'target'))
                if summary.get(key)]
        found = resource_ids_for_alias(
            _CAPABILITY_ALIASES.get(name, name), args)
        if 'candidate_id' in properties and args.get('candidate_id'):
            found = list(dict.fromkeys(
                found + self._job_resources(args['candidate_id'])))
        return args, found

    def _command_workspace(self, scope, args):
        """裏で動かした調査コマンドの番号なら、その対象。ほかは None。"""
        runs = getattr(self.jobs, 'isolated_runs', None)
        found = runs.workspace_of(args.get('execution_id'), scope) \
            if runs is not None else None
        return found if isinstance(found, str) else None

    def _job_resources(self, job_id):
        # 未知・壊れた記録では導出せず、従来のエラー経路を変えない（§63）。
        try:
            return resource_ids_for_job_request(self.jobs.raw_request(job_id))
        except Exception:
            return []

    # --- 権限の実判定（定義を渡した後でも毎回ここで判定する） ---
    def _require_workspace(self, scope, level, workspace):
        if level == 'operator':
            if workspace not in self.grants.list_for(scope.owner_id):
                # 割当が無い資源は存在自体を漏らさず一律に拒否する。
                raise ValueError('RESOURCE_NOT_AVAILABLE')

    def _require_job_resource(self, operation_id, job_id,
                              overrides=None):
        # §63: 所有者判定の後に呼ぶ。ジョブ記録のrequestから資源を
        # 導出し、資源×操作の明示拒否だけをANDする。未知・壊れた
        # 記録では導出せず従来のエラー経路を変えない。
        # §85: 対象の「毎回確認」もここで分かる。副作用の前に呼ぶこと
        # （execute が承認要求へ切り替えて、処理を最初からやり直す）。
        try:
            request = self.jobs.raw_request(job_id)
        except Exception:
            return
        known, error = self._agent_known()
        decision = authorize_operation(
            self.config, operation_id,
            resource_ids_for_job_request(request, overrides),
            extra_known_resources=known, known_error=error)
        if decision['resource_blocked']:
            raise ValueError('共通判定で停止: '
                             + '; '.join(decision['reasons']))
        if decision.get('confirmation_required') \
                and not is_approved(operation_id):
            raise ApprovalNeeded(operation_id, decision['reasons'])

    def _agent_known(self):
        # §65: DB登録agentを既知資源として渡す。差し替えremoteで
        # 入口が無い場合は従来判定のままにする。
        getter = getattr(self.remote, 'agent_resource_ids', None)
        if getter is None:
            return [], None
        try:
            known, error = getter()
        except Exception as e:
            return [], str(e)[:500]
        if not isinstance(known, (list, tuple)):
            return [], None
        return list(known), error if isinstance(error, str) else None

    def _require_own_job(self, scope, level, job_id):
        if level == 'operator':
            try:
                request = self.jobs.raw_request(job_id)
            except KeyError:
                raise ValueError('Unknown job') from None
            if request.get('owner_id') != scope.owner_id:
                raise ValueError('Unknown job')

    @staticmethod
    def _check_args(name, args):
        allowed = set(TOOL_DEFINITIONS[name][1]['properties'])
        unknown = set(args) - allowed
        if unknown:
            raise ValueError(
                'Unknown argument for %s: %s（使える引数: %s）' % (
                    name, ', '.join(sorted(unknown)), ', '.join(sorted(allowed))))
        required = TOOL_DEFINITIONS[name][1]['required']
        missing = [key for key in required if args.get(key) is None]
        if missing:
            raise ValueError(
                'Missing argument for %s: %s' % (name, ', '.join(missing)))

    @staticmethod
    def _workspace(args):
        workspace = args.get('workspace', 'self')
        if not isinstance(workspace, str) or not workspace:
            raise ValueError('workspace must be a registered name')
        return workspace

    @staticmethod
    def _verification_summary(verification):
        # テスト結果をチャットへ流せる要約へ絞る。log_tail 全文は
        # 返さず末尾だけにし、未実行（skipped/not_applicable）は
        # 合格と混同できない形でそのまま残す。
        if not isinstance(verification, dict):
            return None
        summary = {'status': verification.get('status')}
        checks = verification.get('checks')
        if isinstance(checks, list):
            summary['syntax'] = [
                {'file': c.get('file'), 'status': c.get('status')}
                for c in checks if isinstance(c, dict)]
        regressions = verification.get('regressions')
        if isinstance(regressions, dict):
            reg = {key: regressions.get(key) for key in (
                'status', 'test_count', 'test_scope', 'selected_tests',
                'selection_reason', 'detail', 'profile',
                'verification_level', 'cases') if key in regressions}
            log = regressions.get('log_tail')
            if isinstance(log, str) and log:
                reg['log_tail'] = log[-2000:]
            summary['regressions'] = reg
        if verification.get('reason'):
            summary['reason'] = verification['reason']
        return summary

    @classmethod
    def _job_summary(cls, row):
        # 状態確認に要る範囲だけへ絞る。パッチ本文・要求全文は返さない。
        # 差分ハッシュ・変更ファイル・検証要約は承認判断と文脈引き継ぎ
        # に要るため含める（差分本文は get_development_diff で読む）。
        request = row.get('request') or {}
        result = row.get('result') or {}
        summary = {
            'id': row.get('id'), 'status': row.get('status'),
            'stage': row.get('stage'), 'error': row.get('error'),
            'goal': request.get('goal'), 'files': request.get('files'),
            'workspace': request.get('workspace', 'self'),
            'mode': request.get('mode'),
            'parent_job_id': request.get('parent_job_id'),
            'next_action': row.get('next_action'),
            'promotion': row.get('promotion'),
            'category': row.get('category'),
        }
        # 候補の中身・確かめたこと・次にできること（§95）。画面やMCPと同じもの。
        if row.get('contract'):
            summary['contract'] = row['contract']
        if isinstance(result, dict):
            if result.get('files'):
                summary['changed_files'] = result['files']
            if result.get('diff_hash'):
                summary['diff_hash'] = result['diff_hash']
            if result.get('diff_chars') is not None:
                summary['diff_chars'] = result['diff_chars']
            verification = cls._verification_summary(
                result.get('verification'))
            if verification is not None:
                summary['verification'] = verification
        return summary

    def execute(self, scope, name, args, turn=None):
        """ツールを1件実行し、モデルへ渡せる長さの結果 dict を返す（§115）。"""
        return fit_page(name, args if isinstance(args, dict) else {},
                        self._execute(scope, name, args, turn))

    def _execute(self, scope, name, args, turn=None):
        """ツールを1件実行し、結果 dict を返す。失敗も {'error': ...} で返す。

        turn は engine が渡す {'chat_id', 'user_text', 'turn_id'}。
        承認要求をチャットと応答へ結び付けるために使い、発言の内容は
        実行の根拠にしない（§72）。
        """
        try:
            if name not in TOOL_DEFINITIONS:
                raise ValueError('Unknown tool: %s' % (name,))
            if name not in allowed_tool_names(scope, self.config):
                raise ValueError('Tool not available for this account: %s' % (name,))
            if not isinstance(args, dict):
                raise ValueError('tool arguments must be an object')
            # §58: MCP/RESTと同じスイッチ判定。明示無効では理由付きで
            # 止め、他操作は継続する。allow_*はチャットの既存ゲート
            # （admin・確認）と異なるためここでは強制しない。
            # §62: alias入口は引数から資源を導出して資源×操作の
            # 明示拒否も併せて判定する。候補job系operationは§63で
            # 所有者判定の後にジョブ記録から資源を解決して判定する
            # （所有者判定前に解決して他者の資源IDを漏らさない）。
            # §67: チャット主体はscopeから明示する。共有資格
            # （unrestricted）はResolver状態のservice主体を使う。
            # §71: 判定の前に接続先・既定値・記録から対象を確定する。
            level = access_level(scope)
            connection = turn.get('development_connection') \
                if isinstance(turn, dict) else None
            if chat_ssh_tools.is_view(name, connection):
                # 読む道具は、SSHの固定操作に置き換えて、下と同じ判定を通す（§120）。
                target = connection['target']
                tool = 'agent_read' if connection['method'] == 'agent' \
                    else 'ssh_operation'
                result = chat_ssh_tools.execute(
                    name, args, target, lambda operation, params: self._execute(
                        scope, tool, {
                            'target': target, 'operation': operation,
                            'params': params}, turn))
                if tool == 'agent_read' and result.get('workspace'):
                    # 番号でなく、本人が知っている名前で返す。
                    result['workspace'] = target.partition('/')[2]
                return result
            if name == 'ssh_operation':
                args = chat_ssh_tools.flatten(args, SSH_PARAM_KEYS)
            # モデルが付けた confirm は判定に使わない（§72）。過去の会話を
            # まねて付けてくることがあるため、エラーにはせず取り除く。
            args = {k: v for k, v in args.items() if k != 'confirm'}
            # 読取の結果に付けた行番号が、編集に写っていれば外す（§115）。
            # 承認の画面と記録にも、外した後の内容を使う。
            args = clean_arguments(name, args)
            args, resources = self._resolve_target(
                scope, level, name, args, connection)
            known, error = self._agent_known()
            principals = None if getattr(scope, 'unrestricted', False) \
                else (['user:' + str(scope.owner_id)]
                      if getattr(scope, 'owner_id', None) else [])
            if name in _CAPABILITY_OPERATIONS:
                decision = authorize_operation(
                    self.config, _CAPABILITY_OPERATIONS[name], resources,
                    extra_known_resources=known, known_error=error,
                    principal_ids=principals)
                if not decision['allowed'] and not decision.get(
                        'confirmation_required'):
                    raise ValueError('共通判定で停止: '
                                     + '; '.join(decision['reasons']))
            else:
                aliases = [_CAPABILITY_ALIASES.get(name, name)]
                if name == 'run_isolated_command' \
                        and args.get('candidate_id'):
                    aliases.append('read_candidate_source')
                decision = authorize_both(
                    self.config, aliases, resources,
                    extra_known_resources=known, known_error=error,
                    principal_ids=principals)
                # §80: 同じリポジトリの別名と、ブランチ・リモートの拒否。
                decision = judge_git(
                    decision, self.config, self.git_for,
                    _CAPABILITY_ALIASES.get(name, name),
                    args.get('workspace', 'self'))
                if decision['switch_blocked'] \
                        or decision['resource_blocked'] \
                        or decision['principal_blocked']:
                    raise ValueError('共通判定で停止: '
                                     + '; '.join(decision['reasons']))
            self._check_args(name, args)
            # §70: 主体×操作の確認付き許可は承認要求で満たす。設定した
            # 主体×操作だけが対象で、許可済み操作へ確認は増やさない。
            # 自前の確認を持つ操作は、そちらの要約で1回だけ確認する。
            approved = isinstance(turn, ApprovedTurn)
            own = name in self._OWN_CONFIRMATION or (
                name == 'ssh_operation' and args.get('operation')
                not in SSH_READ_OPERATIONS)
            if name == 'ssh_operation' and own and not approved \
                    and isinstance(turn, dict) and turn.get('changes_held'):
                # 決まりを読めないまま変更させない。読むのは続けられる（§4）。
                raise ValueError(turn['changes_held'] + '変更する操作は、'
                                 '指示書を直してからもう一度頼まれるまで使えない')
            if not approved:
                turn = {**(turn if isinstance(turn, dict) else {}),
                        '_resources': resources}
                if decision.get('confirmation_required'):
                    turn['_confirm_by_policy'] = True
                    if not own:
                        return self._policy_confirmation(
                            scope, turn, name, args)
            try:
                return self._begin(scope, level, name, args, turn)
            except ApprovalNeeded as needed:
                # §85: 対象がジョブの記録やGitの実体で決まる操作は、ここで
                # 初めて確認付きと分かる。承認済みの実行なら、本人が見た
                # この呼び出しに含まれるので進める。
                if approved or own:
                    if not approved:
                        turn['_confirm_by_policy'] = True
                    with approved_operation(needed.operation_id):
                        return self._begin(scope, level, name, args, turn)
                return self._policy_confirmation(scope, turn, name, args)
        except EditMismatch as e:
            return {'error': self._mismatch_text(scope, e)[:1000]}
        except JobInProgress as e:
            return e.reply()
        except Exception as e:  # モデルへ戻して説明・再試行させるため握る
            return {'error': (str(e) or type(e).__name__)[:1000]}

    def _begin(self, scope, level, name, args, turn):
        """始めたジョブと裏の命令を、チャットごとの「作業」に入れる（§113）。"""
        def call(args):
            return self._dispatch(scope, level, name, args, turn)
        works = getattr(self.jobs, 'works', None)
        return works.run(scope, name, args, call, turn=turn) \
            if isinstance(works, Works) else call(args)

    def _dispatch(self, scope, level, name, args, turn=None):
        jobs = self.jobs
        if name == 'list_workspace_files':
            workspace = self._workspace(args)
            self._require_workspace(scope, level, workspace)
            return jobs.workspace_files(
                workspace, args.get('cursor'), args.get('limit', 500))
        if name == 'search_workspace_text':
            workspace = self._workspace(args)
            self._require_workspace(scope, level, workspace)
            return jobs.search_workspace(
                workspace, args.get('terms'), args.get('directory'),
                args.get('max_hits', 40), args.get('cursor'))
        if name == 'run_isolated_command':
            workspace = self._workspace(args)
            self._require_workspace(scope, level, workspace)
            if wants_background(args):
                return jobs.isolated_runs.start(
                    scope, workspace, args.get('command'), args.get('paths'),
                    args.get('timeout_seconds'), args.get('candidate_id'),
                    note=CHAT_NOTE)
            # チャットのツールには時間の上限がある。準備と隔離の確認の分を
            # 残し、結果を返せる長さに収める。
            limit = chat_agent_config(self.config)['tool_timeout_seconds']
            return with_hint(jobs.isolated.run(
                workspace, args.get('command'), args.get('paths'),
                args.get('timeout_seconds'), max_seconds=max(1, limit - 10),
                candidate_id=args.get('candidate_id')))
        if name == 'cancel_isolated_command':
            return jobs.isolated_runs.cancel(scope, args['execution_id'])
        if name == 'read_workspace_source':
            workspace = self._workspace(args)
            self._require_workspace(scope, level, workspace)
            start = args.get('start', 1)
            end = args.get('end', start + 119 if type(start) is int else 120)
            return jobs.read_source(workspace, args.get('file'), start, end)
        if name == 'list_development_jobs':
            limit = args.get('limit', 20)
            if type(limit) is not int:
                raise ValueError('limit must be an integer')
            return {'jobs': jobs.list(
                max(1, min(50, limit)), 0, args.get('status'), None,
                owner_id=scope.owner_id if level == 'operator' else None,
                hidden=hidden_check(self.config, 'task.read',
                                    *self._agent_known()))}
        if name == 'get_development_job':
            self._require_own_job(scope, level, args['id'])
            self._require_job_resource('task.read', args['id'])
            return self._job_summary(jobs.describe(args['id'], CHAT))
        if name == 'get_development_diff':
            self._require_own_job(scope, level, args['id'])
            self._require_job_resource('candidate.diff', args['id'])
            return jobs.diff(args['id'], args.get('offset', 0),
                             args.get('limit', 8000))
        if name == 'get_development_health':
            if self.health is None:
                raise ValueError('health is not available')
            return self.health()
        if name == 'git_status':
            return self.git_for(self._workspace(args)).status()
        if name == 'git_log':
            return self.git_for(self._workspace(args)).log(
                args.get('limit', 20), args.get('path'))
        if name == 'git_diff':
            return self.git_for(self._workspace(args)).diff(
                args.get('paths'), bool(args.get('staged', False)),
                args.get('commit'), args.get('offset', 0),
                args.get('limit', 8000))
        if name == 'remote_status':
            return self.remote.status()
        if name == 'submit_development_job':
            return self._submit(scope, level, args, turn)
        if name == 'read_candidate_source':
            self._require_own_job(scope, level, args['id'])
            self._require_job_resource('candidate.read', args['id'])
            start = args.get('start', 1)
            end = args.get('end', start + 119 if type(start) is int else 120)
            return jobs.candidate_source(args['id'], args.get('file'),
                                         start, end)
        if name == 'submit_candidate_patch':
            return self._submit_patch(scope, level, args, turn)
        if name == 'run_candidate_tests':
            return self._run_tests(scope, level, args, turn)
        if name == 'get_candidate_test_result':
            return self._test_result(scope, level, args)
        if name == 'retry_development_job':
            return self._retry(scope, level, args, turn)
        if name == 'reject_candidate_job':
            return self._reject(scope, level, args, turn)
        if name == 'approve_candidate_job':
            return self._approve(scope, level, args, turn)
        if name == 'get_approval_request':
            return self._get_approval(scope, args)
        if name == 'ssh_operation':
            return self._ssh_operation(scope, level, args, turn)
        if name == 'ssh_plan':
            return self._ssh_plan(scope, level, args)
        if name == 'agent_read':
            if level != 'admin':
                raise ValueError('エージェントでつないだPCを読めるのは admin のみです')
            return self.remote.agent_reading.read(
                args['target'], args['operation'], args.get('params'))
        if name == 'get_execution_result':
            return self._execution_result(scope, level, args)
        if name in ('git_commit', 'git_fetch', 'git_pull', 'git_push'):
            return self._git_write(scope, level, name, args, turn)
        raise ValueError('Unknown tool: %s' % (name,))

    def _parent_workspace(self, scope, level, parent_id, workspace):
        # 親候補の継承は本人のジョブ・割当済みワークスペース内だけ。
        # ワークスペース不一致は jobs.submit 側でも弾かれるが、確認
        # 提示の前にここで止めて要約と実投入のずれを作らない。
        if parent_id is None:
            return
        if not isinstance(parent_id, str) or not parent_id:
            raise ValueError('parent_job_id must be a job id')
        self._require_own_job(scope, level, parent_id)
        if level == 'operator':
            request = self.jobs.raw_request(parent_id)
            if request.get('workspace', 'self') != workspace:
                raise ValueError('parent job workspace mismatch')
