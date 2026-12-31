"""対象PC側エージェントスクリプトの組み立て（断片の連結）。

役割:
- fragments/ 配下の機能別断片を、固定順序で連結して単一の
  REMOTE_AGENT_SCRIPT にする。対象PCへはこの単一スクリプトだけ
  が送られ、追加ファイルの配布は不要である（stdin方式でも
  forced-command方式でも同じ文字列を使う）。
- 順序は安全上も構文上も固定である。shared_text（秘密を伏せる・検索）→
  preamble（定数・拒否・結果整形）→ path_safety（パス検証）→ process（実行・PID基盤）→
  agent_base（class Agent を開く）→ 各操作断片（Agentのメソッド）
  → entrypoint（main）。順序を変えると、未定義参照やクラス定義
  の崩れでスクリプト全体が壊れる。
- 断片への分割は読み手のための責務分離であり、対象PCで実行
  される内容は従来の単一文字列と同一である。断片を編集したら、
  連結結果が意図どおりか（構文・固定操作集合・拒否挙動）を
  関連テストで確認すること。
"""
import inspect

from agent import shared_text

from .fragments.agent_base import AGENT_BASE
from .fragments.check_control import CHECK_CONTROL
from .fragments.check_ops import CHECK_OPS
from .fragments.diff_and_cleanup import DIFF_AND_CLEANUP
from .fragments.entrypoint import ENTRYPOINT
from .fragments.path_safety import PATH_SAFETY
from .fragments.preamble import PREAMBLE
from .fragments.process import PROCESS
from .fragments.read_ops import READ_OPS
from .fragments.worktree_ops import WORKTREE_OPS

# 秘密を伏せる処理と検索。この PC で使うものと同じ中身を送る。
SHARED_TEXT = inspect.getsource(shared_text) + "\n"

# 連結順序は固定（上記docstring参照）。並べ替えないこと。
REMOTE_AGENT_SCRIPT = "".join([
    SHARED_TEXT,
    PREAMBLE,
    PATH_SAFETY,
    PROCESS,
    AGENT_BASE,
    READ_OPS,
    WORKTREE_OPS,
    CHECK_CONTROL,
    CHECK_OPS,
    DIFF_AND_CLEANUP,
    ENTRYPOINT,
])
