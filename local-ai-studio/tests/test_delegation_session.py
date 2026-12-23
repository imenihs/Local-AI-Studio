# -*- coding: utf-8 -*-
"""設計ID T第1段階: 委任セッション・予算・文脈・訂正ループの単体試験。"""
import tempfile
import unittest
from pathlib import Path

from studio.delegation_session import (
    BUDGET_CLASSES,
    build_file_context, compact_fetched_sections, continuation_slice,
    coverage_declarations,
    coverage_table, derive_coverage,
    evidence_ranges, evidence_refs, fetch_share,
    normalize_carried_answer,
    normalize_evidence_ref, parse_evidence_ref, resource_wait_limit,
    summarize_fetched_section, summarize_input_breakdowns,
    parse_fetch_requests,
    parse_file_spec, progress_extension, resolve_budget,
    validate_answer,
    validate_coverage)


class CarriedAnswerTest(unittest.TestCase):
    def test_coverage_declaration_stripped_on_carry(self):
        # 前回の申告は今回の供給には無効なので引継ぎ時に除去する（§26）。
        answer = ('[カバレッジ: 実パス=追加取得済] 結論です。'
                  '[根拠: studio/a.py]')
        carried = normalize_carried_answer(answer)
        self.assertNotIn('カバレッジ', carried)
        self.assertIn('結論です', carried)
        self.assertIn('[根拠: studio/a.py]', carried)


class BudgetTest(unittest.TestCase):
    def test_budget_classes_and_custom(self):
        self.assertEqual(resolve_budget(), (300, 'standard'))
        self.assertEqual(resolve_budget('quick'), (120, 'quick'))
        self.assertEqual(resolve_budget('deep'), (600, 'deep'))
        self.assertEqual(resolve_budget(budget_seconds=42), (42, 'custom'))
        self.assertEqual(BUDGET_CLASSES,
                         {'quick': 120, 'standard': 300, 'deep': 600})

    def test_fetch_share_keeps_continuation_usable(self):
        # 2回目の取得でも数行だけにならない配分であること。
        self.assertGreater(fetch_share(16384, 5500, 2900, 1), 4000)
        self.assertEqual(fetch_share(8192, 7000, 3000, 1), 600)

    def test_progress_extension_only_when_remaining_is_low(self):
        self.assertEqual(progress_extension(120, 118, False), 60.0)
        self.assertEqual(progress_extension(120, 10, False), 0.0)
        self.assertEqual(progress_extension(120, 118, True), 0.0)

    def test_resource_wait_limit_is_bounded(self):
        # 資源待ちは生成予算に数えないが無制限にしない（§29）。
        self.assertEqual(resource_wait_limit(120), 120.0)
        self.assertEqual(resource_wait_limit(300), 300.0)
        self.assertEqual(resource_wait_limit(30), 120.0)

    def test_compact_counts_summary_and_omission_separately(self):
        # 単一取得分の切り詰めは要約置換ではなく本文省略と数える。
        big = '--- studio/a.py (1-400行) ---\n' + 'x = 1\n' * 4000
        sections, summarized, omitted = compact_fetched_sections(
            [big], base_tokens=3000, ceiling_tokens=16384)
        self.assertEqual(summarized, 0)
        self.assertEqual(omitted, 1)
        self.assertEqual(len(sections), 1)
        # 複数取得分では古い分が要約へ置換される。
        old = ('--- studio/a.py (1-100行) ---\ndef alpha():\n'
               + '    pass\n' * 2000)
        new = '--- studio/b.py (1-100行) ---\n' + 'y = 2\n' * 2000
        sections, summarized, omitted = compact_fetched_sections(
            [old, new], base_tokens=3000, ceiling_tokens=16384)
        self.assertGreaterEqual(summarized + omitted, 1)
        self.assertTrue(any('要約（原文ではない）' in s or 'studio/b.py' in s
                            for s in sections))

    def test_reserve_review_needs_measured_records(self):
        # 実測記録が判定基準未満では予約を変えない（§29）。
        rec = {'input_breakdown': {'full_prompt_tokens': 3500},
               'context_summarization': {'summarized': 1, 'omitted': 0}}
        out = summarize_input_breakdowns([rec] * 3)
        self.assertEqual(out['decision'], 'insufficient_records')
        self.assertEqual(out['records'], 3)
        out = summarize_input_breakdowns([rec] * 10)
        self.assertEqual(out['decision'], 'reviewable')
        self.assertEqual(out['summarized_rate'], 1.0)
        self.assertEqual(out['fetch_reserve_tokens'], 2500)

    def test_unknown_budget_is_explicit_error(self):
        with self.assertRaises(ValueError):
            resolve_budget('huge')
        with self.assertRaises(ValueError):
            resolve_budget(budget_seconds=601)


