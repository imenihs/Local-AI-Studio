"""画面単位で分割された静的ファイルを読むテスト用ヘルパー（設計ID R）。

JS/CSSは機能分割されているため、文字列検査は分割前の画面単位で
連結して読む。読み込み順はHTMLのlink/script順と同じにする。
"""
import pathlib

_STATIC = pathlib.Path(__file__).resolve().parents[1] / "static"

_GROUPS = {
    "index.js": ("index-core.js", "index-history.js", "index-run.js",
                 "index-ui.js", "index-invite.js", "index-connections.js",
                 "index-local-rules.js", "index-plan.js", "index-sidebar.js", "index-header.js",
                 "index-compose.js", "index-render.js", "index-handlers.js"),
    "dev.html": ("dev.html", "dev-core.js", "dev-jobs.js", "dev-gpu.js",
                 "dev-workflows.js", "dev-delegations.js",
                 "dev-runs.js", "dev-works.js"),
    "dev.css": ("dev.css", "dev-components.css", "dev-accessibility.css"),
    "remote.js": ("remote.js", "remote-ops.js", "remote-admin.js"),
    "remote-settings.js": ("remote-settings-changes.js", "remote-settings.js",
                           "remote-settings-save.js",
                           "remote-settings-grants.js",
                           "remote-switches.js", "remote-permissions.js"),
    "remote.css": ("remote.css", "remote-components.css",
                   "remote-accessibility.css"),
    "index.css": ("index.css", "index-components.css",
                  "index-accessibility.css"),
}


def read_static(name):
    """分割ファイル群を画面単位で連結して返す。"""
    return "".join((_STATIC / f).read_text(encoding="utf-8")
                   for f in _GROUPS.get(name, (name,)))
