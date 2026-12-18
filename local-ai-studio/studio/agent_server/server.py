"""AgentServer 本体（組み立てと接続の寿命管理）。

役割: SQLite接続とスキーマ作成、機能別Mixinの組み立て、close。
個別機能は registry / queue / results / storage に分け、ここは
「どの部品で構成されるか」と接続の開閉だけを持つ。
状態（_db・_lock・_cond）はここで初期化し、各Mixinが共有する。
"""
import sqlite3
import threading
import time
from pathlib import Path

from .protocol import AgentError
from .queue import QueueMixin
from .registry import RegistryMixin
from .results import ResultsMixin
from .storage import StorageMixin


# 常駐エージェント接続を受けるサーバー本体（登録・キュー・結果・保存を合成）。
class AgentServer(RegistryMixin, QueueMixin, ResultsMixin, StorageMixin):
    """エージェント登録・認証・ジョブキューのロジック。

    db_path: SQLiteファイルのパス（親フォルダは作成する）。
    lease_seconds: 既定のlease期限。
    now_fn: テスト用の時計差し替え（epoch秒を返す callable）。
    max_attempts: lease期限切れ時の再貸出上限（貸出回数の上限、既定3）。
    """

    def __init__(self, db_path, lease_seconds=120, now_fn=None,
                 max_attempts=3):
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) \
                or max_attempts < 1:
            raise AgentError('rejected', 'max_attempts must be a positive int')
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self._now = now_fn or time.time
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS agents(
                    agent_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    token_hash TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    revoked_at REAL,
                    last_seen_at REAL,
                    agent_version TEXT
                );
                CREATE TABLE IF NOT EXISTS agent_jobs(
                    job_id TEXT PRIMARY KEY,
                    operation_id TEXT NOT NULL UNIQUE,
                    agent_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    lease_id TEXT,
                    lease_expires_at REAL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    expires_at REAL,
                    result_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_agent_jobs_queue
                    ON agent_jobs(agent_id, status, created_at);
                """)
            self._db.commit()
            self._recover()

    # 接続と資源を解放して終了する。
    def close(self):
        with self._lock:
            self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