class ManifestTest(unittest.TestCase):
    def test_files_supplied_with_truncation_explicit(self):
        # 予算は推定トークン。ASCII 100字は約38トークンなので、
        # 予算50では1件目が全供給され2件目が切り捨てになる。
        data = {'a.py': 'x' * 100, 'b.py': 'y' * 100}
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': data[p], 'total_lines': 1,
                                           'start': start, 'end': 1},
            ['a.py', 'b.py', 'missing.py'], 50)
        self.assertIn('x' * 100, section)
        self.assertFalse(manifest[0]['truncated'])
        self.assertTrue(manifest[1]['truncated'])
        self.assertLess(manifest[1]['chars_supplied'], 100)
        self.assertIn('how_to_get', manifest[1])
        self.assertFalse(manifest[2]['supplied'])
        self.assertTrue(all('sha256' in m for m in manifest[:2]))

    def test_truncated_file_carries_outline_with_line_numbers(self):
        # 大きなファイルの切り捨てでは、対象定義の行番号が索引で分かり
        # 追加取得の範囲を特定できること（先頭だけでは対象が落ちる）。
        lines = ['def head():', '    pass'] + ['# filler'] * 300 \
            + ['def target_function(arg):', '    return arg']
        text = '\n'.join(lines)
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': text,
                                           'total_lines': len(lines),
                                           'start': start,
                                           'end': len(lines)},
            ['big.py'], 300)
        self.assertTrue(manifest[0]['truncated'])
        self.assertIn('303: def target_function(arg):', section)
        self.assertIn('追加取得要求で範囲を指定', section)

    def test_continuation_slice_advances_past_supplied(self):
        supplied = [{'path': 'a.py', 'range': [1, 100]},
                    {'path': 'a.py', 'range': [101, 150]},
                    {'path': 'b.py', 'range': [1, 400]}]
        # 同じ範囲の再要求は未供給の続きへ変換される。
        self.assertEqual(
            continuation_slice('a.py', 1, 400, supplied), (151, 400, True))
        self.assertEqual(
            continuation_slice('a.py', 200, 300, supplied), (200, 300, False))
        self.assertIsNone(continuation_slice('a.py', 1, 150, supplied))
        self.assertEqual(
            continuation_slice('c.py', 1, 10, supplied), (1, 10, False))

    def test_truncated_manifest_has_next_start(self):
        lines = ['line %d' % i for i in range(1, 301)]
        text = '\n'.join(lines) + '\n'
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': text,
                                           'total_lines': len(lines),
                                           'start': start,
                                           'end': len(lines)},
            ['big.py'], 300)
        entry = manifest[0]
        self.assertTrue(entry['truncated'])
        self.assertEqual(entry['next_start'],
                         entry['supplied_range'][1] + 1)
        self.assertIn('続きは%s行から' % entry['next_start'],
                      coverage_table(manifest))

    def test_range_supply_is_partial_with_outside_ranges(self):
        # 範囲指定供給は切り捨てではないが範囲外未供給として明示され、
        # 範囲外の不存在を断定させない申告対象になること。
        lines = ['line %d' % i for i in range(1, 101)]
        text = '\n'.join(lines[0:40]) + '\n'
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': text,
                                           'total_lines': 100,
                                           'start': start, 'end': 40},
            ['a.py:1-40'], 100000)
        entry = manifest[0]
        self.assertFalse(entry['truncated'])
        self.assertTrue(entry['partial_range'])
        self.assertEqual(entry['outside_ranges'], [[41, 100]])
        table = coverage_table(manifest)
        self.assertTrue(entry['scope_specified'])
        self.assertIn('範囲指定供給（監督指定・範囲内のみ、範囲外未供給）', table)
        self.assertIn('範囲外 41-100行', table)
        missing, unconf = validate_coverage(
            'updateは存在しません', 'prose', ['a.py'],
            incomplete_paths={'a.py'})
        self.assertEqual(missing, ['a.py'])
        missing, unconf = validate_coverage(
            '[カバレッジ: a.py=範囲内のみ] 範囲内では未確認', 'prose',
            ['a.py'], incomplete_paths={'a.py'})
        self.assertEqual(missing, [])
        self.assertEqual(unconf, [])

    def test_file_spec_range_parsing(self):
        self.assertEqual(parse_file_spec('a/b.py'), ('a/b.py', 1, None))
        self.assertEqual(parse_file_spec('a/b.py:10-40'), ('a/b.py', 10, 40))
        self.assertEqual(parse_file_spec('a/b.py:10-'), ('a/b.py', 10, None))
        with self.assertRaises(ValueError):
            parse_file_spec('a/b.py:40-10')


