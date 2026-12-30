# 委任の文脈構築（設計ID B/T/E、委任と調査の設計 §33で機能分割）。
# 予算計算・ファイル供給・manifest・プロンプト組み立てを担い、
# 生成ループ（追加取得・訂正・結果確定）とは分離する。
"""Delegation context construction (budget, manifest, prompt)."""
import json

from .context import ceiling
from .delegate_commands import GUIDANCE as COMMAND_GUIDANCE
from .delegation_session import (FETCH_MAX, FETCH_RESERVE_TOKENS,
                                 SUMMARIZE_RESERVE_TOKENS,
                                 build_file_context, coverage_table,
                                 normalize_carried_answer)
from .line_numbers import GUIDE as LINE_GUIDE
from .textutil import estimate


class DelegateContextMixin:
    """文脈予算・供給ファイル・manifest・依頼文を組み立てる層。"""

    def _delegate_read_range(self, workspace, path, start, end):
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

    def _build_delegate_context(self, *, role, base_prompt, status,
                                workspace, files, resolved_model, thinking,
                                budget, budget_name, output_format, purpose,
                                acceptance, previous, session_id,
                                continuation_context, instructions,
                                commands=False):
        """文脈を組み立て、生成ループが必要な材料をdictで返す。

        manifestは永続記録へそのまま入るdictであり、型を別に作ると
        記録形式と二重管理になるためdictのまま受け渡す（§33）。
        """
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

        def _reader(path, start=1, end=None):
            # 範囲指定時はその範囲だけ、無指定時は全文を400行ずつ継ぐ。
            first_end = end if end is not None else start + 399
            got = self._delegate_read_range(workspace, path, start, first_end)
            text = got['text']
            nxt = got['end'] + 1
            last = end if end is not None else got['total_lines']
            while nxt <= last and len(text) < 200000:
                part = self._delegate_read_range(
                    workspace, path, nxt, min(nxt + 399, last))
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
                          '解釈せず、矛盾箇所を明示し、影響する変更の提案を'
                          '保留すること。影響しない部分は続けて答えること）')
        if files_section:
            head.append('【供給ファイル本文】' + LINE_GUIDE + '。'
                        '根拠引用は [根拠: path] 形式。'
                        '形式の外にパスと行範囲だけを書いた表記は未照合'
                        'として提示されるため、引用はこの形式で書くこと。'
                        '行番号を付ける場合は供給範囲・追加取得範囲・'
                        '索引行・指示書の注入範囲内だけを指すこと。'
                        '索引行は定義・見出しの存在確認にだけ使い、'
                        '本文の挙動説明は本文範囲を引用するか'
                        '追加取得すること。\n'
                        + files_section)
        truncated_paths = [f['path'] for f in manifest_files
                           if f.get('truncated') or not f.get('supplied')]
        # 範囲指定供給は切り捨てではないが範囲外は未供給。範囲外の
        # 不存在を断定させないため、カバレッジ申告の対象に含める。
        partial_entries = [f for f in manifest_files
                           if f.get('partial_range') and f.get('supplied')]
        partial_paths = [f['path'] for f in partial_entries]
        # 監督指定の範囲限定はシステムが記録する（§46）。申告を
        # 要求するのは、指定でない部分供給だけに限る。
        scoped_paths = [f['path'] for f in partial_entries
                        if f.get('scope_specified')
                        and not f.get('truncated')]
        unscoped_partial_paths = [p for p in partial_paths
                                  if p not in scoped_paths]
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
                # 例に出るのは渡したファイルだけなので、ほかも取れると明示する。
                # 書かないと、読んでいない import 先の中身を推測で断定した。
                + '\n情報が不足する場合は推測せず、追加取得を要求できる。'
                  '渡していないファイル（import 先・呼び出し元など）も、'
                  'path に書けば取得できる。読んでいないファイルの中身を'
                  '根拠にする前に、必ず取得すること。'
                  '要求は次の形式のJSONを含めること（前後に短いメモを'
                  '書いてよく、メモは次回へ引き継がれる）。追加取得が'
                  '必要な場合は長い説明を書かず、要求だけを短く返すこと: ' + example
                + '\n定義名の存在確認は索引で足りる場合は索引行を根拠に答え、挙動の説明は本文範囲の引用か追加取得で裏付けること。追加取得は対象定義の前後100行以内に絞ること。start/endは索引の行番号から対象定義を含む範囲を指定する'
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
                + ('\n範囲指定供給ファイル（' + ', '.join(scoped_paths)
                   + '）は監督側が範囲を指定した供給であり、供給範囲の'
                     '外が未供給である。範囲外にある定義・メソッド等の'
                     '不存在を断定してはならない。範囲内のみであることは'
                     'システムが記録するため申告は不要。範囲外が必要なら'
                     '追加取得を要求し、結論が範囲内で成立しない場合は'
                     '冒頭に [カバレッジ: ' + scoped_paths[0] + '=未確認] '
                     'の形式で、各ファイルの実パスで申告すること。'
                   if scoped_paths else '')
                + ('\n部分供給ファイル（'
                   + ', '.join(unscoped_partial_paths)
                   + '）は供給範囲の外が未供給である。範囲外にある定義・'
                     'メソッド等の不存在を断定してはならない。範囲外が'
                     '必要なら追加取得を要求し、結論が供給範囲内のみで'
                     '成立する場合は冒頭に '
                     '[カバレッジ: ' + unscoped_partial_paths[0]
                     + '=範囲内のみ] '
                     'の形式で、各ファイルの実パスで申告を付けること。'
                     '供給状態の申告は不要であり、申告が無ければ未確認'
                     'として部分回答に記録される。'
                   if unscoped_partial_paths else ''))
        if commands:
            guidance += COMMAND_GUIDANCE
        if output_format == 'json':
            head.append('出力はJSONオブジェクトだけにすること。'
                        'カバレッジ申告は coverage オブジェクト'
                        '（path: 範囲内のみ/追加取得済/未確認）で示すこと。')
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
        return {'manifest': manifest, 'manifest_files': manifest_files,
                'full_prompt': full_prompt, 'ceiling_tokens': ceiling_tokens,
                'truncated_paths': truncated_paths,
                'partial_entries': partial_entries,
                'partial_paths': partial_paths}
