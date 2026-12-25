# -*- coding: utf-8 -*-
"""委任先のモデルが選んだ調査コマンド（実行能力設計 §3.6・§104、設計ID T-15）。

集計や突き合わせのように、読むだけでは確かめにくいことを、隔離した写しの
上で確かめられるようにする。実行そのものは isolated_exec に任せ、ここは
要求の読取り・許可の判定・結果の渡し方だけを受け持つ。

- 使えるのは、頼んだ側がこの対象で調査コマンドを使えるときだけ。委任を
  通して、頼んだ側に無い許可を得られないようにする。
- 許可は1回ごとに確かめ直す。長い委任の途中で設定が変わっても、古い判定の
  まま動かさない。
- 実行していないことは、成功と区別してモデルへ伝える。
"""
import asyncio
import hashlib
import json

from .capability_registry import authorize_alias

TOOL = 'run_isolated_command'
PHASE = 'running_command'
_EXAMPLE = json.dumps({'command_requests': [
    {'command': "grep -rn 'def main' . | head -50",
     'reason': '呼び出し元を数える'}]}, ensure_ascii=False)
GUIDANCE = (
    '\n\n【調査コマンド】\n集計・突き合わせ・実際に動かした結果のように、'
    '読むだけでは確かめにくいことは、bash のコマンドを1つ頼んで確かめられる。'
    '次の形式の JSON を返すこと: ' + _EXAMPLE
    + '\n1回に1つだけ動かすので、続けて確かめることは1つの命令にまとめる。'
      '対象の写しが /work にあり、書き込めるのは /tmp だけで、外部とは'
      '通信できない。回数は追加取得と合わせて数える。結果を根拠にするときは、'
      '[根拠: コマンドの結果1] のように、結果の番号を書く。')


def parse_command_request(answer):
    """モデルの出力から、動かしたい命令を1つ取り出す。無ければ None。

    (最初の要求, 動かさない残りの数) を返す。
    """
    if not isinstance(answer, str) or 'command_requests' not in answer:
        return None
    decoder = json.JSONDecoder()
    start = answer.find('{')
    while start >= 0:
        try:
            found, _ = decoder.raw_decode(answer[start:])
        except ValueError:
            found = None
        rows = found.get('command_requests') \
            if isinstance(found, dict) else None
        rows = [r for r in rows if isinstance(r, dict)
                and isinstance(r.get('command'), str)
                and r['command'].strip()] if isinstance(rows, list) else []
        if rows:
            return rows[0], len(rows) - 1
        start = answer.find('{', start + 1)
    return None


def result_name(number):
    """結果の呼び名。回答の根拠にも、この名前で書いてもらう。"""
    return 'コマンドの結果%d' % number


def _text(name, command, result, others):
    """モデルへ渡す文。実行の有無と終わり方を、出力より先に置く。"""
    if 'refused' in result:
        head, body = '実行していない', '理由: ' + result['refused']
    else:
        head = {'completed': '終了コード %s' % result['exit_code'],
                'time_limit': '時間の上限で止めた'}.get(
                    result['status'], '結果は分からない')
        body = '\n'.join(filter(None, (
            '注意: ' + result['note'] if result.get('note') else '',
            result['stdout'] or '（標準出力なし）',
            '標準エラー:\n' + result['stderr'] if result['stderr'] else '')))
    if others:
        body = ('1回に1つだけ動かすため、残りの%d件は動かしていない。\n'
                % others) + body
    return '--- %s（%s） ---\n$ %s\n%s' % (name, head, command, body)


class DelegateCommandsMixin:
    """委任の生成ループから、隔離した調査コマンドを使う層。"""

    # 登録済みの接続先エージェントの一覧。組み立て側が入れる。
    agent_ids = staticmethod(lambda: ((), None))

    def commands_refused(self, workspace, may_run):
        """この委任で調査コマンドを使えない理由。使えるなら None。"""
        isolated = getattr(self.jobs, 'isolated', None)
        if not may_run or isolated is None:
            return 'この委任では使えません'
        if workspace is None:
            return '対象のワークスペースが指定されていません'
        known, error = self.agent_ids()
        decision = authorize_alias(
            self.config, TOOL, ['workspace:' + workspace],
            extra_known_resources=known, known_error=error)
        if decision['confirmation_required']:
            # 承認を待つ間、生成を止めておけない。頼んだ側が自分で動かせる。
            return '実行のたびに承認が必要な設定です'
        if not decision['allowed']:
            return '; '.join(decision['reasons']) or '許可されていません'
        status = isolated.status()
        return status['reason'] if status['state'] in (
            'disabled', 'unavailable') else None

    async def _requested_command(self, answer, workspace, may_run, sid,
                                 attempts, sections):
        """頼まれた命令を1つ動かし、モデルへ渡す文を返す。無ければ None。

        動かした時間は、生成の予算に数えない（I-03 の守る判断）。長さは
        isolated_exec の上限で、回数は追加取得と共通の上限で決まる。
        """
        wanted = parse_command_request(answer)
        if wanted is None:
            return None
        request, others = wanted
        command = request['command']
        ran = [a for a in attempts if a.get('kind') == 'command']
        entry = {'kind': 'command', 'name': result_name(len(ran) + 1),
                 # 記録には先頭だけを残す。全文は照合できる値で確かめる。
                 'command': self.jobs.events_store.clean(command)[:200],
                 'sha256': hashlib.sha256(command.encode()).hexdigest(),
                 'reason': self.jobs.events_store.clean(
                     str(request.get('reason') or ''))[:200]}
        same = [a for a in ran if a['sha256'] == entry['sha256'] and any(
            s.startswith('--- %s（' % a['name']) for s in sections)]
        refused = self.commands_refused(workspace, may_run)
        if same:
            # 結果がまだ文脈にあるなら、動かし直しても増える情報は無い。
            refused = '同じ命令の結果を渡してある（%s）' % same[-1]['name']
        if refused:
            result = {'refused': refused}
        else:
            self._sessions.update_if_status(sid, 'running', phase=PHASE)
            try:
                result = await asyncio.to_thread(
                    self.jobs.isolated.run, workspace, command,
                    request.get('paths'), request.get('timeout_seconds'))
            except ValueError as error:
                result = {'refused': str(error)}
        if 'refused' in result:
            entry.update(status='not_run', detail=result['refused'][:300])
        else:
            source = result['source']
            entry.update({k: result.get(k) for k in (
                'status', 'exit_code', 'elapsed_seconds', 'stdout_lines',
                'stdout_truncated', 'cleanup')},
                source={k: source.get(k) for k in (
                    'files', 'sha256', 'complete', 'not_copied')})
        attempts.append(entry)
        return _text(entry['name'], command, result, others)
