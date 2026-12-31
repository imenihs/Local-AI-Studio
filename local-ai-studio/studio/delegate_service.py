# -*- coding: utf-8 -*-
"""専門家委任サービス（設計ID R: integration.pyから機能分割、設計ID T第1段階）。

委任セッション・予算・文脈manifest・訂正/追加取得ループ・却下理由と、
Web取得（公開URL専用）を担う。REST/MCPの入口登録は integration.py 側。
"""
import asyncio
import json
import time
from pathlib import Path, PurePosixPath

from .delegation import (PARTIAL_ANSWER_MAX_CHARS, DelegateFailure,
                         ROLES as DELEGATION_ROLES, default_thinking,
                         classify_delegate_failure,
                         delegate_failure_message,
                         model_for as delegation_model, new_partial_sink,
                         partial_answer_of, progress_summary,
                         record_phase, take_inference_attempts,
                         validate_override)
from . import work_link
from .generation_budget import time_based_generation
from .delegation_session import (EXTENSION_RATIO, FETCH_MAX,
                                 ResourceWaitTimeout,
                                 SessionStore, evidence_ref_checks,
                                 evidence_refs,
                                 manifest_summary,
                                 parse_file_spec, resource_wait_limit,
                                 resolve_budget, validate_coverage)
from .project_instructions import (collect_instructions, instruction_scope,
                                   note_unresolved)
from .budget_guidance import outcome_prompt
from .capability_principals import current_owner_scope
from .delegate_commands import DelegateCommandsMixin, result_name
from .delegate_context import DelegateContextMixin
from .delegate_loop import DelegateLoopMixin
from .delegate_queries import DelegateQueriesMixin
from .delegate_runtime import DelegateRuntimeMixin
from .delegate_web import DelegateWebMixin
from .work_session import STATUS_MAP, WorkSessionStore, evidence_from_manifest


