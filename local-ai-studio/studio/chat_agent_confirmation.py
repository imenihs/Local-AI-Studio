# -*- coding: utf-8 -*-
"""チャットエージェントの実行前確認（confirmation_required）判定。

確認提示の保留記録、同一ターン内の自己確認拒否、ユーザー発言からの
明示同意確認を担う mixin。状態（_pending 等）は ChatAgentTools 本体が
保持し、ここは判定手順だけを持つ。
§69（D-02）で単発承認の既存等価部分として、保留へ300秒期限と
引数全体digestへの束縛を足す。許可済み操作へ新しい確認は増やさず、
確認が既に要る入口の提示と実行の一致だけを強める。
§70（D-02）で主体×操作の確認付き許可（confirm）を同じ保留記録で
満たす。同意は次ターンのユーザー発言だけが根拠であり、モデルの
confirm=true自己申告では成立しない。
"""
import hashlib
import json
import time


class ConfirmationMixin:
    """実行前確認の保留・検証手順。単体では使わず本体へ合成する。"""

    # 単発承認の有効期限（CAPABILITY_AUTH_DESIGN §5の既定300秒）。
    # 承認待ち時間は作業予算と独立であり、期限切れは再提示を要求する。
    CONFIRMATION_TTL_SECONDS = 300

    @staticmethod
    def _confirmation_key(tool, args):
        # 確認提示とconfirm実行で引数が1つでも違えば別物として扱う
        # （§69）。confirm自体は除く。本文はハッシュにだけ入り、
        # 保留記録・監査・要約へ本文は残らない。
        payload = {k: v for k, v in (args or {}).items()
                   if k != 'confirm'}
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, ensure_ascii=False,
            default=str).encode('utf-8')).hexdigest()
        return (tool, digest)

    def _prune_expired_pending(self, now):
        # 期限切れ保留を掃除する。呼び出し側で _pending_lock を持つ。
        expired = [key for key, record in self._pending.items()
                   if now - record.get('created', 0)
                   > self.CONFIRMATION_TTL_SECONDS]
        for key in expired:
            self._pending.pop(key, None)

    # --- 実行前確認（confirmation_required → 次ターン confirm） ---
    @staticmethod
    def _turn_key(scope, turn):
        # 保留記録の所有者キー。チャット単位を基本にし、チャット不明
        # なら主体単位へ倒す（他人の保留を確認に使わせない）。
        if isinstance(turn, dict) and turn.get('chat_id'):
            connection = turn.get('development_connection')
            if connection is not None:
                return ('chat', str(turn['chat_id']), getattr(scope, 'owner_id', None),
                        connection.get('method'), connection.get('target'))
            return ('chat', str(turn['chat_id']))
        owner = getattr(scope, 'owner_id', None)
        return ('owner', owner or getattr(scope, 'kind', 'unknown'))

    def _confirmation_required(self, scope, turn, key, summary, instruction):
        now = time.time()
        with self._pending_lock:
            self._prune_expired_pending(now)
            # 古い保留で無制限に溜めない（直近50件だけ保持）。
            while len(self._pending) >= 50:
                self._pending.pop(next(iter(self._pending)), None)
            # 同一内容の再提示は最新提示を正とし、期限もここから数える。
            # 内容digestが違う並行提示は別保留として共存する（§69）。
            self._pending[(self._turn_key(scope, turn), key)] = {
                'turn_id': turn.get('turn_id') if isinstance(turn, dict)
                else None,
                'created': now, 'summary': summary}
        return {'status': 'confirmation_required', 'summary': summary,
                'instruction': instruction,
                'expires_in_seconds': self.CONFIRMATION_TTL_SECONDS}

    def _require_confirmation(self, scope, turn, key, keywords=()):
        """confirm=true の妥当性を保留記録とユーザー発言で検証する。

        turn 文脈が無い直接呼び出し（単体テスト等）は従来どおり通すが、
        承認・却下だけは turn 必須（呼び出し側で別途判定する）。
        engine 経由では、確認提示と同じターンでの confirm（モデル
        自己確認）と、同意の言葉が無いユーザー発言での confirm を拒否する。
        """
        if not isinstance(turn, dict) or not turn.get('turn_id'):
            return
        # §70: confirm付与の同意を引き継いだ場合は、既存確認の
        # 同意語判定だけを行い保留を二重消費しない。引き継ぎ印は
        # 同じturn辞書内だけにあり、同意語が合わなければ消費しない。
        marker = turn.get('_capability_confirmed')
        if isinstance(marker, set) and key[0] in marker:
            text = str(turn.get('user_text') or '')
            negations = ('やめて', 'しないで', 'するな', 'だめ', 'ダメ',
                         '却下', '差し戻し')
            if any(word in text and word not in keywords
                   for word in negations):
                raise ValueError('ユーザーの同意が確認できません')
            if keywords and not any(word in text for word in keywords):
                raise ValueError(
                    'ユーザーの明示的な同意が発言から確認できません。'
                    '同意を得てから confirm=true で再実行してください')
            marker.discard(key[0])
            return
        with self._pending_lock:
            pending = self._pending.get((self._turn_key(scope, turn), key))
        if pending is None:
            raise ValueError(
                '実行前確認の提示記録がありません。まず confirm なしで'
                '呼び、内容要約をユーザーへ提示して同意を得てください'
                '（提示後に引数・候補差分が変わった場合も再提示が'
                '必要です）')
        if time.time() - pending.get('created', 0) \
                > self.CONFIRMATION_TTL_SECONDS:
            # 同意の鮮度が無い古い提示では実行しない（§69）。保留を
            # 消し、confirmなしの再提示からやり直させる。
            with self._pending_lock:
                self._pending.pop((self._turn_key(scope, turn), key),
                                  None)
            raise ValueError(
                '実行前確認の提示から有効期限（%d秒）が過ぎています。'
                'まず confirm なしで呼び、内容要約をユーザーへ再提示して'
                '同意を得てください' % self.CONFIRMATION_TTL_SECONDS)
        if pending.get('turn_id') == turn.get('turn_id'):
            raise ValueError(
                '同一応答内での確認と実行はできません。内容要約を'
                'ユーザーへ提示し、次の発言で同意を得てから実行してください')
        text = str(turn.get('user_text') or '')
        # 「承認しないで」のように同意語＋否定は同意ではない。
        # 却下・差し戻し自体が同意語の操作（reject）では否定扱いしない。
        negations = ('やめて', 'しないで', 'するな', 'だめ', 'ダメ',
                     '却下', '差し戻し')
        if any(word in text and word not in keywords for word in negations):
            raise ValueError('ユーザーの同意が確認できません')
        if keywords and not any(word in text for word in keywords):
            raise ValueError(
                'ユーザーの明示的な同意が発言から確認できません。'
                '同意を得てから confirm=true で再実行してください')
        with self._pending_lock:
            self._pending.pop((self._turn_key(scope, turn), key), None)

    _AGREE_WORDS = ('同意', '実行', '投入', 'やって', 'お願い', '進めて',
                    'はい', 'ok', 'OK', 'いいよ', '頼む')

    def _operator_confirmation(self, scope, level, args, turn, key, summary):
        """operator の実行前確認。確認が要る場合は結果 dict、不要なら None。"""
        if level != 'operator':
            return None
        if args.get('confirm') is not True:
            return self._confirmation_required(
                scope, turn, key, summary,
                '内容要約をユーザーへ提示し、明示同意を得た後の応答で'
                'のみ confirm=true で再実行すること。')
        self._require_confirmation(scope, turn, key, self._AGREE_WORDS)
        return None

    _GRANT_AGREE_WORDS = _AGREE_WORDS + (
        '承認', '却下', '差し戻し', '反映して', '実行して', '適用して')
    _GRANT_NEGATIONS = ('承認しない', '実行しない', 'やめて',
                        'しないで', 'するな', 'だめ', 'ダメ')

    def _capability_confirmation(self, scope, turn, name, args,
                                 has_confirm_arg):
        """confirm付与（§70）の提示と同意判定。

        確認が要る場合は結果dict、同意が成立して実行してよい場合は
        Noneを返す。提示は§69と同じ保留ストア・サーバ時刻・300秒
        期限・引数全体digest束縛を使う。同意は次ターンのユーザー
        発言だけが根拠で、同一ターン・同意語なし・否定・期限切れ・
        引数変更では実行しない。同意成立時は保留消費と既存確認へ
        の引き継ぎ印の設定を同じロック内で行い、二重消費しない。
        """
        key = ('capability_confirm',) + self._confirmation_key(name, args)
        summary = {'tool': name,
                   'args': {k: v for k, v in (args or {}).items()
                            if k != 'confirm' and isinstance(
                                v, (str, int, float, bool))},
                   'arg_keys': sorted(
                       k for k in (args or {}) if k != 'confirm')}
        instruction = (
            'この操作は確認付き許可です。要約をユーザーへ提示し、'
            '明示同意を得た後の応答でのみ、同じ引数で再実行する'
            'こと。引数を変えた場合は確認からやり直すこと。')
        if not isinstance(turn, dict) or not turn.get('turn_id'):
            # turn文脈が無い直接呼び出しでは同意の根拠が無い。
            return {'status': 'confirmation_required',
                    'summary': summary, 'instruction': instruction,
                    'expires_in_seconds': self.CONFIRMATION_TTL_SECONDS}
        now = time.time()
        with self._pending_lock:
            self._prune_expired_pending(now)
            pending = self._pending.get(
                (self._turn_key(scope, turn), key))
            if pending is not None and \
                    pending.get('turn_id') != turn.get('turn_id'):
                text = str(turn.get('user_text') or '')
                agreed = any(word in text
                             for word in self._GRANT_AGREE_WORDS) \
                    and not any(word in text
                                for word in self._GRANT_NEGATIONS)
                if agreed:
                    # 保留消費と引き継ぎ印を原子的に行う（§70）。
                    self._pending.pop(
                        (self._turn_key(scope, turn), key), None)
                    if has_confirm_arg:
                        args['confirm'] = True
                        marker = turn.setdefault(
                            '_capability_confirmed', set())
                        marker.add(name)
                    return None
                # 同意が無い再呼出しでは提示を更新せず、残り時間で
                # 再提示する（同意の鮮度を延ばさない）。
                remaining = int(self.CONFIRMATION_TTL_SECONDS
                                - (now - pending.get('created', now)))
                return {'status': 'confirmation_required',
                        'summary': summary, 'instruction': instruction,
                        'expires_in_seconds': max(0, remaining)}
            if pending is not None:
                remaining = int(self.CONFIRMATION_TTL_SECONDS
                                - (now - pending.get('created', now)))
                return {'status': 'confirmation_required',
                        'summary': summary, 'instruction': instruction,
                        'expires_in_seconds': max(0, remaining)}
        return self._confirmation_required(
            scope, turn, key, summary, instruction)