class CorrectionTest(unittest.TestCase):
    def test_json_and_evidence_validation(self):
        self.assertIsNone(validate_answer('{"a":1}', 'json', set()))
        self.assertIsNotNone(validate_answer('not json', 'json', set()))
        self.assertIsNone(validate_answer('散文 [根拠: a.py]', 'prose', {'a.py'}))
        problem = validate_answer('散文 [根拠: z.py]', 'prose', {'a.py'})
        self.assertIn('z.py', problem[0])
        # 訂正指示には引用可能パスを明示し、モデルが推測で直さないようにする。
        self.assertIn('a.py', problem[1])
        self.assertIsNone(validate_answer('散文 [根拠: CLAUDE.md]', 'prose',
                                          {'CLAUDE.md'}))
        self.assertEqual(evidence_refs('[根拠: a.py] と [根拠: b.py]'),
                         ['a.py', 'b.py'])
        # 行範囲付き根拠参照はパス部分で照合され、未知参照にならない。
        self.assertIsNone(validate_answer(
            '本文 [根拠: a.py (128-136)]', 'prose', {'a.py'}))
        # 表記揺れ（§27）: 空白・コロン・全角・括弧・L・#・装飾を吸収し、
        # 形式の揺れだけで訂正予算を使わない。未知パスは差し戻しのまま。
        for ref in ('a.py 128-136', 'a.py:128-136', 'a.py：128',
                    'a.py (128-136行)', 'a.py L128-L136', 'a.py#128',
                    '`a.py`', './a.py'):
            self.assertIsNone(
                validate_answer(f'本文 [根拠: {ref}]', 'prose', {'a.py'}),
                ref)
        self.assertIsNone(validate_answer(
            '本文 [根拠：a.py 128-136]', 'prose', {'a.py'}))
        self.assertEqual(
            normalize_evidence_ref('studio / a.py 1-9', {'studio/a.py'}),
            'studio/a.py')
        self.assertIsNone(validate_answer(
            '本文 [根拠: a.py (41-105行) および追加取得結果]',
            'prose', {'a.py'}))
        self.assertIsNotNone(validate_answer(
            '本文 [根拠: z.py 1-9]', 'prose', {'a.py'}))

    def test_evidence_line_range_checked_against_supplied_union(self):
        # 根拠引用の行範囲照合（§47）: 供給・追加取得・索引・指示書の
        # 和集合内だけ可。範囲外・部分重なりは供給範囲明示で訂正対象。
        ranges = evidence_ranges(
            [{'path': 'a.py', 'supplied_range': [446, 485]},
             {'path': 'a.py', 'supplied_range': [500, 520],
              'via': 'fetch_request'},
             {'path': 'b.py', 'supplied_range': [1, 40],
              'outline_lines': [303]}],
            [{'path': 'CLAUDE.md', 'supplied_range': [1, 80]}])
        paths = {'a.py', 'b.py', 'CLAUDE.md'}
        for ref in ('a.py:446-485', 'a.py (500-520行)', 'a.py',
                    'b.py:303', 'CLAUDE.md:10-20', 'a.py:480-485'):
            self.assertIsNone(validate_answer(
                f'本文 [根拠: {ref}]', 'prose', paths,
                supplied_ranges=ranges), ref)
        for ref in ('a.py:1-9', 'a.py:480-490', 'b.py:300-310',
                    'CLAUDE.md:81', 'a.py:486-499'):
            problem = validate_answer(
                f'本文 [根拠: {ref}]', 'prose', paths,
                supplied_ranges=ranges)
            self.assertIsNotNone(problem, ref)
            self.assertIn('供給範囲', problem[1])
        self.assertIn('446-485行', validate_answer(
            '本文 [根拠: a.py:1-9]', 'prose', paths,
            supplied_ranges=ranges)[1])
        # 索引だけ供給されたファイルも索引行の引用対象になる。
        index_only = evidence_ranges(
            [{'path': 'c.py', 'supplied_range': None,
              'outline_lines': [12]}])
        self.assertIsNone(validate_answer(
            '本文 [根拠: c.py:12]', 'prose', set(),
            supplied_ranges=index_only))
        self.assertEqual(parse_evidence_ref('a.py L446-L485', paths),
                         ('a.py', (446, 485)))
        self.assertEqual(parse_evidence_ref('a.py', paths),
                         ('a.py', None))

    def test_multi_range_evidence_and_ref_checks(self):
        # 複数範囲引用の全照合と根拠種別の提示（§48）。
        from studio.delegation_session import (
            evidence_ref_checks, manifest_summary,
            parse_evidence_ref_ranges)
        manifest_files = [
            {'path': 'a.py', 'supplied': True,
             'supplied_range': [446, 485]},
            {'path': 'b.py', 'supplied': True,
             'supplied_range': [1, 40], 'outline_lines': [303, 410]},
            {'path': 'docs/INVENTORY_20261218.md', 'supplied': True,
             'supplied_range': [1, 10]}]
        instruction_files = [{'path': 'CLAUDE.md',
                              'supplied_range': [1, 80]}]
        ranges = evidence_ranges(manifest_files, instruction_files)
        paths = {'a.py', 'b.py', 'CLAUDE.md',
                 'docs/INVENTORY_20261218.md'}
        self.assertEqual(
            parse_evidence_ref_ranges('a.py (446-460行, 470-485行)',
                                      paths),
            ('a.py', [(446, 460), (470, 485)]))
        # ファイル名中の数字を範囲と誤認しない。
        self.assertEqual(
            parse_evidence_ref_ranges(
                'docs/INVENTORY_20261218.md:5-9', paths),
            ('docs/INVENTORY_20261218.md', [(5, 9)]))
        # 全範囲が和集合内なら通り、後続範囲が範囲外なら訂正対象。
        self.assertIsNone(validate_answer(
            '本文 [根拠: a.py (446-460行, 470-485行)]', 'prose', paths,
            supplied_ranges=ranges))
        self.assertIsNotNone(validate_answer(
            '本文 [根拠: a.py (446-460行, 900-910行)]', 'prose', paths,
            supplied_ranges=ranges))
        checks = evidence_ref_checks(
            '本文 [根拠: a.py:446-460] [根拠: b.py:303] '
            '[根拠: CLAUDE.md:10-20] [根拠: a.py] '
            '[根拠: b.py (35-40行, 303行)]',
            manifest_files, instruction_files)
        self.assertEqual([c['basis'] for c in checks],
                         ['supplied', 'outline', 'instruction',
                          'path_only', 'multiple'])
        self.assertEqual(checks[4]['ranges'][1]['basis'], 'outline')
        # manifest要点に索引行の件数・スパンと指示書注入範囲が出る。
        summary = manifest_summary({
            'files': manifest_files,
            'instruction_files': instruction_files})
        self.assertEqual(summary['files'][1]['outline_lines_count'], 2)
        self.assertEqual(summary['files'][1]['outline_lines_span'],
                         [303, 410])
        self.assertEqual(summary['files'][0]['outline_lines_count'], 0)
        self.assertIsNone(summary['files'][0]['outline_lines_span'])
        self.assertEqual(summary['instruction_files_count'], 1)
        self.assertEqual(
            summary['instruction_files'][0]['supplied_range'], [1, 80])
        self.assertIn('存在確認のみ', summary['outline_note'])

    def test_informal_citation_unchecked_and_receipt_material(self):
        # 形式外引用の未照合提示と投入時判断材料（§49）。
        from studio.delegation_session import (
            evidence_ref_checks, manifest_summary)
        manifest_files = [
            {'path': 'a.py', 'supplied': True,
             'supplied_range': [446, 485], 'truncated': True,
             'next_start': 486},
            {'path': 'docs/設計/確定設計/全体共通.md', 'supplied': True,
             'supplied_range': [1, 68], 'truncated': True,
             'outline_lines': [631, 640]}]
        answer = ('結論 [根拠: a.py:446-460]。補足として a.py:446-460 と '
                  'docs/設計/確定設計/全体共通.md 631-647行 と a.py (470-485行) '
                  'と docs/委任と調査の設計.md §48 を参照。a.py の説明。')
        checks = evidence_ref_checks(answer, manifest_files, [])
        formal = [c for c in checks if c['format'] == 'formal']
        informal = [c for c in checks if c['format'] == 'informal']
        self.assertEqual([c['basis'] for c in formal], ['supplied'])
        # 正式引用と同一パス・同一範囲は重複提示せず、行範囲なし
        # 言及（§48・パス単独）は対象にしない。
        self.assertEqual(
            [(c['path'], [r['range'] for r in c['ranges']])
             for c in informal],
            [('docs/設計/確定設計/全体共通.md', [[631, 647]]),
             ('a.py', [[470, 485]])])
        self.assertTrue(all(c['basis'] == 'unchecked'
                            and all(r['basis'] == 'unchecked'
                                    for r in c['ranges'])
                            for c in informal))
        # 形式外表記は訂正対象にならない（到達状態を変えない）。
        self.assertIsNone(validate_answer(
            answer, 'prose', {'a.py', 'docs/設計/確定設計/全体共通.md'},
            supplied_ranges=evidence_ranges(manifest_files, [])))
        # manifest要点に依頼量・予算クラスが出て、欠測はnull。
        summary = manifest_summary({
            'files': manifest_files, 'instruction_files': [],
            'budget_class': 'quick', 'budget_seconds': 120,
            'input_breakdown': {'full_prompt_tokens': 7942}})
        self.assertEqual(summary['full_prompt_tokens'], 7942)
        self.assertEqual(summary['budget_class'], 'quick')
        self.assertEqual(summary['budget_seconds'], 120)
        self.assertEqual(summary['truncated_count'], 2)
        missing = manifest_summary({'files': [], 'instruction_files': []})
        self.assertIsNone(missing['full_prompt_tokens'])
        self.assertIsNone(missing['budget_class'])

    def test_outline_lines_recorded_in_manifest(self):
        # 切り捨て時の索引行がmanifestへ記録され照合対象になる（§47）。
        lines = ['def head():', '    pass'] + ['# filler'] * 300 \
            + ['def target_function(arg):', '    return arg']
        text = '\n'.join(lines)
        manifest, _section = build_file_context(
            lambda p, start=1, end=None: {'text': text,
                                           'total_lines': len(lines),
                                           'start': start,
                                           'end': len(lines)},
            ['big.py'], 300)
        self.assertIn(303, manifest[0]['outline_lines'])

    def test_instruction_injected_range_recorded(self):
        # 指示書の注入行範囲が記録され引用照合に入る（§47）。
        from studio.project_instructions import collect_instructions
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'CLAUDE.md').write_text(
                'one\ntwo\nthree\n', encoding='utf-8')
            result = collect_instructions(tmp, [])
        entry = result['files'][0]
        self.assertEqual(entry['lines_injected'], 3)
        self.assertEqual(entry['supplied_range'], [1, 3])

    def test_fetched_section_summary_is_extractive(self):
        # 要約は原文と偽らず、対象・範囲・索引・再取得方法を残す（§27）。
        section = ('--- studio/a.py (10-40行) ---\n'
                   'def alpha():\n    return 1\n' + 'x = 1\n' * 200)
        summary = summarize_fetched_section(section, token_budget=200)
        self.assertIn('要約（原文ではない）', summary)
        self.assertIn('studio/a.py (10-40行)', summary)
        self.assertIn('alpha', summary)
        self.assertIn('再取得', summary)
        self.assertLess(len(summary), len(section))

    def test_fetch_requests_parsed(self):
        reqs = parse_fetch_requests(
            '{"fetch_requests":[{"path":"a.py","start":1,"end":10,'
            '"reason":"必要"}]}')
        self.assertEqual(reqs[0]['path'], 'a.py')
        self.assertEqual(parse_fetch_requests('通常の回答'), [])
        # 理由文に括弧が混ざってもJSONとして拾えること。
        reqs = parse_fetch_requests(
            '不足です {"fetch_requests":[{"path":"b.py","start":5,'
            '"end":9,"reason":"対象[関数]が未供給"}]}')
        self.assertEqual(reqs[0]['path'], 'b.py')


