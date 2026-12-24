# -*- coding: utf-8 -*-
"""Bounded local development tasks, isolated candidates, persistent status.

開発ジョブの受付・実行・状態永続化を担う中核パッケージ。
編集は常に.localai-work 配下の隔離候補（candidate）に対して行い、
本番ソースへ直接書き込む経路は持たない。成功しても needs_review で
止め、正式反映は人間側の別手順（release_guard 等）に委ねる候補方式。
モデル出力や監督パッチが誤っていても実ソースは無傷で、差分と
検証結果を見てから採否を決められることがこの方式の狙い。

階層構成（機能単位の分割。行数ではなく責務で分ける）:
- paths.py:     対象パス検証（許可・拒否リスト、safe_name 等）。副作用なし。
- store.py:     SQLite 永続化と状態照会（表示用派生情報の組み立て）。
- workspace.py: ワークスペース解決、ソース読み取り、親候補引き継ぎ判定。
- review_state.py: 却下の記録と、反映できない古い候補の判定。
- submit.py:    受付検証（権限・冪等キー・パッチ事前検証）と再試行、投入。
- runner.py:    実行本体（候補作成→編集→検証→レビュー）と期限・予算管理。
- remote_verify.py: 候補生成後のリモート固定操作列（A/C共通）と合格判定。

本モジュールは従来の公開API（Jobs / safe_name 等）と import パス
（studio.jobs）をそのまま保つ再exportの入口として残す。
run_regressions / time 等、分割前にこのモジュール属性として
差し替え（patch）できた名前も同じ属性名で公開する。
"""
import asyncio, difflib, hashlib, json, os, re, time, uuid
from contextlib import closing
from pathlib import Path, PurePosixPath

from ..candidate_contract import CandidateContractMixin
from ..delegation import apply_edits, parse_object
from ..history import History
from ..inference import MODEL_IDLE_TIMEOUT_SECONDS
from ..project_instructions import collect_instructions
from ..telemetry import Events, Trace, current
from ..test_runner import (resolve_test_profile, run_regressions,
                           run_test_profile, snapshot_self, snapshot_workspace)
from ..verification import verify_candidate
from .paths import (DENY, DETERMINISTIC_MODE, EXTS, MAX_FILE, PATCH_MODES,
                    SPECIAL_NAMES, digest, is_regression_test, safe_name,
                    source_path)
from .review_state import JobReviewStateMixin
from .runner import JobRunnerMixin
from .store import JobStoreMixin
from .submit import JobSubmitMixin
from .workspace import JobWorkspaceMixin


# ジョブ管理本体。状態はSQLiteへ永続化し、再起動後も追跡できるようにする。
# 同時実行は run_gate で直列化し、GPUや候補ディレクトリの競合を避ける。
# 実装は機能別 mixin（store / workspace / submit / runner）に分割し、
# ここでは合成だけを行う。メソッドの呼び合い（self.submit 等）は従来通り。
class Jobs(JobStoreMixin, JobReviewStateMixin, JobWorkspaceMixin,
           JobSubmitMixin, JobRunnerMixin, CandidateContractMixin):
    pass


__all__ = [
    'Jobs', 'safe_name', 'is_regression_test', 'source_path', 'digest',
    'EXTS', 'SPECIAL_NAMES', 'DENY', 'MAX_FILE',
    'DETERMINISTIC_MODE', 'PATCH_MODES', 'run_regressions',
]
