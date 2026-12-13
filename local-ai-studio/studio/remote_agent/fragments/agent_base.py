"""対象PC側エージェント断片: Agentクラスの土台。

役割:
- 対象プロジェクトのルート、隔離worktreeの配置先、固定テスト
  プロファイルという「対象PC側に固定された設定」を保持する。
  ジョブやモデルはこれを変更できない。
- git実行はhooksを無効化して行う。リポジトリ側フック（任意
  コード）を踏まないためである。job_idの検証とHEAD取得もここに
  置き、後続の操作断片が共通に使う。

注意: この断片で class Agent を開き、後続断片（read_ops 以降）が
そのメソッドとして続く。連結順序を変えるとスクリプトが壊れる
ため、順序は script.py だけが決める。
"""

AGENT_BASE = r'''class Agent:
    def __init__(self, config):
        # 設定は対象PC側に固定されたもの（forced command）か、ローカル
        # 設定所有者が組み立てたもの。ジョブやモデルは変更できない。
        self.root = Path(config["remote_root"]).resolve()
        self.worktree_root = Path(config["worktree_root"]).resolve()
        self.profiles = config.get("test_profiles") or {}
        # 保持日数は生のまま持ち、掃除の実行時に検証する。不正な設定で
        # 無関係な操作まで止めず、掃除だけを明示失敗にするためである。
        # 設定に無い場合（旧forced-command構成）は既定7日。
        self.worktree_retention_days = config.get(
            "worktree_retention_days", DEFAULT_WORKTREE_RETENTION_DAYS)

    def git(self, root, *args, timeout=60):
        # hooks無効化: リポジトリ側フック（任意コード）を踏まないため。
        return run_argv(["git", "-C", str(root), "-c", "core.hooksPath=/dev/null",
                         "-c", "core.quotepath=false", *args], timeout=timeout)

    def worktree_path(self, job_id):
        if not isinstance(job_id, str) or not JOB_ID.match(job_id):
            raise Refused("job_id must be 1-64 chars of [A-Za-z0-9_-]", "validation")
        return self.worktree_root / job_id

    def head_sha(self, root):
        rc, out, err = self.git(root, "rev-parse", "HEAD")
        if rc != 0:
            raise Refused("git rev-parse HEAD failed: " + err.strip()[:400],
                          "remote_error")
        return out.strip()

'''
