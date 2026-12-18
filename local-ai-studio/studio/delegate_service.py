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
                         ROLES as DELEGATION_ROLES,
                         classify_delegate_failure,
                         delegate_failure_message,
                         model_for as delegation_model, new_partial_sink,
                         partial_answer_of, validate_override)
from .context import ceiling
from .delegation_session import (CORRECTION_MAX, EXTENSION_RATIO, FETCH_MAX,
                                 FETCH_RESERVE_TOKENS, ResourceWaitTimeout,
                                 SessionStore, build_file_context,
                                 compact_fetched_sections,
                                 continuation_slice, coverage_table,
                                 derive_coverage,
                                 evidence_refs, fetch_share,
                                 normalize_carried_answer,
                                 parse_fetch_requests, parse_file_spec,
                                 resource_wait_limit,
                                 SUMMARIZE_RESERVE_TOKENS,
                                 progress_extension,
                                 resolve_budget, sha256_text,
                                 validate_answer, validate_coverage)
from .project_instructions import collect_instructions, require_instructions
from .delegate_queries import DelegateQueriesMixin
from .delegate_runtime import DelegateRuntimeMixin
from .delegate_web import DelegateWebMixin
from .work_session import STATUS_MAP, WorkSessionStore, evidence_from_manifest
from .textutil import estimate, fit_text