class DelegateService(DelegateRuntimeMixin, DelegateWebMixin,
                      DelegateQueriesMixin, DelegateContextMixin,
                      DelegateLoopMixin, DelegateCommandsMixin):
    """ask（モデル呼び出し）と jobs（秘匿処理等）へ依存する委任実行部。"""

    def __init__(self, config, base, ask, jobs):
        self.config = config
        self.base = base
        self.ask = ask
        self.jobs = jobs
        self._sessions = SessionStore(
            Path(base).parent / 'runtime' / 'delegation-sessions.json')
        # 共通作業セッション第一スライス（B/T）: 委任を作業単位で束ねる
        # 最小記録。既存の委任セッション記録は壊さない。
        self._work_sessions = WorkSessionStore(
            Path(base).parent / 'runtime' / 'work-sessions.json')
        # 非同期投入・切断時継続中の生成タスク保持（§30）。完了時に
        # 必ず集合から外し、例外はセッションへ記録する。
        self._background_tasks = set()
        # 実行中委任の取消入口（§31）用。session_id -> task/sink。
        self._active = {}
        # 起動時interrupted化（§31）。背景実行はメモリ内のみで
        # 再起動を跨げないため、前回プロセスの running 記録を
        # 到達点保持のまま interrupted にし継続入口を付ける。
        self._sessions.mark_interrupted_at_start()
        self._work_sessions.mark_interrupted_at_start()

    # 委任セッション（設計ID T第1段階）。予算・文脈manifest・訂正/追加取得
    # ループ・却下理由・結果エンベロープを一つのセッションとして扱う。
    # 役割はモデルと雛形の既定値であり、目的の自由記述で上書きできる。



    def active_workspaces(self):
        """動いている委任が読む対象の名前。持ち主の変更を止めるため（§94）。"""
        works = [e.get('work_session_id') for e in list(self._active.values())]
        return [(self._work_sessions.get(w) or {}).get('workspace')
                for w in works if w]

    def record_health(self):
        """記録破損の隔離状況をhealthへ出すための入口（§32）。"""
        return {'delegation_sessions': self._sessions.record_health(),
                'work_sessions': self._work_sessions.record_health()}

    def _instruction_scope(self, root, file_specs):
        """指示書探索の起点を決める（実体は project_instructions）。"""
        return instruction_scope(self.config, self.base, root,
                                 [path for path, _s, _e in file_specs])



    async def specialist(self, role, prompt, fetch_urls=True, workspace=None,
                         files=None, model=None, thinking=None,
                         budget_class=None, budget_seconds=None, purpose=None,
                         acceptance=None, output_format='prose',
                         session_id=None, parent_work_session_id=None,
                         continuation_context=None, async_mode=False,
                         may_run=False, _work_claim=None):
        # may_run は、頼んだ側が調査コマンドを使える接続か。入口が決める。
        if not isinstance(async_mode, bool):
            raise ValueError('async_mode must be a boolean')
        holder = {}
        ready = asyncio.Event()
        def _on_session_created(sid, wid):
            holder.update(session_id=sid, work_session_id=wid)
            work_link.created('delegation', sid)
            # 作業の継続claimは、続きの記録ができた時点で結び付ける。
            # 生成の完了まで待つと、長い生成の間に期限が切れて二重に
            # 始められる（T-24）。
            if _work_claim is not None:
                self._work_sessions.bind_continuation_claim(
                    _work_claim[0], 'work_session_id', _work_claim[1], wid)
            # 取消入口（§31）から実行タスクへ届くよう登録する。
            if holder.get('task') is not None:
                self._active[sid] = {'task': holder['task'],
                                     'work_session_id': wid,
                                     'sink': None}
            ready.set()
        task = asyncio.ensure_future(self._specialist_impl(
            role, prompt, fetch_urls=fetch_urls, workspace=workspace,
            files=files, model=model, thinking=thinking,
            budget_class=budget_class, budget_seconds=budget_seconds,
            purpose=purpose, acceptance=acceptance,
            output_format=output_format, session_id=session_id,
            parent_work_session_id=parent_work_session_id,
            continuation_context=continuation_context, may_run=may_run,
            _on_session_created=_on_session_created))
        holder['task'] = task
        self._track_background(task, holder, _work_claim)
        if async_mode:
            # セッション作成前（検証・文脈構築）の失敗はその場で返し、
            # 作成後は生成完了を待たず受付だけを返す。
            waiter = asyncio.ensure_future(ready.wait())
            try:
                await asyncio.wait({task, waiter},
                                   return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                waiter.cancel()
                raise
            waiter.cancel()
            if task.done():
                return task.result()
            # 投入時の予算目安（§37・§44）。受付応答では要点だけを
            # 示し、詳細集計は一覧に残す。投入済みの予算は自動で
            # 変えない。
            created = self._sessions.get(holder.get('session_id')) or {}
            return {'status': 'running', 'async_mode': True,
                    # 投入時点で切り捨て・未供給と依頼量・予算クラス
                    # を読める形にする（§49）。取消・範囲を絞った
                    # 再投入・予算変更の判断材料であり、自動で予算は
                    # 変えず推奨判定もしない。
                    'context_manifest': manifest_summary(
                        created.get('manifest') or {}),
                    'budget_guidance': self._sessions.budget_guidance(
                        model=created.get('model'),
                        thinking=created.get('thinking'),
                        detail='summary',
                        budget_class=(created.get('manifest') or {})
                        .get('budget_class')),
                    'session_id': holder.get('session_id'),
                    'work_session_id': holder.get('work_session_id'),
                    'role': role,
                    'retrieval': {'how': 'get_delegation_session に '
                                         'session_id を指定して結果を回収',
                                  'list': 'list_delegation_sessions'}}
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # 呼び出し側切断では生成を取消さない。タスクは背景で継続し、
            # 結果はセッション記録から回収できる（§30）。
            raise

    def _create_work(self, sid, owner_id, goal, acceptance, workspace, role,
                     model, budget, budget_name, parent_sid, parent_wid,
                     manifest_files):
        """作業セッションを作り、継続元があれば親子リンクを記録する。

        証拠は実取得ファイルの参照だけ（生成文は証拠にしない）。
        """
        wid = self._work_sessions.create({
            'owner_id': owner_id, 'goal': goal[:500],
            'acceptance': acceptance, 'status': 'running',
            'workspace': workspace, 'role': role, 'model': model,
            'parent_work_session_id': parent_wid,
            'parent_delegation_id': parent_sid,
            # 委任リンク（B/T、委任と調査の設計 §26）: 子は親の主体を
            # 継承し、予算・モデル・目的・状態を親子で追える形に残す。
            'delegation_link': {
                'parent_work_session_id': parent_wid,
                'parent_delegation_id': parent_sid,
                'delegation_id': sid, 'role': role, 'model': model,
                'purpose': goal[:500], 'budget_class': budget_name,
                'budget_seconds': budget, 'state': 'running'},
            'delegation_ids': [sid], 'job_ids': [],
            'evidence_refs': evidence_from_manifest(manifest_files),
            'checkpoint': {'unconfirmed': [
                f['path'] for f in manifest_files
                if f.get('truncated') or not f.get('supplied')]}
        })['work_session_id']
        self._sessions.update(sid, work_session_id=wid)
        return wid

    async def _specialist_impl(self, role, prompt, fetch_urls=True, workspace=None, files=None,
                         model=None, thinking=None, budget_class=None,
                         budget_seconds=None, purpose=None, acceptance=None,
                         output_format='prose', session_id=None,
                         parent_work_session_id=None,
                         continuation_context=None, may_run=False,
                         _on_session_created=None):
        if not isinstance(prompt, str) or not 1 <= len(prompt) <= 24000:
            raise ValueError('prompt must be 1-24000 characters')
        if output_format not in ('prose', 'json'):
            raise ValueError("output_format must be 'prose' or 'json'")
        for name, value in (('purpose', purpose), ('acceptance', acceptance)):
            if value is not None and (not isinstance(value, str) or len(value) > 4000):
                raise ValueError(name + ' must be a string up to 4000 characters')
        budget, budget_name = resolve_budget(budget_class, budget_seconds)
        validate_override(self.config, model, thinking,
                          role=role if role in DELEGATION_ROLES else None)
        try:
            resolved_model = model or (delegation_model(role, self.config)
                                       if role in DELEGATION_ROLES else None)
        except ValueError:
            resolved_model = model
        # 省略時の思考の有無をここで確定し、記録・目安・実行で同じ値を使う（§75）。
        if thinking is None:
            thinking = default_thinking(role, resolved_model)
        instructions = None
        root = None
        if workspace is None:
            if files:
                raise ValueError('files requires workspace')
            files = []
        else:
            if files is None:
                files = []
            if not isinstance(files, list) or len(files) > 50 or any(
                    not isinstance(f, str) or not f or len(f) > 400 or '\\' in f
                    for f in files):
                raise ValueError(
                    'files must be a list of at most 50 workspace-relative paths'
                    ' (optionally path:start-end)')
            # 範囲指定 path:開始-終了 を分解し、パス自体の安全性を検証する。
            file_specs = [parse_file_spec(f) for f in files]
            if any(PurePosixPath(path).is_absolute() or ':' in path
                   or any(part in ('', '..') for part in PurePosixPath(path).parts)
                   for path, _s, _e in file_specs):
                raise ValueError(
                    'files must be workspace-relative paths (optionally path:start-end)')
            root = self.jobs.workspace_root(workspace)
            # 調査は止めない。未解決の点は本文へ添え、結果でも返す（§84）。
            instructions = note_unresolved(collect_instructions(
                *self._instruction_scope(root, file_specs)))
        # 継続時は前回セッションの却下理由・部分回答を文脈へ含める（T-06）。
        previous = None
        claim_token = None
        if session_id is not None:
            previous = self._own_delegation(session_id)
            # interrupted/cancelledへの同時継続の二重開始防止（§32）。
            # awaitを跨ぐ前に記録側で一意にclaimし、継続先が実行中の
            # 間は二重継続を明示エラーにする。
            claim_token = self._sessions.claim_continuation(
                session_id, 'session_id', ('running',))
            if claim_token is None:
                raise ValueError(
                    'Continuation already in progress for delegation '
                    'session: ' + str(session_id))
            if claim_token == 'not_applicable':
                claim_token = None
        status = []
        base_prompt = prompt
        if fetch_urls:
            try:
                base_prompt, status = await self.with_web_sources(base_prompt)
            except BaseException:
                if claim_token is not None:
                    self._sessions.release_continuation_claim(
                        session_id, 'session_id', claim_token)
                raise
        # 続きの記録は元の所有者を引き継ぐ。共有資格が本人の作業を続けても、
        # 本人から見えなくならないようにする（§76）。
        owner_id = (previous.get('owner_id') if previous is not None
                    else current_owner_scope().new_owner_id)
        try:
            ctx = self._build_delegate_context(
                role=role, base_prompt=base_prompt, status=status,
                workspace=workspace, files=files,
                resolved_model=resolved_model, thinking=thinking,
                budget=budget, budget_name=budget_name,
                output_format=output_format, purpose=purpose,
                acceptance=acceptance, previous=previous,
                session_id=session_id,
                continuation_context=continuation_context,
                instructions=instructions,
                commands=self.commands_refused(workspace, may_run) is None)
            session = self._sessions.create({
                'owner_id': owner_id, 'role': role, 'model': resolved_model,
                'thinking': thinking, 'status': 'running',
                'phase': 'waiting_resource', 'manifest': ctx['manifest'],
                'partial_answer': '', 'prompt': prompt,
                'parent_session_id': session_id})
        except BaseException:
            # 文脈構築や記録の失敗で次回継続を塞がない（§33）。
            # 束縛済みならトークン不一致で解放は無効になる。
            if claim_token is not None:
                self._sessions.release_continuation_claim(
                    session_id, 'session_id', claim_token)
            raise
        manifest = ctx['manifest']
        manifest_files = ctx['manifest_files']
        full_prompt = ctx['full_prompt']
        ceiling_tokens = ctx['ceiling_tokens']
        truncated_paths = ctx['truncated_paths']
        partial_entries = ctx['partial_entries']
        partial_paths = ctx['partial_paths']
        sid = session['session_id']
        try:
            if claim_token is not None:
                self._sessions.bind_continuation_claim(
                    session_id, 'session_id', claim_token, sid)
            wid = self._create_work(
                sid, owner_id, purpose or prompt, acceptance, workspace, role,
                resolved_model, budget, budget_name, session_id,
                parent_work_session_id
                or (previous or {}).get('work_session_id'), manifest_files)
            if _on_session_created is not None:
                _on_session_created(sid, wid)
        except BaseException as e:
            # 生成に入れなかった記録を running のまま残さない。残すと、
            # 続きが実行中と見なされ、次の継続を塞ぐ（T-24）。
            self._record_start_failure(sid, e)
            raise
        # 入力内訳は完了前から記録へ残す。再起動・取消でも予約判定の
        # 実測記録として数えられるようにする（§31）。
        self._sessions.update(sid, manifest=manifest)
        attempts = []
        answer = ''
        parse_error = None
        final_status = 'failed'
        failure_code = None
        extended = False
        budget_total = float(budget)
        # phase履歴の最初の遷移は所有層（エンジン層のロック待ち）が
        # 行う（§35）。セッション記録の初期表示はwaiting_resourceだが、
        # 履歴へは所有層の遷移だけを積む。phase未設定のask（フェイク等）
        # では予算計測が止まらないよう、未設定は資源待ちとみなさない。
        phase = {}
        started = time.monotonic()
        counted_total = 0.0
        corrections = 0
        fetches = 0
        seen_fetch = set()
        fetched_sections = []
        fetched_paths = set()
        incomplete_paths = set()
        next_starts = {}
        for f in partial_entries:
            outside = f.get('outside_ranges') or []
            if outside:
                next_starts[f['path']] = outside[0][0]
        supplied_ranges = [
            {'path': f['path'], 'range': f['supplied_range']}
            for f in manifest_files if f.get('supplied_range')]
        fetched_tokens = 0
        declared_unconfirmed = []
        system_coverage = {}
        summarized_total = 0
        omitted_total = 0
        last_error = None
        current_prompt = full_prompt
        # 根拠引用の対象は供給ファイルと注入済み指示書の双方。指示書は
        # manifest.instruction_files に記録され本文も注入されているため、
        # 引用を未知参照として訂正ループへ回してはならない（T-05実機確認）。
        manifest_paths = {f['path'] for f in manifest_files if f.get('supplied')}
        if instructions is not None:
            manifest_paths.update(f['path'] for f in instructions['files'])
        # 生成1回分の記録に、その回の推論試行（上限到達による作り直しを
        # 含む）を付ける（設計ID T）。完了フレームが届かなかった試行は
        # terminal の終わり方で閉じる。推論に入らなかった回は付けない。
        def _generate_entry(entry, terminal):
            inference = take_inference_attempts(phase, terminal)
            if inference:
                entry['inference'] = inference
            # 出力上限の決め方（時間予算からか、固定値か）を残す。
            entry['generation_basis'] = generation_basis
            return entry
        generation_basis = None

        def _save_progress(sink, phase):
            partial, _tr = partial_answer_of(sink)
            partial = self.jobs.events_store.clean(partial)
            # 取消要求中（§32）の表示を進捗保存で上書きしない。
            current = self._sessions.get(sid) or {}
            shown_phase = ('cancel_requested'
                           if current.get('phase') == 'cancel_requested'
                           else phase.get('phase') or 'waiting_resource')
            self._sessions.update_if_status(
                sid, 'running', phase=shown_phase,
                partial_answer=partial[:PARTIAL_ANSWER_MAX_CHARS],
                attempts=list(attempts),
                # 思考中の進展（§34）: thinking本文は保存せず量だけ出す。
                thinking_chars=phase.get('thinking_chars', 0),
                partial_chars=len(partial),
                phase_history=list(phase.get('phase_history') or []),
                phase_elapsed_seconds=round(
                    time.time() - phase.get('phase_since', time.time()), 3),
                progress_summary=progress_summary(
                    phase, partial_chars=len(partial),
                    elapsed_seconds=time.monotonic() - started),
                elapsed_seconds=round(time.monotonic() - started, 3),
                counted_seconds=round(counted_total + phase.get(
                    'budget_counted_seconds', 0.0), 3))

        # 実際に生成に使った時間。順番待ちは含まない（§114）。
        spent = 0.0
        while True:
            sink = new_partial_sink()
            if sid in self._active:
                self._active[sid]['sink'] = sink
            attempt_started = time.monotonic()
            # 前の回の試行記録を持ち越さない。
            phase.pop('inference_attempts', None)
            remaining = budget_total - counted_total
            if remaining <= 0:
                final_status = 'partial' if answer else 'budget_exceeded'
                failure_code = 'deadline_exceeded'
                break
            # 出力上限を残り時間と実測速度から決める（設計ID T 対策1）。
            # 延長がまだなら延長分も含める（生成中は上限を変えられないため）。
            generation_tokens, generation_basis = time_based_generation(
                self._sessions.snapshot(), resolved_model, remaining,
                0.0 if extended else EXTENSION_RATIO)
            before = counted_total
            try:
                answer, counted, ext = await self._run_budgeted(
                    role, current_prompt, model, thinking, remaining, sink, phase,
                    on_progress=_save_progress,
                    generation_tokens=generation_tokens, extended=extended)
                counted_total += counted
                extended = extended or ext
            except ResourceWaitTimeout as e:
                partial, _tr = partial_answer_of(sink)
                answer = partial or answer
                final_status = 'waiting_resource'
                failure_code = 'resource_wait_timeout'
                last_error = str(e)[:500]
                attempts.append(_generate_entry({'kind': 'generate',
                                 'status': 'waiting_resource',
                                 'error': last_error,
                                 'elapsed_seconds': round(
                                     time.monotonic() - attempt_started, 3)},
                                 'waiting_resource'))
                break
            except asyncio.TimeoutError:
                partial, _tr = partial_answer_of(sink)
                answer = partial or answer
                # 延長後に予算超過で終わっても延長実績を残す（§36）。
                extended = extended or bool(
                    phase.get('budget_extended'))
                counted_total = budget_total
                final_status = 'partial' if answer else 'budget_exceeded'
                failure_code = 'deadline_exceeded'
                attempts.append(_generate_entry({'kind': 'generate', 'status': final_status,
                                 'elapsed_seconds': round(time.monotonic() - attempt_started, 3),
                                 'partial_chars': len(answer)}, 'budget_exceeded'))
                break
            except asyncio.CancelledError:
                # 取消入口（§31）・資源待ち取消のどちらでも到達点を
                # 残す。最終状態が既に記録済みなら上書きしない。
                partial, _tr = partial_answer_of(sink)
                partial = partial or answer
                attempts.append(_generate_entry({'kind': 'generate', 'status': 'cancelled',
                                 'elapsed_seconds': round(
                                     time.monotonic() - attempt_started, 3),
                                 'partial_chars': len(partial)}, 'cancelled'))
                self._record_cancelled(sid, wid, attempts, partial)
                raise
            except (RuntimeError, ValueError) as e:
                # 文脈予算不足等で生成に入れなかった場合も、例外で全損
                # させず部分回答＋継続方法のエンベロープで返す。
                partial, _tr = partial_answer_of(sink)
                answer = partial or answer
                code, _g = classify_delegate_failure(e)
                failure_code = code
                final_status = ('model_idle' if code == 'model_idle'
                                else 'partial' if answer else 'failed')
                last_error = str(e)[:500]
                attempts.append(_generate_entry({'kind': 'generate', 'status': final_status,
                                 'error': last_error,
                                 'elapsed_seconds': round(time.monotonic() - attempt_started, 3)},
                                 'error'))
                break
            finally:
                spent = before + phase.get('budget_counted_seconds', 0.0)
            attempts.append(_generate_entry({'kind': 'generate', 'status': 'answered',
                             'elapsed_seconds': round(time.monotonic() - attempt_started, 3),
                             'answer_chars': len(answer),
                             'thinking_chars': phase.get(
                                 'thinking_chars', 0)}, 'stop'))
            # 頼まれた調査コマンドは、追加取得と同じ往復の中で動かす（§104）。
            try:
                command_text = (await self._requested_command(
                    answer, workspace, may_run, sid, attempts,
                    fetched_sections) if fetches < FETCH_MAX else None)
            except asyncio.CancelledError:
                # 命令は写しの上で動き、時間の上限で終わる。待たずに抜ける。
                self._record_cancelled(sid, wid, attempts, answer)
                raise
            if command_text:
                manifest_paths.add(result_name(sum(
                    a.get('kind') == 'command' for a in attempts)))
            # 追加取得・形式検証は delegate_loop へ分割（§34）。
            # 可変コレクションは共有し、スカラーは戻り値で受け取る。
            (action, current_prompt, budget_total, extended, fetches,
             fetched_tokens, summarized_total, omitted_total,
             final_status, failure_code) = self._loop_fetch(
                answer, workspace, full_prompt, ceiling_tokens, budget,
                counted_total, budget_total, extended, current_prompt,
                attempts, fetches, seen_fetch, fetched_sections,
                fetched_paths, incomplete_paths, next_starts,
                supplied_ranges, fetched_tokens, summarized_total,
                omitted_total, manifest_files, manifest_paths,
                final_status, failure_code, command_text)
            if action == 'continue':
                continue
            if action == 'break':
                break
            (action, current_prompt, corrections, final_status,
             failure_code, parse_error, system_coverage,
             declared_unconfirmed) = self._loop_validate(
                answer, output_format, full_prompt, current_prompt,
                attempts, corrections, manifest_paths, manifest_files,
                truncated_paths, partial_entries, supplied_ranges,
                fetched_paths, final_status, failure_code, parse_error,
                system_coverage, declared_unconfirmed,
                instruction_files=(instructions['files']
                                   if instructions else []),
                fetched_sections=fetched_sections)
            if action == 'break':
                break
        elapsed = round(time.monotonic() - started, 3)
        record_phase(phase, 'done')
        # 取消要求後に完了した場合も回答は捨てず、要求の事実を併記する
        # （§33）。最終状態は上書きせず、採用可否は呼び出し側が判断する。
        cancel_requested_at = (self._sessions.get(sid) or {}).get(
            'cancel_requested_at')
        envelope = {
            'session_id': sid, 'work_session_id': wid,
            'status': final_status, 'role': role,
            'model': resolved_model, 'thinking': thinking,
            'answer': answer, 'partial_answer': answer if final_status != 'complete' else '',
            'partial_answer_retained': bool(answer and final_status != 'complete'),
            'failure_code': failure_code, 'parse_error': parse_error,
            'cancel_requested': bool(cancel_requested_at),
            'cancel_requested_at': cancel_requested_at,
            'error': last_error,
            'elapsed_seconds': elapsed, 'budget_seconds': budget,
            'budget_class': budget_name, 'deadline_seconds': budget,
            'budget_extended': extended,
            'phase': phase.get('phase', 'done'),
            # 結果応答ではphase名の列だけを出す（§45）。時刻付き履歴は回収側。
            'phase_history': [h.get('phase') for h in (phase.get('phase_history') or [])],
            'thinking_chars': phase.get('thinking_chars', 0),
            'progress_summary': progress_summary(
                phase, partial_chars=len(answer), elapsed_seconds=elapsed),
            'prompt_chars': len(full_prompt),
            'attempts': attempts, 'corrections': corrections,
            'fetch_rounds': fetches,
            'commands': [a for a in attempts if a.get('kind') == 'command'],
            'evidence_refs': evidence_refs(answer),
            # 引用ごとの根拠種別を要点で辿れる形にする（§48）。
            'evidence_ref_checks': evidence_ref_checks(
                answer, manifest_files,
                instructions['files'] if instructions else []),
            'unconfirmed': ([t['path'] + ': ' + str(t.get('reason'))
                             for t in manifest['truncations']
                             if t['path'] not in fetched_paths]
                            + [p + ': 未確認申告' for p in declared_unconfirmed
                               if p not in truncated_paths]
                            + (['本文未到達'] if not answer else [])),
            'coverage': system_coverage,
            'coverage_source': 'system_manifest',
            # 範囲内のみは監督指定またはモデル申告による範囲限定で
            # あり、範囲外不存在の断定が本文に混ざっていないかは
            # 形式で検知できない（§29・§46）。
            'coverage_note': (
                '範囲内のみ: 結論の範囲限定が本文にも現れているか、'
                '範囲外の不存在を断定していないかを呼び出し側で確認すること'
                if '範囲内のみ' in system_coverage.values() else None),
            'context_summarization': {'summarized': summarized_total,
                                      'omitted': omitted_total},
            # 結果応答では供給範囲の要点だけ（§45）。詳細は回収応答。
            'context_manifest': manifest_summary(manifest),
            # 回収時にも予算目安を出す（§37・§44）。結果応答では
            # 要点だけを示し、詳細集計は一覧に残す。今回分を含む
            # 実績で次回投入の判断材料にし、自動判定はしない。
            'budget_guidance': self._sessions.budget_guidance(
                model=resolved_model, thinking=thinking,
                detail='summary', budget_class=budget_name),
            'continuation': ({'session_id': sid,
                              'how': 'delegate_* に session_id を指定して継続'}
                             if final_status != 'complete' else None),
            # 採否未記録の案内（§42）。未記録のときだけ出し、
            # 記録を必須化しない。
            'outcome': None,
            'outcome_prompt': outcome_prompt(sid, final_status, None),
            **({'web_sources': status} if status else {}),
        }
        if instructions is not None:
            envelope.update({
                'workspace': workspace,
                'project_instructions': instructions['files'],
                'project_instructions_missing': instructions['missing'],
                'project_instruction_conflicts': instructions.get('conflicts', []),
                'project_instruction_conflict_check': instructions.get('conflict_check'),
                'project_instruction_state': instructions['state'],
                'project_instruction_unresolved': instructions['unresolved']})
        # 取消が先に確定していたら最終状態を上書きしない（§31）。
        saved = self._sessions.update_if_status(
            sid, 'running', status=final_status, phase=envelope['phase'],
            attempts=attempts, partial_answer=envelope['partial_answer'],
            phase_history=list(phase.get('phase_history') or []),
            thinking_chars=envelope['thinking_chars'],
            progress_summary=envelope['progress_summary'],
            answer=answer, manifest=manifest,
            context_summarization=envelope['context_summarization'],
            elapsed_seconds=elapsed, counted_seconds=round(spent, 3))
        if saved is None:
            current = self._sessions.get(sid) or {}
            envelope['status'] = current.get('status', final_status)
            envelope['partial_answer'] = current.get('partial_answer', '')
            envelope['continuation'] = current.get('continuation')
            envelope['cancel_requested'] = bool(
                current.get('cancel_requested_at'))
            envelope['cancel_requested_at'] = current.get(
                'cancel_requested_at')
            envelope['outcome'] = (current.get('outcome') or {}).get(
                'outcome')
            envelope['outcome_prompt'] = outcome_prompt(
                sid, envelope['status'], envelope['outcome'])
            return envelope
        # 作業セッションへ到達点・未達条件・継続入口を残す（checkpoint）。
        # 追加取得分の証拠参照も実取得分だけを足す。
        link = dict((self._work_sessions.get(wid) or {}).get(
            'delegation_link') or {})
        link['state'] = STATUS_MAP.get(final_status, final_status)
        self._work_sessions.update(
            wid, status=STATUS_MAP.get(final_status, final_status),
            delegation_link=link,
            evidence_refs=evidence_from_manifest(manifest_files),
            checkpoint={'unconfirmed': envelope['unconfirmed'],
                        'failure_code': failure_code,
                        'continuation': envelope['continuation'],
                        'elapsed_seconds': elapsed})
        return envelope







    # 実測で検証済みのコンテキスト上限だけを自動採用する。計測が無い、
