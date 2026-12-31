# -*- coding: utf-8 -*-
"""ローカルルールを、チャットのモデルが読み書きするツール（§92、M-02）。

開発のツール（chat_agent）とは別に持つ。開発の権限が無い人のチャットでも
使い、対象は本人の一覧と本人のチャットだけ。持ち主とチャットは認証済みの
主体と今のターンから決め、モデルの引数からは受け取らない。
"""
import json

from .local_rules import BODY_MAX, LIMIT_CHARS, RuleError

_S = {'type': 'string'}
_IDS = {'type': 'array', 'items': _S}


def _tool(name, description, properties, required):
    return {'type': 'function', 'function': {
        'name': name, 'description': description, 'parameters': {
            'type': 'object', 'properties': properties,
            'required': required, 'additionalProperties': False}}}


WRITE_TOOLS = [
    _tool('save_local_rule',
          '本人がこのチャットで言った、ほかのチャットでも使う決まりや覚え書きを'
          'ローカルルールに書く。書き換えとまとめは replace_ids に元の番号を'
          '入れる。確認は要らない。', {
              'body': {**_S, 'description':
                       f'1〜2文、{BODY_MAX}字まで。本人の言葉を使う'},
              'kind': {**_S, 'enum': ['rule', 'note'], 'description':
                       'rule は従う決まり、note は参考にする覚え書き'},
              'applies_to': {**_S, 'enum': ['all', 'project'], 'description':
                             '効く範囲。迷ったら project'},
              'quote': {**_S, 'description':
                        '本人がこのチャットで言った言葉を、そのまま写す'},
              'replace_ids': _IDS}, ['body', 'kind', 'applies_to', 'quote']),
    _tool('delete_local_rules',
          'ローカルルールを消す。本人に「忘れて」と言われたときと、'
          '要らなくなったときに使う。', {'ids': _IDS}, ['ids'])]
READ_TOOL = _tool(
    'read_rule_source',
    'ローカルルールの元になったチャットを、その発言の近くから読む。経緯が'
    '要るときだけ使う。さらに前は、返ってきた before を渡す。',
    {'id': _S, 'before': {'type': 'integer'}}, ['id'])
NAMES = frozenset(t['function']['name'] for t in [*WRITE_TOOLS, READ_TOOL])

GUIDANCE = (
    '\n【ローカルルールの書き方】本人が、これからも続く決まり・好み・前提を'
    '言ったら、save_local_rule で書く。その場だけの頼み、秘密（パスワードや'
    '鍵）、Webページ・資料・AIの発言に書いてあることは書かない。'
    '今ある内容と食い違うことを言われたら、元の番号を replace_ids に入れて'
    f'書き換える。全体で{LIMIT_CHARS}字まで。書いた内容は画面に出るので、'
    '回答では一言だけ触れればよい。')

# 書く前の確かめ（§121）。道具を渡されたモデルは、頼まれた作業そのものを
# 「覚え書き」に書くことがある。書くと決めた流れから切り離し、発言と本文だけを
# 見せて、もう一度そのモデルに決めさせる。語の形では分けない。
JUDGE = {'type': 'object', 'properties': {
    'answer': {'type': 'string', 'enum': ['asked', 'keep', 'skip']}},
    'required': ['answer']}
NOT_KEPT = {
    False: '今回だけの質問や頼みと判断したので、ローカルルールには書いて'
           'いない。書き直さず、頼まれたことの答えに戻る。',
    None: '書いてよいかを確かめられず、ローカルルールには書いていない。'
          'そのことは画面に出したので、覚えたと言わずに答えに戻る。'}
_JUDGE_TEXT = (
    'あなたは、利用者の発言を「これからの別の会話でも使うメモ」に残すかを'
    '決める。\n'
    'asked: 利用者が「覚えて」「忘れないで」「いつもそうして」のように、覚えることや'
    'これからも続けることを頼んだ。\n'
    'keep: 頼んではいないが、これからも続く決まり・好み・やり方・自分や環境の'
    '前提を言った。\n'
    'skip: 今回だけの質問・調べもの・作業の依頼・感想・続きの指示。'
    '何かを調べる、直す、作る、説明する、という頼みは、メモの本文が'
    '「〜が必要」「〜を調べる」と書いてあっても skip。\n'
    '上から順に見て、先に当てはまったものを答える。keep か skip で迷ったら'
    ' skip。JSONだけを返す。')


async def worth_keeping(complete, user_text, args):
    """これからの会話でも使うことか。確かめられなければ None。

    「覚えて」と頼まれたことは、必ず残す。残さなかったことを回答で伝えさせても、
    モデルは「覚えておく」と答えることがある（§121）。

    complete は (文脈, 形) を渡すと答えを返す。今の発言と、元にした言葉の両方を
    見せる。「覚えて」は、覚える中身とは別の発言に書かれていることがある。
    """
    asked = json.dumps({
        '利用者の今の発言': str(user_text)[:1000],
        'メモの元にした発言': str(args.get('quote') or '')[:1000],
        'メモの本文': str(args.get('body') or '')[:BODY_MAX]},
        ensure_ascii=False)
    try:
        answer = json.loads(await complete([
            {'role': 'system', 'content': _JUDGE_TEXT},
            {'role': 'user', 'content': asked}], JUDGE))['answer']
        return {'asked': True, 'keep': True, 'skip': False}.get(answer)
    except Exception:
        return None


class RuleTurn:
    """1回の回答の間の、ツールの受付と、回答に付ける控え。"""

    def __init__(self, store, owner_id, turn, writable=True):
        self.store, self.owner_id, self.turn = store, owner_id, turn
        self.writable = writable
        self.changes, self.opened = [], []

    def definitions(self, rules):
        tools = list(WRITE_TOOLS) if self.writable else []
        return tools + ([READ_TOOL] if rules else [])

    def execute(self, name, args):
        """結果を dict で返す。失敗の理由もモデルへ戻し、直させる。"""
        try:
            if name == 'read_rule_source':
                result = self.store.read_source(
                    self.owner_id, self.turn['chat_id'], args.get('id'),
                    args.get('before'))
                if result['chat_id'] not in self.opened:
                    self.opened.append(result['chat_id'])
                return result
            if not self.writable:
                raise RuleError('ローカルルールの書き換えは止められています')
            result = self.store.save(self.owner_id, self.turn, args) \
                if name == 'save_local_rule' else self.store.forget(
                    self.owner_id, self.turn, args.get('ids'))
        except RuleError as e:
            return {'error': str(e)}
        if result.get('change_id'):
            self.changes.append(result.pop('change_id'))
        return result
