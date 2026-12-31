"""Remote-side fixed-operation agent script (design 4.2, option A-1/A-2 hybrid).

``REMOTE_AGENT_SCRIPT`` is a self-contained Python program (standard library
only) that runs on the target PC. It is delivered in one of two ways:

- stdin mode (default): the executor sends ``AGENT_CONFIG_JSON`` +
  ``REQUEST_JSON`` assignments followed by this script to ``ssh host
  python3 -``. The values are embedded with ``repr()`` escaping, so request
  data can never break out into code, and no shell ever sees it.
- forced-command mode: this script, with the config assignment prepended,
  is pinned on the target PC behind an ``authorized_keys`` ``command=``
  restriction; the executor then sends only the request JSON on stdin.

Either way the agent re-validates everything itself (fixed operation set,
relative paths, secret files, symlink escapes, pinned base SHA, fixed test
profiles). It never trusts the caller: a compromised or buggy client still
cannot reach arbitrary shell, the existing working tree, or secret files.

日本語メモ: 対象PC側で動く固定操作エージェント。クライアント側の検証に
頼らず、ここでも全入力を再検証する（多層防御）。既存作業ツリーには
一切書かず、書込は基準SHAから作った独立worktree内のみ。

階層構成（機能単位の分割。行数ではなく責務で分ける）:
- script.py: 断片の連結順序を固定し、REMOTE_AGENT_SCRIPT を組み立てる。
- fragments/preamble.py: 定数・固定操作集合・拒否・結果整形。
- fragments/path_safety.py: パス検証と秘密ファイル拒否（多層防御の要）。
- fragments/process.py: argv実行・環境浄化・PID生存/再利用確認。
- agent/shared_text.py: 秘密を伏せる処理と検索（この PC と同じもの）。
- fragments/agent_base.py: Agentの土台（固定設定・git実行・job_id検証）。
- fragments/read_ops.py: 読み取り専用操作。
- fragments/worktree_ops.py: 隔離worktree作成とファイル適用（巻き戻し付き）。
- fragments/check_control.py: 固定プロファイル検証・排他ロック・停止制御。
- fragments/check_ops.py: 検査実行とキャンセル。
- fragments/diff_and_cleanup.py: 差分取得とworktree破棄。
- fragments/entrypoint.py: 入口（固定操作のみ受付、結果JSON出力）。

互換性: 公開APIは従来どおり REMOTE_AGENT_SCRIPT のみで、この
__init__ から再exportする。`from studio.remote_agent import
REMOTE_AGENT_SCRIPT` の既存importパスはそのまま使える。対象PCで
実行されるスクリプト内容は、分割前と同一である。
"""
from .script import REMOTE_AGENT_SCRIPT

__all__ = ['REMOTE_AGENT_SCRIPT']
