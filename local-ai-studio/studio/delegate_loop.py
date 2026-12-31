# 委任生成ループの追加取得・形式検証（設計ID B/T/E、委任と調査の設計 §34で
# 機能分割）。意味判断はモデルに残し、ここは読取境界・文脈予算・形式
# 検証・状態記録だけを担う。状態は呼び出し側と共有する可変コレクション
# （attempts・fetched_sections等）をその場で更新し、スカラーは戻り値で返す。
"""Fetch-round and validation-round helpers for the delegation loop."""
from .delegate_commands import parse_command_request
from .delegation_session import (CORRECTION_MAX, FETCH_MAX,
                                 compact_fetched_sections,
                                 continuation_slice, derive_coverage,
                                 evidence_ranges, fetch_share,
                                 parse_fetch_requests,
                                 progress_extension, sha256_text,
                                 validate_answer)
from .line_numbers import number_lines
from .textutil import estimate, fit_text


class DelegateLoopMixin:
    """追加取得ラウンドと形式検証・訂正ラウンド。動作は分割前と同一。"""

    def _loop_fetch(self, answer, workspace, full_prompt, ceiling_tokens,
                    budget, counted_total, budget_total, extended,
                    current_prompt, attempts, fetches, seen_fetch,
                    fetched_sections, fetched_paths, incomplete_paths,
                    next_starts, supplied_ranges, fetched_tokens,
                    summarized_total, omitted_total, manifest_files,
                    manifest_paths, final_status, failure_code,
                    command_text=None):
        """追加取得要求を処理する。戻り値の先頭が次の動作。

        command_text は、同じ回答で頼まれた調査コマンドの結果（§104）。
        追加取得と同じ1往復として数え、同じ文脈の配分に収める。

        'continue' は再生成、'break' は確定、None は形式検証へ進む。
        """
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
        if (reqs and fresh or command_text) and fetches < FETCH_MAX:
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
            if command_text:
                shown = fit_text(command_text, fetch_share(
                    ceiling_tokens, estimate(full_prompt), fetched_tokens,
                    len(fresh) + 1))
                if len(shown) < len(command_text):
                    # 後ろはさらに切られることがあるので、見出しの直後に書く。
                    shown = shown.replace(
                        '\n', '\n（文脈の予算のため途中まで。続きが要るなら'
                        '命令側で絞り込む）\n', 1)
                fetched_tokens += estimate(shown)
                got_sections.append(shown)
            for r in fresh:
                seen_fetch.add((r['path'], r.get('start'), r.get('end')))
                try:
                    start = r['start'] if type(r.get('start')) is int else 1
                    end = r['end'] if type(r.get('end')) is int else start + 399
                    got = self._delegate_read_range(
                        workspace, r['path'], start,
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
                    numbered = number_lines(got['text'], start)
                    section_text = fit_text(numbered, share)
                    truncated_fetch = len(section_text) < len(numbered)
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
            if fresh:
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
            _compacted, summarized, omitted = \
                compact_fetched_sections(
                    fetched_sections,
                    estimate(full_prompt + memo), ceiling_tokens)
            fetched_sections[:] = _compacted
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
                                   'これ以上fetch_requestsや'
                                   'command_requestsを返さず、'
                                   '取得済み範囲で回答し未確認範囲を'
                                   '明示すること。'
                                   if fetches >= FETCH_MAX else
                                   'まだ不足する場合は再度'
                                   'fetch_requestsを含めて返すこと。')
                              + ('コマンドの結果は、そこで分かった範囲'
                                 'だけを根拠にすること。'
                                 if command_text else ''))
            return ('continue', current_prompt, budget_total, extended,
                    fetches, fetched_tokens, summarized_total,
                    omitted_total, final_status, failure_code)
        if reqs and not fresh and not command_text:
            # 重複要求で進展しない回答を complete にしない。
            attempts.append({'kind': 'fetch', 'status': 'no_progress'})
            final_status = 'partial'
            failure_code = 'fetch_no_progress'
            return ('break', current_prompt, budget_total, extended,
                    fetches, fetched_tokens, summarized_total,
                    omitted_total, final_status, failure_code)
        if (reqs or parse_command_request(answer)) \
                and fetches >= FETCH_MAX:
            attempts.append({'kind': 'fetch', 'status': 'exhausted'})
            final_status = 'partial'
            failure_code = 'fetch_exhausted'
            return ('break', current_prompt, budget_total, extended,
                    fetches, fetched_tokens, summarized_total,
                    omitted_total, final_status, failure_code)
        return (None, current_prompt, budget_total, extended, fetches,
                fetched_tokens, summarized_total, omitted_total,
                final_status, failure_code)

    def _loop_validate(self, answer, output_format, full_prompt,
                       current_prompt, attempts, corrections,
                       manifest_paths, manifest_files, truncated_paths,
                       partial_entries, supplied_ranges, fetched_paths,
                       final_status, failure_code, parse_error,
                       system_coverage, declared_unconfirmed,
                       instruction_files=(), fetched_sections=()):
        """形式検証・カバレッジ確定・訂正判断。戻り値の先頭が次の動作。"""
        # 形式検証と訂正ループ。失敗しても回答は捨てない。根拠引用の
        # 行範囲は供給・追加取得・索引・指示書の和集合で照合する（§47）。
        problem = validate_answer(
            answer, output_format, manifest_paths,
            supplied_ranges=evidence_ranges(manifest_files,
                                            instruction_files))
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
            # 監督指定の範囲限定はシステム生成coverageにする（§46）。
            # ただし切り捨て・未供給・追加取得未完了が残るパスは
            # 指定があっても範囲内のみにせず、未確認として残す。
            incomplete = {f['path'] for f in manifest_files
                          if f.get('truncated') or not f.get('supplied')}
            scoped_paths = [f['path'] for f in partial_entries
                            if f.get('scope_specified')
                            and f.get('supplied')
                            and not f.get('truncated')
                            and f['path'] not in incomplete]
            # 供給状態はシステムがmanifestから生成する（§28）。
            # 未申告・誤申告で訂正予算を使わず、未確認として記録する。
            system_coverage, declared_unconfirmed = derive_coverage(
                answer, output_format, required,
                supplied_paths=[f['path'] for f in manifest_files
                                if f.get('supplied')
                                and not f.get('truncated')
                                and not f.get('partial_range')],
                fetched_paths=sorted(fetched_paths),
                scoped_paths=scoped_paths)
            final_status = 'partial' if declared_unconfirmed else 'complete'
            if declared_unconfirmed:
                failure_code = 'coverage_unconfirmed'
            parse_error = None
            return ('break', current_prompt, corrections, final_status,
                    failure_code, parse_error, system_coverage,
                    declared_unconfirmed)
        parse_error = problem[0]
        if corrections >= CORRECTION_MAX:
            final_status = 'format_error'
            failure_code = 'format_error'
            return ('break', current_prompt, corrections, final_status,
                    failure_code, parse_error, system_coverage,
                    declared_unconfirmed)
        # 訂正の後には必ず生成の記録が並ぶ。前の訂正の理由と比べる（§21）。
        before = [a for a in attempts if a.get('kind') == 'correction']
        if before and before[-1].get('error') == parse_error:
            final_status = 'format_error'
            failure_code = 'format_error'
            return ('break', current_prompt, corrections, final_status,
                    failure_code, parse_error, system_coverage,
                    declared_unconfirmed)
        corrections += 1
        attempts.append({'kind': 'correction', 'error': parse_error,
                         'attempt': corrections})
        # 訂正でも追加取得結果を落とさない。取得範囲の引用を直すには
        # 取得本文が要り、落とすと訂正が推測になる（§47）。
        fetched = ('\n\n【追加取得結果】\n'
                   + '\n\n'.join(fetched_sections)
                   if fetched_sections else '')
        current_prompt = (full_prompt + fetched
                          + '\n\n【前回回答】\n' + answer[:12000]
                          + '\n\n【訂正指示】' + problem[0] + '。'
                          + problem[1] + '。内容は維持して形式だけ直すこと。')
        return ('continue', current_prompt, corrections, final_status,
                failure_code, parse_error, system_coverage,
                declared_unconfirmed)
