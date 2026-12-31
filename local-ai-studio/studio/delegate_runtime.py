# 委任の予算実行・進捗保存（設計ID T、委任と調査の設計 §32で機能分割）。
# 資源待ちは生成予算に数えず、進展時は1回延長する。意味判断はしない。
"""Budgeted delegation execution and progress persistence."""
import asyncio
import inspect
import time

from .delegation import (PARTIAL_ANSWER_MAX_CHARS,
                         model_for as delegation_model,
                         partial_answer_of, record_phase)
from .delegation_session import (EXTENSION_RATIO, ResourceWaitTimeout,
                                 resource_wait_limit)


class DelegateRuntimeMixin:
    """予算内でaskを実行し、phase・partialの進捗を保存する層。"""

    # 単発の専門家委任。プロンプト長と役割別期限で上限を切り、
    # 長時間占有を防ぐ。大きな作業は開発ジョブ側へ誘導する設計。
    # workspace を明示した場合は対象プロジェクトの指示ファイル
    # （CLAUDE.md / AGENTS.md / Agents.md、files の親ディレクトリ分も
    # 含む）を収集してプロンプトへ注入し、SHA-256 を結果に記録する。
    # 矛盾や読めない指示書があっても調査は止めず、未解決の点を本文と結果へ
    # 添える（note_unresolved）。workspace 省略時は従来どおり規約注入なし。
    # delegate 失敗の構造化結果。部分回答は成功時の answer と同じ呼び出し側へ
    # 返すものだが、エラー経路の秘匿処理（鍵の伏せ字）と上限は必ず通す。
    # partial_answer_retained は「この結果に partial_answer が入っている」意。
    def _delegate_failure_result(self, error):
        partial=self.jobs.events_store.clean(error.partial_answer)
        truncated=error.partial_truncated or len(partial)>PARTIAL_ANSWER_MAX_CHARS
        return {'error':self.jobs.events_store.clean(str(error))[:2000],
                'failure_code':error.code,
                'partial_answer':partial[:PARTIAL_ANSWER_MAX_CHARS],
                'partial_answer_retained':bool(partial),
                'partial_answer_truncated':truncated}

    # self.ask は注入可能な呼び出し可能オブジェクトで、partial_sink を知らない
    # 旧来の実装（テスト用フェイク等）もあり得る。受け付ける場合だけ渡し、
    # 受け付けない場合は従来動作（partial_answer_retained=false）に倒す。
    def _ask_partial_kwargs(self, sink):
        try:params=inspect.signature(self.ask).parameters
        except (TypeError,ValueError):return {}
        if 'partial_sink' in params or any(p.kind==inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return {'partial_sink':sink}
        return {}

    def _role_model_ok(self, role, config):
        try:delegation_model(role,config);return True
        except ValueError:return False

    def _ask_kwargs(self, sink, phase, generation_tokens=None):
        kwargs = self._ask_partial_kwargs(sink)
        try:
            params = inspect.signature(self.ask).parameters
        except (TypeError, ValueError):
            params = {}
        var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD
                     for p in params.values())
        if 'phase_sink' in params or var_kw:
            kwargs['phase_sink'] = phase
        # 時間予算から決めた出力上限（設計ID T 対策1）。受け付けない
        # 差し替え実装には渡さず、従来の固定値で動かす。
        if generation_tokens is not None and (
                'generation_tokens' in params or var_kw):
            kwargs['generation_tokens'] = generation_tokens
        return kwargs

    async def _run_budgeted(self, role, prompt, model, thinking, budget, sink, phase,
                            on_progress=None, generation_tokens=None,
                            extended=False):
        """予算内でaskを実行する。資源待ちは予算に数えず、進展時は1回延長。

        extended は、この委任で延長が済んだか。済んでいれば延ばさない（§36）。
        """
        # phase遷移は所有層だけが行う（§35）。waiting_resource は
        # GPUロック待ちを所有するエンジン層、loading はロック取得後に
        # 推論を開始する推論層が遷移させる。予算実行層は遷移させず、
        # 予算消費・資源待ち時間の計測だけを担う（二重遷移の解消）。
        phase['budget_limit_seconds'] = float(budget)
        phase['budget_counted_seconds'] = 0.0
        phase['budget_extended'] = False
        phase['budget_extension_reason'] = None
        kwargs = self._ask_kwargs(sink, phase, generation_tokens)
        coro = (self.ask(role, prompt, **kwargs) if model is None and thinking is None
                else self.ask(role, prompt, model=model, thinking=thinking, **kwargs))
        task = asyncio.ensure_future(coro)
        limit = float(budget)
        counted = 0.0
        waited = 0.0
        wait_limit = resource_wait_limit(budget)
        last = time.monotonic()
        last_saved = 0.0
        last_phase = None
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=0.05)
                now = time.monotonic()
                if phase.get('phase') == 'waiting_resource':
                    # 資源待ちは生成予算に数えないが、実時間上限を超えたら
                    # waiting_resource として返し継続入口を残す（§29）。
                    # 無制限だと接続切断と区別できず running が残る。
                    waited += now - last
                else:
                    counted += now - last
                last = now
                # 進捗要約（§35）の材料。延長は確定した時点から上限へ含む。
                phase['budget_limit_seconds'] = limit
                phase['budget_counted_seconds'] = counted
                phase['budget_extended'] = extended
                # 実行中partial・phaseの定期保存（§31）。phase変化時と
                # 2秒間隔で回収側へ進捗を残す。保存失敗で生成を
                # 止めない（記録は補助であり生成が主）。
                if on_progress is not None and (
                        phase.get('phase') != last_phase
                        or now - last_saved >= 2.0):
                    last_saved = now
                    last_phase = phase.get('phase')
                    try:
                        on_progress(sink, phase)
                    except Exception:
                        pass
                if (phase.get('phase') == 'waiting_resource'
                        and waited >= wait_limit and task not in done):
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
                    raise ResourceWaitTimeout(
                        'resource wait exceeded %.0fs' % wait_limit)
                if task in done:
                    return task.result(), counted, extended
                if counted >= limit:
                    partial, _tr = partial_answer_of(sink)
                    # 進展は本文partialと思考量の双方で見る（§36）。
                    # thinking本文は保存せず量だけを進展とする（§34）。
                    thinking_chars = int(
                        phase.get('thinking_chars') or 0)
                    if not extended and (partial or thinking_chars > 0):
                        # 生成が進展している場合だけ最大50%延長する。
                        extended = True
                        limit += budget * EXTENSION_RATIO
                        phase['budget_limit_seconds'] = limit
                        phase['budget_extended'] = True
                        phase['budget_extension_reason'] = (
                            'partial' if partial else 'thinking')
                        continue
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
                    raise asyncio.TimeoutError()
        except asyncio.CancelledError:
            task.cancel()
            raise

    # 長い委任の結果回収（§30）。呼び出し側の経路（MCP経由約270秒等）が
    # 生成より先に切れても、結果を失わないことがあるべき姿。非同期投入
    # ではセッション作成直後に受付を返し、同期経路も切断で生成を取消さ
    # ない。どちらも結果はセッション記録から回収する。
    def _track_background(self, task, holder, work_claim=None):
        self._background_tasks.add(task)
        def _done(done):
            self._background_tasks.discard(done)
            sid_done = holder.get('session_id')
            if sid_done and (self._active.get(sid_done) or {}).get(
                    'task') is done:
                self._active.pop(sid_done, None)
            if work_claim is not None:
                # 続きの記録ができる前に終わったら、作業の継続claimを外す。
                # 結び付け済みなら札が違うので何もしない（T-24）。
                self._work_sessions.release_continuation_claim(
                    work_claim[0], 'work_session_id', work_claim[1])
            if done.cancelled():
                return
            error = done.exception()
            sid = holder.get('session_id')
            if error is not None and sid:
                # 予期しない例外で running のまま残さない。既に最終状態が
                # 記録済みなら上書きしない。
                self._record_failure(sid, error, 'background_error')
        task.add_done_callback(_done)

    def _record_cancelled(self, sid, wid, attempts, partial):
        """取り消された委任と作業に、到達点と続け方を残す。"""
        partial = self.jobs.events_store.clean(partial)
        self._sessions.update_if_status(
            sid, 'running', status='cancelled', phase='done',
            failure_code='cancelled_by_caller', attempts=attempts,
            partial_answer=partial[:PARTIAL_ANSWER_MAX_CHARS],
            continuation={'session_id': sid, 'work_session_id': wid,
                          'how': 'delegate_* に session_id を指定して継続'})
        self._work_sessions.update(
            wid, status='cancelled',
            checkpoint={'unconfirmed': [],
                        'failure_code': 'cancelled_by_caller',
                        'continuation': {
                            'work_session_id': wid,
                            'how': 'continue_work_session で継続'}})

    def _record_failure(self, sid, error, code):
        """実行中のまま終わった委任と作業を、失敗として記録する。"""
        saved = self._sessions.update_if_status(
            sid, 'running', status='failed', phase='done',
            error=str(error)[:500], failure_code=code)
        wid = (saved or {}).get('work_session_id')
        if wid:
            self._work_sessions.update(
                wid, status='failed',
                checkpoint={'unconfirmed': [], 'failure_code': code,
                            'continuation': {
                                'work_session_id': wid,
                                'how': 'continue_work_session で継続'}})

    def _record_start_failure(self, sid, error):
        """生成に入る前の失敗を記録する。元の例外を隠さない。"""
        try:
            self._record_failure(sid, error, 'start_failed')
        except OSError:
            # 記録ファイル自体に書けない。次の起動で中断として片付く。
            pass