class DelegateService(DelegateRuntimeMixin, DelegateWebMixin,
                      DelegateQueriesMixin):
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
        self._sessions.mark_interrupted()
        self._work_sessions.mark_interrupted()

    # 委任セッション（設計ID T第1段階）。予算・文脈manifest・訂正/追加取得
    # ループ・却下理由・結果エンベロープを一つのセッションとして扱う。
    # 役割はモデルと雛形の既定値であり、目的の自由記述で上書きできる。



    def record_health(self):
        """記録破損の隔離状況をhealthへ出すための入口（§32）。"""
        return {'delegation_sessions': self._sessions.record_health(),
                'work_sessions': self._work_sessions.record_health()}

    def _instruction_scope(self, root, file_specs):
        """指示書探索の起点を決める。入れ子ワークスペースは親の規約を継ぐ。

        self（アプリ本体）は project（プロジェクトルート）の内側にあり、
        CLAUDE.md は親側にある。登録済みワークスペースのうち対象ルートを
        含む最も浅いものを起点にし、files はその相対パスへ直す。これで
        self 指定でも project 指定でも同じ指示書が注入される。登録外の
        親ディレクトリへは広げない（安全境界は登録範囲のまま）。
        """
        root = Path(root).resolve()
        registered = self.config.get('development', {}).get('workspaces', {})
        candidates = []
        if isinstance(registered, dict):
            for value in registered.values():
                cand = Path(value)
                if not cand.is_absolute():
                    cand = Path(self.base) / cand
                cand = cand.resolve()
                if cand == root or cand in root.parents:
                    candidates.append(cand)
        scope = min(candidates, key=lambda c: len(c.parts)) if candidates else root
        prefix = root.relative_to(scope).as_posix()
        paths = [(f'{prefix}/{path}' if prefix != '.' else path)
                 for path, _s, _e in file_specs]
        return scope, paths



    async def specialist(self, role, prompt, fetch_urls=True, workspace=None,
                         files=None, model=None, thinking=None,
                         budget_class=None, budget_seconds=None, purpose=None,
                         acceptance=None, output_format='prose',
                         session_id=None, parent_work_session_id=None,
                         continuation_context=None, async_mode=False):
        if not isinstance(async_mode, bool):
            raise ValueError('async_mode must be a boolean')
        holder = {}
        ready = asyncio.Event()
        def _on_session_created(sid, wid):
            holder.update(session_id=sid, work_session_id=wid)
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
            continuation_context=continuation_context,
            _on_session_created=_on_session_created))
        holder['task'] = task
        self._track_background(task, holder)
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
            return {'status': 'running', 'async_mode': True,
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

    async def _specialist_impl(self, role, prompt, fetch_urls=True, workspace=None, files=None,
                         model=None, thinking=None, budget_class=None,
                         budget_seconds=None, purpose=None, acceptance=None,
                         output_format='prose', session_id=None,
                         parent_work_session_id=None,
                         continuation_context=None,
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
            instructions = require_instructions(
                collect_instructions(*self._instruction_scope(root, file_specs)),
                workspace=workspace)
        # 継続時は前回セッションの却下理由・部分回答を文脈へ含める（T-06）。
        previous = None
        claim_token = None
        if session_id is not None:
            previous = self._sessions.get(session_id)
            if previous is None:
                raise ValueError('Unknown delegation session: ' + str(session_id))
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
            base_prompt, status = await self.with_web_sources(base_prompt)
        # 文脈予算: 実効長の60%以内を初期配分とし、指示書・依頼分と
        # 追加取得/訂正往復の予約を引く。単位は文字数ではなく推定
        # トークン（コードはASCII主体で、文字数換算だと予算を半分以下
        # しか使えず対象関数が先頭切り捨てで落ちる）。
        try:
            ceiling_tokens = ceiling(self.config, resolved_model) if resolved_model else 16384
        except Exception:
            ceiling_tokens = 16384
        # 実行時VRAMポリシーは期限切れでも安全側の上限として使う。
        # 委任文脈を組んだ後にポリシーが更新されて生成側上限だけ下がると、
        # 文脈予算内のはずの依頼が context budget insufficient で全損する
        # （実機確認）。古い上限で組む分には安全側に倒れる。
        runtime = self.config.get('_runtime_vram_policy') or {}
        runtime_limit = (runtime.get('limits') or {}).get(resolved_model)
        if type(runtime_limit) is int and runtime_limit > 0:
            ceiling_tokens = min(ceiling_tokens, runtime_limit)
        token_budget = max(0, int(ceiling_tokens * 0.6)
                           - estimate(base_prompt)
                           - estimate(instructions['text'] if instructions else '')
                           - 800)

        def _read_range(path, start, end):
            # read_source は文字数上限で範囲を拒否することがある。その場合は
            # 範囲を半分に狭めて再試行し、未供給（unreadable）に倒さない。
            span = end - start + 1
            while True:
                try:
                    return self.jobs.read_source(
                        workspace, path, start, start + span - 1)
                except Exception:
                    if span <= 25:
                        raise
                    span = max(25, span // 2)

        def _reader(path, start=1, end=None):
            # 範囲指定時はその範囲だけ、無指定時は全文を400行ずつ継ぐ。
            first_end = end if end is not None else start + 399
            got = _read_range(path, start, first_end)
            text = got['text']
            nxt = got['end'] + 1
            last = end if end is not None else got['total_lines']
            while nxt <= last and len(text) < 200000:
                part = _read_range(path, nxt, min(nxt + 399, last))
                text += part['text']
                nxt = part['end'] + 1
            return {'text': text, 'total_lines': got['total_lines'],
                    'start': start, 'end': min(last, got['total_lines'])}

        manifest_files, files_section = build_file_context(
            _reader, files, token_budget) if workspace else ([], '')
        manifest = {
            'purpose': purpose, 'acceptance': acceptance,
            'workspace': workspace, 'role': role, 'model': resolved_model,
            'thinking': thinking, 'budget_seconds': budget,
            'budget_class': budget_name, 'output_format': output_format,
            'instruction_files': instructions['files'] if instructions else [],
            'files': manifest_files,
            'web_sources': status,
            'previous_session_id': session_id,
            'rejections': (previous or {}).get('rejections', []),
            'context_token_budget': token_budget,
            'context_ceiling_tokens': ceiling_tokens,
            'truncations': [f for f in manifest_files if f.get('truncated')
                            or not f.get('supplied')],
        }
        session = self._sessions.create({
            'role': role, 'model': resolved_model, 'thinking': thinking,
            'status': 'running', 'phase': 'waiting_resource',
            'manifest': manifest, 'partial_answer': '', 'prompt': prompt,
            'parent_session_id': session_id})
        sid = session['session_id']
        if claim_token is not None:
            self._sessions.bind_continuation_claim(
                session_id, 'session_id', claim_token, sid)
        # 作業セッションを作成し、継続元があれば親子リンクを記録する。
        # 証拠は実取得ファイルの参照だけ（生成文は証拠にしない）。
        work = self._work_sessions.create({
            'goal': (purpose or prompt)[:500], 'acceptance': acceptance,
            'status': 'running', 'workspace': workspace,
            'role': role, 'model': resolved_model,
            'parent_work_session_id': (parent_work_session_id
                                       or (previous or {}).get('work_session_id')),
            'parent_delegation_id': session_id,
            # 委任リンク（B/T、DESIGN_RECORD §26）: 子は親の主体を
            # 継承し、予算・モデル・目的・状態を親子で追える形に残す。
            'delegation_link': {
                'parent_work_session_id': (parent_work_session_id
                                           or (previous or {}).get(
                                               'work_session_id')),
                'parent_delegation_id': session_id,
                'delegation_id': sid,
                'role': role, 'model': resolved_model,
                'purpose': (purpose or prompt)[:500],
                'budget_class': budget_name, 'budget_seconds': budget,
                'state': 'running'},
            'delegation_ids': [sid], 'job_ids': [],
            'evidence_refs': evidence_from_manifest(manifest_files),
            'checkpoint': {'unconfirmed': [
                f['path'] for f in manifest_files
                if f.get('truncated') or not f.get('supplied')]}})
        wid = work['work_session_id']
        self._sessions.update(sid, work_session_id=wid)
        if _on_session_created is not None:
            _on_session_created(sid, wid)
        head = []
        if purpose:
            head.append('【目的】\n' + purpose)
        if acceptance:
            head.append('【受入条件】\n' + acceptance)
        if previous:
            rej = previous.get('rejections', [])
            if rej:
                head.append('【前回却下理由】同じ誤りを繰り返さないこと。\n'
                            + '\n'.join('- ' + str(r.get('category')) + ': '
                                        + str(r.get('text')) for r in rej))
            if previous.get('prompt'):
                head.append('【前回依頼】\n' + previous['prompt'][:4000])
            prev_answer = previous.get('partial_answer') or previous.get('answer')
            if prev_answer:
                # 前回のカバレッジ申告は今回の供給には無効なので除去し、
                # 申告は今回のカバレッジ表で新たに付けさせる（§26）。
                head.append('【前回回答】却下理由を踏まえて直すこと。'
                            '前回のカバレッジ申告は除去済みであり、申告は'
                            '今回の供給状態で新たに付けること。\n'
                            + normalize_carried_answer(prev_answer)[:8000])
        if continuation_context:
            head.append('【checkpoint継続】\n' + continuation_context)
        if instructions is not None:
            head.append(instructions['text']
                        + '\n（指示同士、または指示と依頼が矛盾する場合は、勝手に'
                          '解釈して回答せず、矛盾箇所を明示して停止すること）')
        if files_section:
            head.append('【供給ファイル本文】根拠引用は [根拠: path] 形式。\n'
                        + files_section)
        truncated_paths = [f['path'] for f in manifest_files
                           if f.get('truncated') or not f.get('supplied')]
        # 範囲指定供給は切り捨てではないが範囲外は未供給。範囲外の
        # 不存在を断定させないため、カバレッジ申告の対象に含める。
        partial_entries = [f for f in manifest_files
                           if f.get('partial_range') and f.get('supplied')]
        partial_paths = [f['path'] for f in partial_entries]
        guidance = ''
        if workspace:
            # カバレッジ表と追加取得ガイダンスは依頼文の後（最終指示位置）
            # に置く。本文の直後・依頼の前では依頼文に支配されて誘導が
            # 発動しなかった（Q-01実例）。実パスを埋めた例を示し、モデル
            # は範囲調整だけをすればよい形にする。
            example_paths = (truncated_paths or partial_paths
                             or [f['path'] for f in manifest_files[:1]])
            example = json.dumps({'fetch_requests': [
                {'path': p, 'start': 1, 'end': 400, 'reason': '未供給範囲の確認'}
                for p in example_paths]}, ensure_ascii=False)
            guidance = (
                '【カバレッジと追加取得】\n' + coverage_table(manifest_files)
                + '\n情報が不足する場合は推測せず、追加取得を要求できる。'
                  '要求は次の形式のJSONを含めること（前後に短いメモを'
                  '書いてよく、メモは次回へ引き継がれる）。追加取得が'
                  '必要な場合は長い説明を書かず、要求だけを短く返すこと: ' + example
                + '\n定義名の確認は索引で足りる場合は索引を根拠に答え、追加取得は対象定義の前後100行以内に絞ること。start/endは索引の行番号から対象定義を含む範囲を指定する'
                  'こと（1回最大400行、追加取得は最大'
                + str(FETCH_MAX) + '回）。'
                + ('\n切り捨て/未供給ファイル（' + ', '.join(truncated_paths)
                   + '）の未供給範囲の内容を推測で書いてはならない。'
                     '供給状態の申告は不要であり、システムが記録する。'
                     '結論が供給範囲内のみで成立する場合だけ冒頭に '
                     '[カバレッジ: ' + truncated_paths[0] + '=範囲内のみ] '
                     'と各ファイルの実パスで申告すること。申告が無ければ'
                     '未確認として部分回答に記録される。'
                   if truncated_paths else '')
                + ('\n範囲指定供給ファイル（' + ', '.join(partial_paths)
                   + '）は供給範囲の外が未供給である。範囲外にある定義・'
                     'メソッド等の不存在を断定してはならない。範囲外が'
                     '必要なら追加取得を要求し、結論が供給範囲内のみで'
                     '成立する場合は冒頭に '
                     '[カバレッジ: ' + partial_paths[0] + '=範囲内のみ] '
                     'の形式で、各ファイルの実パスで申告を付けること。'
                     '供給状態の申告は不要であり、申告が無ければ未確認'
                     'として部分回答に記録される。'
                   if partial_paths else ''))
        if output_format == 'json':
            head.append('出力はJSONオブジェクトだけにすること。'
                        'カバレッジ申告は coverage オブジェクト'
                        '（path: 追加取得済/未確認）で示すこと。')
        # 追加文脈が無い場合は依頼文をそのまま渡す（従来挙動の維持）。
        parts = head + ['【依頼】\n' + base_prompt]
        if guidance:
            parts.append(guidance)
        full_prompt = '\n\n'.join(parts) if head or guidance else base_prompt
        # 取得配分の実測記録（§28）。予約調整の根拠をmanifestへ残す。
        manifest['input_breakdown'] = {
            'base_prompt_tokens': estimate(base_prompt),
            'instructions_tokens': estimate(
                instructions['text'] if instructions else ''),
            'files_supplied_tokens': sum(
                f.get('tokens_supplied', 0) for f in manifest_files),
            'guidance_tokens': estimate(guidance),
            'full_prompt_tokens': estimate(full_prompt),
            'ceiling_tokens': ceiling_tokens,
            'fetch_reserve_tokens': FETCH_RESERVE_TOKENS,
            'summarize_reserve_tokens': SUMMARIZE_RESERVE_TOKENS}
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
        phase = {'phase': 'waiting_resource'}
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
        def _save_progress(sink, phase):
            partial, _tr = partial_answer_of(sink)
            partial = self.jobs.events_store.clean(partial)
            # 取消要求中（§32）の表示を進捗保存で上書きしない。
            current = self._sessions.get(sid) or {}
            shown_phase = ('cancel_requested'
                           if current.get('phase') == 'cancel_requested'
                           else phase.get('phase'))
            self._sessions.update_if_status(
                sid, 'running', phase=shown_phase,
                partial_answer=partial[:PARTIAL_ANSWER_MAX_CHARS],
                attempts=list(attempts),
                elapsed_seconds=round(time.monotonic() - started, 3))

        while True:
            sink = new_partial_sink()
            if sid in self._active:
                self._active[sid]['sink'] = sink
            attempt_started = time.monotonic()
            remaining = budget_total - counted_total
            if remaining <= 0:
                final_status = 'partial' if answer else 'budget_exceeded'
                failure_code = 'deadline_exceeded'
                break
            try:
                answer, counted, ext = await self._run_budgeted(
                    role, current_prompt, model, thinking, remaining, sink, phase,
                    on_progress=_save_progress)
                counted_total += counted
                extended = extended or ext
            except ResourceWaitTimeout as e:
                partial, _tr = partial_answer_of(sink)
                answer = partial or answer
                final_status = 'waiting_resource'
                failure_code = 'resource_wait_timeout'
                last_error = str(e)[:500]
                attempts.append({'kind': 'generate',
                                 'status': 'waiting_resource',
                                 'error': last_error,
                                 'elapsed_seconds': round(
                                     time.monotonic() - attempt_started, 3)})
                break
            except asyncio.TimeoutError:
                partial, _tr = partial_answer_of(sink)
                answer = partial or answer
                counted_total = budget_total
                final_status = 'partial' if answer else 'budget_exceeded'
                failure_code = 'deadline_exceeded'
                attempts.append({'kind': 'generate', 'status': final_status,
                                 'elapsed_seconds': round(time.monotonic() - attempt_started, 3),
                                 'partial_chars': len(answer)})
                break
            except asyncio.CancelledError:
                # 取消入口（§31）・資源待ち取消のどちらでも到達点を
                # 残す。最終状態が既に記録済みなら上書きしない。
                partial, _tr = partial_answer_of(sink)
                partial = self.jobs.events_store.clean(partial or answer)
                attempts.append({'kind': 'generate', 'status': 'cancelled',
                                 'elapsed_seconds': round(
                                     time.monotonic() - attempt_started, 3),
                                 'partial_chars': len(partial)})
                self._sessions.update_if_status(
                    sid, 'running', status='cancelled', phase='done',
                    failure_code='cancelled_by_caller', attempts=attempts,
                    partial_answer=partial[:PARTIAL_ANSWER_MAX_CHARS],
                    continuation={'session_id': sid,
                                  'work_session_id': wid,
                                  'how': 'delegate_* に session_id を'
                                         '指定して継続'})
                self._work_sessions.update(
                    wid, status='cancelled',
                    checkpoint={'unconfirmed': [],
                                'failure_code': 'cancelled_by_caller',
                                'continuation': {
                                    'work_session_id': wid,
                                    'how': 'continue_work_session で継続'}})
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
                attempts.append({'kind': 'generate', 'status': final_status,
                                 'error': last_error,
                                 'elapsed_seconds': round(time.monotonic() - attempt_started, 3)})
                break
            attempts.append({'kind': 'generate', 'status': 'answered',
                             'elapsed_seconds': round(time.monotonic() - attempt_started, 3),
                             'answer_chars': len(answer)})
            # 追加取得要求（意味判断はモデル、安全判定は読取境界）。
            reqs = parse_fetch_requests(answer) if workspace else []
            # 同じ範囲の再要求は無進展で終わらせず、未供給の続きへ変換する。
            fresh = []
            for r in reqs:
                req_start = r['start'] if type(r.get('start')) is int else 1
                req_end = r['end'] if type(r.get('end')) is int else req_start + 399
                sliced = continuation_slice(
                    r['path'], req_start, req_end, supplied_ranges)
                if sliced is None:
                    continue
                slice_start, slice_end, continued = sliced
                if (r['path'], slice_start, slice_end) in seen_fetch:
                    continue
                fresh.append({**r, 'start': slice_start, 'end': slice_end,
                              **({'continued_from': [req_start, req_end]}
                                 if continued else {})})
            if reqs and fresh and fetches < FETCH_MAX:
                # 追加取得という進展があるのに再生成の時間が残らない場合は
                # 1回だけ延長する（初回生成が予算を使い切る実例への対策）。
                extra = progress_extension(budget, counted_total, extended)
                if extra:
                    extended = True
                    budget_total += extra
                    attempts.append({'kind': 'budget_extension',
                                     'seconds': extra,
                                     'reason': 'fetch_progress'})
                fetches += 1
                got_sections = []
                for r in fresh:
                    seen_fetch.add((r['path'], r.get('start'), r.get('end')))
                    try:
                        start = r['start'] if type(r.get('start')) is int else 1
                        end = r['end'] if type(r.get('end')) is int else start + 399
                        got = _read_range(r['path'], start,
                                          min(end, start + 399))
                        # 追加取得分を無制限に積むと次回生成が文脈上限を
                        # 超えて全損する。残り文脈予算を要求数で分け、
                        # 超過分は切り捨てを明示して次回取得へ回す。
                        # 生成予算・system文・前回メモ・見出し分も予約する。
                        # 予約不足だと上限を数トークン超えて全損する（実機）。
                        # 往復を重ねても積み上げ総量が予算を超えないよう、
                        # 既取得分を引いた残りを分ける。
                        share = fetch_share(
                            ceiling_tokens, estimate(full_prompt),
                            fetched_tokens, len(fresh))
                        section_text = fit_text(got['text'], share)
                        truncated_fetch = len(section_text) < len(got['text'])
                        if truncated_fetch and section_text \
                                and not section_text.endswith('\n') \
                                and '\n' in section_text:
                            section_text = section_text.rsplit('\n', 1)[0] + '\n'
                        supplied_lines = section_text.count('\n')
                        supplied_end = (start + supplied_lines - 1
                                        if supplied_lines else start - 1)
                        next_start = supplied_end + 1 if truncated_fetch else None
                        fetched_tokens += estimate(section_text)
                        note = ('（予算のため一部のみ供給。続きは%s行から。'
                                '同じ範囲を再要求しても続きが供給される）'
                                % next_start if truncated_fetch else '')
                        got_sections.append(
                            f"--- {r['path']} ({start}-{supplied_end}行) ---\n"
                            + section_text + note)
                        manifest_paths.add(r['path'])
                        if truncated_fetch:
                            incomplete_paths.add(r['path'])
                            next_starts[r['path']] = next_start
                            fetched_paths.discard(r['path'])
                        else:
                            incomplete_paths.discard(r['path'])
                            fetched_paths.add(r['path'])
                        supplied_ranges.append(
                            {'path': r['path'],
                             'range': [start, supplied_end]})
                        manifest_files.append(
                            {'path': r['path'], 'supplied': True,
                             'sha256': sha256_text(got['text']),
                             'chars_supplied': len(section_text),
                             'range': [start, got['end']],
                             'supplied_range': [start, supplied_end],
                             'next_start': next_start,
                             'truncated': truncated_fetch,
                             'via': 'fetch_request'})
                    except Exception as e:
                        got_sections.append(
                            f"--- {r['path']} 取得不可: {str(e)[:200]} ---")
                attempts.append({'kind': 'fetch', 'requests': fresh})
                # 取得結果は往復ごとに積み上げる（前回分を落とさない）。
                fetched_sections.extend(got_sections)
                # fetch応答のメモを破棄せず引き継ぐ（思考破棄コストで
                # 追加取得を避ける形にしない）。
                memo = answer[:2000]
                # 積み上げ総量が文脈上限を超えると生成が全損する
                # （実機: 2往復目で context budget insufficient）。
                # 古い取得分は黙って捨てず決定的抽出要約へ置換し（§27）、
                # 要約でも収まらなければ古い要約から落として件数を明示する。
                # 最新取得分は残す。
                # 積み上げ制御は純関数へ分離し、要約置換と本文省略の
                # 件数を実態どおり数える（§29）。単一取得分の切り詰めは
                # 要約置換ではない。
                fetched_sections, summarized, omitted = \
                    compact_fetched_sections(
                        fetched_sections,
                        estimate(full_prompt + memo), ceiling_tokens)
                summarized_total += summarized
                omitted_total += omitted
                if summarized or omitted:
                    attempts.append({'kind': 'context_summarization',
                                     'summarized': summarized,
                                     'omitted': omitted})
                current_prompt = (full_prompt + '\n\n【前回メモ】\n' + memo
                                  + ('\n（文脈予算のため古い追加取得'
                                     + str(summarized)
                                     + '件は要約へ置換、'
                                     + str(omitted)
                                     + '件は本文を省略。証拠参照はmanifestに残る）'
                                     if omitted or summarized else '')
                                  + '\n\n【追加取得結果】\n'
                                  + '\n\n'.join(fetched_sections)
                                  + '\n\n上記を踏まえて依頼へ回答すること。'
                                    + ('追加取得は上限に到達したため、'
                                       'これ以上fetch_requestsを返さず、'
                                       '取得済み範囲で回答し未確認範囲を'
                                       '明示すること。'
                                       if fetches >= FETCH_MAX else
                                       'まだ不足する場合は再度'
                                       'fetch_requestsを含めて返すこと。'))
                continue
            if reqs and not fresh:
                # 重複要求で進展しない回答を complete にしない。
                attempts.append({'kind': 'fetch', 'status': 'no_progress'})
                final_status = 'partial'
                failure_code = 'fetch_no_progress'
                break
            if reqs and fetches >= FETCH_MAX:
                attempts.append({'kind': 'fetch', 'status': 'exhausted'})
                final_status = 'partial'
                failure_code = 'fetch_exhausted'
                break
            # 形式検証と訂正ループ。失敗しても回答は捨てない。
            problem = validate_answer(answer, output_format, manifest_paths)
            if problem is None:
                # カバレッジ申告の網羅検証（形式のみ、意味判断はしない）。
                required = [p for p in truncated_paths
                            if p not in fetched_paths]
                # 範囲外が全て供給済みになった部分供給だけを申告対象
                # から外す。一部だけ取得した場合は申告を要求し続ける。
                partial_uncovered = []
                for f in partial_entries:
                    covered = True
                    for a, b in f.get('outside_ranges') or []:
                        pos = a
                        for r in sorted(
                                (x['range'][0], x['range'][1])
                                for x in supplied_ranges
                                if x.get('path') == f['path'] and x.get('range')):
                            if r[0] <= pos <= r[1] + 1:
                                pos = max(pos, r[1] + 1)
                        if pos <= b:
                            covered = False
                    if not covered and f['path'] not in required:
                        partial_uncovered.append(f['path'])
                required += partial_uncovered
                # 供給状態はシステムがmanifestから生成する（§28）。
                # 未申告・誤申告で訂正予算を使わず、未確認として記録する。
                system_coverage, declared_unconfirmed = derive_coverage(
                    answer, output_format, required,
                    supplied_paths=[f['path'] for f in manifest_files
                                    if f.get('supplied')
                                    and not f.get('truncated')
                                    and not f.get('partial_range')],
                    fetched_paths=sorted(fetched_paths))
                final_status = 'partial' if declared_unconfirmed else 'complete'
                if declared_unconfirmed:
                    failure_code = 'coverage_unconfirmed'
                parse_error = None
                break
            parse_error = problem[0]
            if corrections >= CORRECTION_MAX:
                final_status = 'format_error'
                failure_code = 'format_error'
                break
            if attempts and attempts[-1].get('error') == parse_error:
                final_status = 'format_error'
                failure_code = 'format_error'
                break
            corrections += 1
            attempts.append({'kind': 'correction', 'error': parse_error,
                             'attempt': corrections})
            current_prompt = (full_prompt + '\n\n【前回回答】\n' + answer[:12000]
                              + '\n\n【訂正指示】' + problem[0] + '。'
                              + problem[1] + '。内容は維持して形式だけ直すこと。')
        elapsed = round(time.monotonic() - started, 3)
        envelope = {
            'session_id': sid, 'work_session_id': wid,
            'status': final_status, 'role': role,
            'model': resolved_model, 'thinking': thinking,
            'answer': answer, 'partial_answer': answer if final_status != 'complete' else '',
            'partial_answer_retained': bool(answer and final_status != 'complete'),
            'failure_code': failure_code, 'parse_error': parse_error,
            'error': last_error,
            'elapsed_seconds': elapsed, 'budget_seconds': budget,
            'budget_class': budget_name, 'deadline_seconds': budget,
            'budget_extended': extended,
            'phase': phase.get('phase', 'done'),
            'prompt_chars': len(full_prompt),
            'attempts': attempts, 'corrections': corrections,
            'fetch_rounds': fetches,
            'evidence_refs': evidence_refs(answer),
            'unconfirmed': ([t['path'] + ': ' + str(t.get('reason'))
                             for t in manifest['truncations']
                             if t['path'] not in fetched_paths]
                            + [p + ': 未確認申告' for p in declared_unconfirmed
                               if p not in truncated_paths]
                            + (['本文未到達'] if not answer else [])),
            'coverage': system_coverage,
            'coverage_source': 'system_manifest',
            # 範囲内のみ申告は意味判断であり、範囲外不存在の断定が
            # 本文に混ざっていないかは形式で検知できない（§29）。
            'coverage_note': (
                '範囲内のみ申告: 結論の範囲限定が本文にも現れているか、'
                '範囲外の不存在を断定していないかを呼び出し側で確認すること'
                if '範囲内のみ' in system_coverage.values() else None),
            'context_summarization': {'summarized': summarized_total,
                                      'omitted': omitted_total},
            'context_manifest': manifest,
            'continuation': ({'session_id': sid,
                              'how': 'delegate_* に session_id を指定して継続'}
                             if final_status != 'complete' else None),
            **({'web_sources': status} if status else {}),
        }
        if instructions is not None:
            envelope.update({
                'workspace': workspace,
                'project_instructions': instructions['files'],
                'project_instructions_missing': instructions['missing'],
                'project_instruction_conflicts': instructions.get('conflicts', []),
                'project_instruction_conflict_check': instructions.get('conflict_check')})
        # 取消が先に確定していたら最終状態を上書きしない（§31）。
        saved = self._sessions.update_if_status(
            sid, 'running', status=final_status, phase=envelope['phase'],
            attempts=attempts, partial_answer=envelope['partial_answer'],
            answer=answer, manifest=manifest,
            context_summarization=envelope['context_summarization'],
            elapsed_seconds=elapsed)
        if saved is None:
            current = self._sessions.get(sid) or {}
            envelope['status'] = current.get('status', final_status)
            envelope['partial_answer'] = current.get('partial_answer', '')
            envelope['continuation'] = current.get('continuation')
            return envelope
        # 作業セッションへ到達点・未達条件・継続入口を残す（checkpoint）。
        # 追加取得分の証拠参照も実取得分だけを足す。
        link = dict(work.get('delegation_link') or {})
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
