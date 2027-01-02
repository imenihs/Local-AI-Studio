# 許可の設定画面（機能別認可設計 §79、設計ID N-02）に出す日本語名と、
# 選んでも効かない組み合わせを見分けるための表。判定には使わない。
"""Japanese labels and applicability tables for the permission screen."""
from .capability_resources import parse_git_rule

FEATURES = {
    'source': 'ソースの読み取り', 'candidate': '候補の作成と編集',
    'task': '作業とジョブ', 'model': 'モデル', 'execution': '実行と検査',
    'git': 'Git', 'release': '正式反映', 'data': 'チャットと資料',
    'external': '外部サイト', 'service': 'サービスの管理',
    'admin': '利用者の管理',
}

OPERATIONS = {
    'source.list': 'ソースの一覧', 'source.read': 'ソースを読む',
    'source.search': 'ソースを検索する',
    'candidate.create': '開発ジョブを始める（候補を作る）',
    'candidate.edit': 'パッチで候補を作る', 'candidate.read': '候補を読む',
    'candidate.diff': '候補の差分を見る',
    'candidate.delete_path': '候補の中のファイルを消す',
    'candidate.discard': '候補を捨てる',
    'task.read': '作業とジョブの状況を見る',
    'task.continue': '作業を続ける・採否を記録する',
    'task.cancel': '作業とジョブを中止する',
    'task.retry': 'ジョブをやり直す',
    'task.reject': '候補や委任の結果を却下する',
    'task.workflow': '開発計画を実行する',
    'model.infer': 'モデルに答えさせる（チャットなど）',
    'model.delegate': 'モデルに調査や設計を任せる',
    'model.diagnostics': 'モデルとGPUの状態を見る',
    'model.benchmark': 'GPUの計測を実行する',
    'model.update': 'モデルを更新する',
    'exec.inspect': '調査とSSHの固定操作を実行する',
    'exec.test': '候補のテストとエージェントのジョブを実行する',
    'exec.cancel': '実行を中止する',
    'git.status': 'Gitの状態を見る', 'git.log': 'Gitの履歴を見る',
    'git.diff': 'Gitの差分を見る', 'git.fetch': 'Gitの更新を取得する（fetch）',
    'git.pull': 'Gitの更新を取り込む（pull）',
    'git.commit': 'Gitに記録する（commit）',
    'git.push': 'Gitで外へ送る（push）',
    'git.revert': 'Gitの変更を打ち消す（revert）',
    'git.verify': 'GitHubのコミットを検証する',
    'git.branch_create': 'GitHubの作業ブランチを作る',
    'git.branch_delete': 'GitHubの作業ブランチを消す',
    'git.pr_create': 'GitHubのPRを作る',
    'git.merge': 'GitHubのPRをマージする',
    'release.apply': '候補を正式反映する',
    'release.rollback': '正式反映を戻す',
    'data.chat_read': 'チャットを見る', 'data.chat_write': 'チャットに書く',
    'data.chat_delete': 'チャットを消す',
    'data.chat_import': 'チャットを読み込む',
    'data.export': 'チャットを書き出す',
    'data.document_read': '添付と資料を見る',
    'data.document_write': '添付と資料を加える',
    'data.document_delete': '添付と資料を消す',
    'data.memory_read': '要約を見る', 'data.memory_write': '要約を書き換える',
    'data.project_read': 'プロジェクトを見る',
    'data.project_write': 'プロジェクトを作る・直す',
    'data.project_delete': 'プロジェクトを消す',
    'external.web_read': 'Webページを読む',
    'external.web_search': 'Webを検索する（チャット）',
    'service.status': 'Studioの状態を見る',
    'service.restart': 'Studioを再起動する（MCPから）',
    'service.backup': 'バックアップを作る・設定する',
    'service.agent_register': 'エージェントを登録する・名前を変える',
    'service.agent_revoke': 'エージェントを失効させる',
    'admin.user_manage': '利用者を追加・変更する',
    'admin.resource_assign': '資源を割り当てる',
    'admin.audit_read': '監査ログを見る',
}

SERVICES = {
    'service:mcp_key': 'つないだAI（MCP）',
    'service:api_key': 'StudioのAPIキー（スクリプトやこのPCの道具）',
    'service:gateway_key': 'VS Code からの接続（中継）',
}

RESOURCE_KINDS = {'workspace': '作業フォルダー', 'ssh': 'SSH接続先',
                  'github': 'GitHubソース', 'agent': 'エージェント',
                  'branch': 'Gitのブランチ', 'remote': 'Gitのリモート'}

# 状態の確認は、設定を間違えたときの診断に使うので止められない（§57）。
ALWAYS_ON = frozenset({'service.status'})
# 操作IDは決まっているが、呼び出す入口がまだ無い。止めても何も変わらない。
NO_ENTRY = frozenset({'candidate.discard',
                      'exec.cancel'})
# MCPの入口は無いが、チャットから承認を求められる操作（§72）。
APPROVABLE_WITHOUT_ALIAS = frozenset({'release.apply'})

# ジョブと開発計画は、記録にある対象（作業フォルダー・SSH・エージェント）で
# 判定する（§63・§71）。
_JOB_OPERATIONS = frozenset({
    'candidate.create', 'candidate.edit', 'candidate.delete_path',
    'candidate.read', 'candidate.diff',
    'exec.test', 'release.apply', 'release.rollback', 'task.read', 'task.cancel', 'task.retry',
    'task.reject', 'task.workflow'})
# 対象の種類ごとに、対象別の判定が届く操作。ここに無い組み合わせは、設定
# しても効かないので画面で選ばせない。
RESOURCE_OPERATIONS = {
    'workspace': _JOB_OPERATIONS | {
        'source.list', 'source.read', 'source.search', 'exec.inspect',
        'model.delegate', 'task.continue', 'git.status', 'git.log',
        'git.diff', 'git.fetch', 'git.pull', 'git.commit', 'git.push',
        'git.revert'},
    'ssh': _JOB_OPERATIONS | {'exec.inspect'},
    'agent': _JOB_OPERATIONS,
    'github': frozenset({'git.verify', 'git.branch_create',
                         'git.branch_delete', 'git.pr_create', 'git.merge'}),
    # §80。pushは送り先のブランチ、それ以外は今のブランチで判定する。
    'branch': frozenset({'git.commit', 'git.revert', 'git.pull', 'git.push'}),
    'remote': frozenset({'git.fetch', 'git.pull', 'git.push'}),
}


def operation_label(operation_id):
    return OPERATIONS.get(operation_id, str(operation_id))


def feature_label(feature_id):
    return FEATURES.get(feature_id, str(feature_id))


def resource_label(resource_id, names=None):
    rule = parse_git_rule(resource_id)
    if rule:
        kind = 'ブランチ' if rule[0] == 'branch' else 'リモート'
        return f'{resource_label(rule[1], names)}の{kind}「{rule[2]}」'
    kind, _, name = str(resource_id).partition(':')
    shown = (names or {}).get(resource_id, name)
    return f'{RESOURCE_KINDS[kind]}「{shown}」' \
        if kind in RESOURCE_KINDS else str(resource_id)
