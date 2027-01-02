# -*- coding: utf-8 -*-
"""途中で終わった回答を、会話に残す形にする（§118、AD-01）。

止めたり失敗したりした回答を捨てると、始めてしまった操作（ジョブの投入、
コミットなど）まで会話から消え、次の質問でモデルがそれを知らずに答える。
"""
from .chat_records import MARK, SEARCHED, SEEN
from .jobs.store import status_text

STOPPED = '【停止：回答は途中まで】'
FAILED = '【エラー：回答は途中まで】'
INTERRUPTED = '【中断：回答は途中まで】'


# 始めた後に、結果が失敗と分かる状態。
_FAILED = ('failed', 'refused', 'not_executed', 'timeout', 'cancelled',
           'error', 'time_limit', 'unknown', 'interrupted')


def _status(name, result):
    if not isinstance(result, dict):
        return 'ok'
    if result.get('error'):
        return 'error'
    if result.get('status') in ('confirmation_required',
                                'instructions_required'):
        return result['status']
    if (name in ('ssh_operation', 'get_execution_result')
            and result.get('status') in _FAILED):
        return 'error'
    return 'ok'


def tool_record(name, result):
    """ツールの結果から、次の質問へ引き継ぐ分（番号・状態・決定）を取り出す。"""
    record = {'name': name, 'status': _status(name, result)}
    if not isinstance(result, dict):
        return record
    if result.get('approval_request_id'):
        record['approval_request_id'] = result['approval_request_id']
        record['approved_by_range'] = bool(result.get('approved_by_range'))
    if result.get('id'):
        record['job_id'] = result['id']
        record['job_status'] = result.get('status')
    if result.get('test_run_id'):
        record['test_run_id'] = result['test_run_id']
        record['test_status'] = result.get('status')
    if result.get('execution_id'):
        record['execution_id'] = result['execution_id']
        record['execution_status'] = result.get('status')
        record['execution_label'] = result.get('label')
    # 差分・検証・決定事項は、次の質問の文脈引き継ぎの材料にする。
    nested = result.get('summary')
    summary = nested if isinstance(nested, dict) else result
    if summary.get('changed_files'):
        record['changed_files'] = summary['changed_files']
    if summary.get('diff_hash'):
        record['diff_hash'] = summary['diff_hash']
    verification = summary.get('verification')
    if isinstance(verification, dict) and verification:
        regressions = verification.get('regressions') or {}
        record['verification'] = (f"{verification.get('status')}/回帰:"
                                  f"{regressions.get('status')}")
    elif summary.get('verification_status'):
        record['verification'] = (f"{summary.get('verification_status')}"
                                  f"/回帰:{summary.get('regressions_status')}")
    if result.get('status') in ('promoted', 'already_promoted', 'rejected'):
        record['decision'] = result['status']
    return record


def record_lines(records):
    """ツールの記録を、会話に残す行にする。"""
    lines = []
    for record in records:
        line = f"- {record['name']}: {record['status']}"
        details = []
        if record.get('approval_request_id'):
            details.append('承認要求ID: ' + record['approval_request_id'])
        if record.get('job_id'):
            details.append(f"ジョブID: {record['job_id']}、状態: "
                           f"{status_text(record.get('job_status'))}")
        if record.get('test_run_id'):
            details.append(f"テスト実行ID: {record['test_run_id']}、状態: "
                           f"{status_text(record.get('test_status'))}")
        if record.get('execution_id'):
            details.append(f"実行ID: {record['execution_id']}、状態: "
                           f"{record.get('execution_status')}、対象: "
                           f"{record.get('execution_label')}")
        if record.get('changed_files'):
            details.append('変更: ' + ', '.join(record['changed_files']))
        if record.get('verification'):
            details.append('検証: ' + record['verification'])
        if record.get('diff_hash'):
            details.append('diff_hash: ' + record['diff_hash'][:12])
        if record.get('decision'):
            details.append('決定: ' + record['decision'])
        if details:
            line += '（' + '、'.join(details) + '）'
        lines.append(line)
    return lines


def _web_lines(records, answer):
    """外へ送った言葉と、見たページ。

    続きの質問でAIが開けるのは、ここに残したページだけ（§133）。回答に使った
    ページが分かれば、それだけを残す。
    """
    words = dict.fromkeys(r['searched'] for r in records if r.get('searched'))
    pages = list(dict.fromkeys(u for r in records for u in r.get('pages', ())))
    used = [u for u in pages if u in answer]
    return ([SEARCHED + '、'.join(words)] if words else []) + [
        SEEN + u for u in used or pages]


def footer(records, answer=''):
    return '\n\n' + MARK + '\n' + '\n'.join(
        record_lines(records) + _web_lines(records, answer))


def unfinished(answer, records, running, mark):
    """途中の回答に付ける文。

    running は、まだ記録にしていないツールの [名前, 受け取った結果]。
    """
    if running:
        name, result = running
        records = records + [
            {'name': name, 'status': '途中で終わったため、結果は不明'}
            if result is None else tool_record(name, result)]
    # 記録を付けた後に失敗したときは、二重に付けない。
    done = '\n\n' + MARK + '\n' in answer
    return (('\n\n' if answer.strip() else '') + mark
            + (footer(records, answer) if records and not done else ''))
