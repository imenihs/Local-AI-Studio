# -*- coding: utf-8 -*-
"""許可のスイッチの名前と説明（機能別認可設計 §79）。

画面のスイッチ・効かない理由・断るときの文で、同じ名前を使う。どの文からでも、
変える場所にたどり着けるようにするため。ほかの部品を読み込まない。
"""

# (設定のキー, 置き場所, まとまり, できること, 補足)
SWITCHES = (
    ('allow_web_search', 'development.remote', 'チャット',
     'インターネットを検索して答える',
     'AIが選んだ言葉を、DuckDuckGo の検索ページへ送ります。会話の中の言葉が'
     '入ることがあります。送った言葉は、回答の最後に出ます。正式な提携では'
     'ないため、断られて使えない時間があります。'),
    ('allow_source_read', 'development', 'ソースを調べる',
     '登録したプロジェクトのソースを読む', ''),
    ('allow_isolated_exec', 'development.remote', 'ソースを調べる',
     'AIが選んだ調査コマンドを、隔離した環境で動かす',
     '渡すのはソースの写しだけです。元のファイルの変更と通信はできません。'),
    ('allow_deterministic_patch', 'development', 'ソースを変える',
     'AIが書いた変更で、候補を作る',
     '元のファイルは、反映するまで変わりません。'),
    ('allow_existing_test_edits', 'development', 'ソースを変える',
     'Studio自身の、今あるテストを書き換える候補を作る', ''),
    ('allow_auto_promote', 'development', 'ソースを変える',
     '外部のAI（MCP）の候補を、承認を待たずに反映してコミットする',
     '関係するテストに合格した変更と、文書だけの変更が対象です。'),
    ('allow_supervisor_patch', 'development', 'ソースを変える',
     '前の方式（patch）で候補を作る',
     'この方式を指定する外部のAIがいるときだけ要ります。'),
    ('allow_host_test_execution', 'development', 'このPCで動かす',
     'テストを、隔離せずにこのPCで動かす',
     'テストの中身は、このPCで何でもできます。'),
    ('allow_mcp_restart', 'development', 'このPCで動かす',
     '外部のAI（MCP）が、Studioを再起動する', ''),
    ('git_tools', 'development', 'Git',
     'Gitの状態・履歴・差分を見る', ''),
    ('allow_git_commit', 'development', 'Git',
     'コミットする', ''),
    ('allow_git_pull', 'development', 'Git',
     'リモートから取り込む（fetch・pull）', ''),
    ('allow_git_push', 'development', 'Git',
     'リモートへ送る（push）', ''),
)
LABELS = {key: label for key, _, _, label, _ in SWITCHES}
# 接続先の登録と一緒に決めるもの。{設定のキー: (方式, /remote の欄)}
METHODS = {'allow_ssh': ('SSH', 'SSH接続'),
           'agent_enabled': ('エージェント', 'エージェント'),
           'allow_github_source': ('GitHub', 'GitHub')}


def not_allowed(key):
    """断るときの文。どこで変えるかまで書く。"""
    if key in METHODS:
        return '%s方式が無効です。/remote の「%s」で有効化できます' % METHODS[key]
    return ('「%s」は許可されていません。管理者がログインして、/remote の'
            '「操作の許可」で変えられます（%s）' % (LABELS[key], key))