class CoverageTest(unittest.TestCase):
    def test_coverage_declaration_required_for_truncated(self):
        # 切り捨てファイルへの申告が無ければ未申告として差し戻し対象。
        missing, unconf = validate_coverage(
            '部分棚卸しです', 'prose', ['b.py', 'c.py'])
        self.assertEqual(missing, ['b.py', 'c.py'])
        self.assertEqual(unconf, [])
        missing, unconf = validate_coverage(
            '[カバレッジ: b.py=未確認] [カバレッジ: c.py=追加取得済] 本文',
            'prose', ['b.py', 'c.py'])
        self.assertEqual(missing, [])
        self.assertEqual(unconf, ['b.py'])
        self.assertEqual(
            coverage_declarations('{"coverage":{"b.py":"未確認"}}', 'json'),
            {'b.py': '未確認'})

    def test_coverage_table_shows_state(self):
        table = coverage_table([
            {'path': 'a.py', 'supplied': True, 'truncated': False,
             'range': [1, 10], 'total_lines': 10},
            {'path': 'b.py', 'supplied': False, 'truncated': True,
             'range': [1, 99], 'total_lines': 99}])
        self.assertIn('a.py: 供給済', table)
        self.assertIn('b.py: 未供給', table)

    def test_placeholder_declaration_normalized_for_single_path(self):
        # 例示プレースホルダ写しは対象1件のときだけ実パスへ正規化する。
        missing, unconf = validate_coverage(
            '[カバレッジ: 実パス=範囲内のみ] 本文', 'prose', ['a.py'],
            incomplete_paths={'a.py'})
        self.assertEqual(missing, [])
        missing, unconf = validate_coverage(
            '[カバレッジ: 実パス=範囲内のみ] 本文', 'prose',
            ['a.py', 'b.py'], incomplete_paths={'a.py', 'b.py'})
        self.assertEqual(missing, ['a.py', 'b.py'])

    def test_incomplete_fetch_cannot_declare_complete(self):
        missing, unconf = validate_coverage(
            '[カバレッジ: b.py=追加取得済] 本文', 'prose', ['b.py'],
            incomplete_paths={'b.py'})
        self.assertEqual(missing, ['b.py'])
        missing, unconf = validate_coverage(
            '[カバレッジ: b.py=未確認] 本文', 'prose', ['b.py'],
            incomplete_paths={'b.py'})
        self.assertEqual(missing, [])
        self.assertEqual(unconf, ['b.py'])

    def test_derive_coverage_mechanical(self):
        # 申告漏れ・誤申告は訂正対象にせず未確認として残す（§28）。
        cov, unconf = derive_coverage('本文', 'prose', ['b.py'],
                                      supplied_paths=['a.py'])
        self.assertEqual(cov, {'a.py': '供給済', 'b.py': '未確認'})
        self.assertEqual(unconf, ['b.py'])
        cov, unconf = derive_coverage(
            '[カバレッジ: b.py=追加取得済] 本文', 'prose', ['b.py'])
        self.assertEqual(cov['b.py'], '未確認')
        cov, unconf = derive_coverage(
            '[カバレッジ: b.py=範囲内のみ] 本文', 'prose', ['b.py'],
            fetched_paths=['c.py'])
        self.assertEqual(cov['b.py'], '範囲内のみ')
        self.assertEqual(cov['c.py'], '追加取得済')
        self.assertEqual(unconf, [])

    def test_derive_coverage_supervisor_scope(self):
        # §46: 監督指定の範囲限定は申告なしでも範囲内のみ。
        # 未確認申告は指定より優先し、指定なしは従来どおり未確認。
        cov, unconf = derive_coverage(
            '本文', 'prose', ['b.py'], scoped_paths=['b.py'])
        self.assertEqual(cov['b.py'], '範囲内のみ')
        self.assertEqual(unconf, [])
        cov, unconf = derive_coverage(
            '[カバレッジ: b.py=未確認] 本文', 'prose', ['b.py'],
            scoped_paths=['b.py'])
        self.assertEqual(cov['b.py'], '未確認')
        self.assertEqual(unconf, ['b.py'])
        cov, unconf = derive_coverage('本文', 'prose', ['b.py'])
        self.assertEqual(cov['b.py'], '未確認')
        self.assertEqual(unconf, ['b.py'])

    def test_build_file_context_records_scope_specified(self):
        # §46: 明示範囲指定と全体指定をmanifestで区別する。
        text = '\n'.join('line%d' % i for i in range(1, 21)) + '\n'
        def reader(path, start=1, end=None):
            lines = text.splitlines(True)
            end = end or len(lines)
            return {'text': ''.join(lines[start - 1:end]),
                    'total_lines': len(lines), 'start': start, 'end': end}
        manifest, _section = build_file_context(
            reader, ['a.py:5-10', 'a.py'], 100000)
        self.assertTrue(manifest[0]['scope_specified'])
        self.assertEqual(manifest[0]['requested_range'], [5, 10])
        self.assertTrue(manifest[0]['partial_range'])
        self.assertFalse(manifest[1]['scope_specified'])
        self.assertFalse(manifest[1]['partial_range'])

    def test_fair_allocation_keeps_later_files(self):
        # 先頭の大きなファイルが予算を使い切らず、後方にも本文が残る。
        data = {'big.py': 'x' * 4000, 'later.py': 'y' * 400}
        manifest, section = build_file_context(
            lambda p, start=1, end=None: {'text': data[p], 'total_lines': 1,
                                           'start': start, 'end': 1},
            ['big.py', 'later.py'], 600)
        self.assertTrue(manifest[0]['truncated'])
        self.assertGreater(manifest[1]['chars_supplied'], 0)


if __name__ == '__main__':
    unittest.main()
