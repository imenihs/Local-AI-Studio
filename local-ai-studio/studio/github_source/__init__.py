"""B方式（GitHub直接編集）の検証・出口実行連携基盤。

前提と責務の境界（docs/REMOTE_DEVELOPMENT_DESIGN.md §3.5）:
- GitHub上の編集主体は監督AIのGitHub連携であり、本モジュールは
  PAT等のGitHub認証情報を保存も受け取りもしない。gitの認証は
  SSH鍵やOSの資格情報ヘルパー、PR・マージは gh CLI 自身のログイン
  など、Local AI Studioの外で管理される仕組みに委ねる。そのため
  remote URLへの認証情報の埋め込みは拒否し、トークン環境変数も
  gh へ渡さない。
- 本モジュールが担うのは、指定コミットSHAの取得と一致検証、既存の
  作業ツリーに触らない独立worktreeでの固定チェック実行、結果の
  SHA + Job IDへの紐付け、検証記録の保存・照会（監査）と、出口
  実行（固定作業ブランチの作成・PR・マージ・削除）である。
- 作業ブランチはプロジェクトごとに1本固定（例 feat/work）で、
  機能ごとに増やさない。マージ後に削除し、次回同名で作り直す。
  基底ブランチへの直接push・任意ブランチ操作は提供せず、作業
  ブランチ名にmain/masterも指定できない。書き込みは
  allow_github_write（初期無効）+ confirm=true の二重ゲートで、
  PR・マージは検証合格記録（SHA + job_id）と束縛し、競合は
  自動解決せず停止する。

安全上の原則は既存モジュール（git_tools.py / test_runner.py）に合わせる:
- git実行は引数配列のsubprocessのみ（シェル解釈なし）、タイムアウト付き。
- 許可フラグは初期False。有効化はローカル設定でのみ行い、統合側は
  既存の二重opt-in（allow_host_test_execution + 環境変数）を確認した
  うえで allow_check_execution を立てること。取得したコードの実行は
  サンドボックスではない。
- 未実施（プロファイル未定義・実行未許可・事前条件違反）は合格扱いに
  せず、status='not_run' / passed=False として記録する。
- 検証結果の照会はSHA完全一致のみ。古いSHAの合格結果を別のSHAの
  合格として返すことは決してしない。

階層構成（機能単位の分割。行数ではなく責務で分ける）:
- validation.py: 入力検証（SHA・ブランチ・remote・固定プロファイル・
  コミット規約）と秘密情報マスク。副作用なし。
- config.py: ローカル設定の検証・正規化（権限系は初期無効）。
- git_fetch.py: git実行の共通基盤と、指定SHAの取得・一致検証。
- worktree.py: 独立worktreeの作成・特定・差分取得・後片付け。
- checks.py: 固定チェック実行と、SHAに紐付けた検証記録（監査）。
- exit_ops.py: 出口実行（固定作業ブランチ作成・PR・マージ・削除）と
  出口操作記録。git push と gh CLI の固定操作だけを使う。
- source.py: 状態の所有と上記mixinの合成（GitHubSource本体）。

互換性: 従来の単一モジュール時代の公開APIは、この __init__ から
再exportする。`from studio.github_source import GitHubSource`
等の既存importパスはそのまま使える。アンダースコア付きの名前も、
従来モジュール属性として参照されていたものは互換のため再export
する（新規コードは各責務モジュールから直接importすること）。
"""
from .checks import _now_iso
from .config import GitHubSourceConfig
from .source import GitHubSource
from .validation import (GitHubSourceError, _BRANCH_FORBIDDEN,
                         _JOB_ID_RE, _JAPANESE_RE, _REMOTE_NAME_RE,
                         _SCP_LIKE_RE, _SECRET_LIKE_RE, _SHA_RE, _SHELLS,
                         _USERINFO_RE, _redact, _validate_profiles,
                         normalize_sha, validate_base_branch,
                         validate_branch_name, validate_github_repo,
                         validate_japanese_commit_message, validate_remote)

__all__ = [
    'GitHubSource',
    'GitHubSourceConfig',
    'GitHubSourceError',
    'normalize_sha',
    'validate_base_branch',
    'validate_branch_name',
    'validate_github_repo',
    'validate_japanese_commit_message',
    'validate_remote',
]
