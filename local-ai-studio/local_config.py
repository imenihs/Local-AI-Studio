"""Settings: config.json (tracked defaults) deep-merged with config.local.json (untracked).

Put values that belong to one installation (public URL, proxy address, private paths) in
config.local.json next to config.json; it is ignored by git. Objects merge key by key;
any other value (including lists) replaces the default.

PowerShell scripts read merged values with:
    .venv\\Scripts\\python.exe -B local_config.py remote.proxy_ip
which prints the value as JSON (missing keys print null).
"""
import json
import sys
from pathlib import Path

# 役割: 追跡対象の既定値(config.json)に、設置固有の設定(config.local.json、git管理外)を
# 深くマージして読む。公開URL・プロキシ等の環境依存値や、権限を緩める類の設定は既定値に
# 混ぜずローカルconfig側で上書きする想定で、リポジトリへ漏らさない。
BASE = Path(__file__).resolve().parent


# 辞書同士だけキー単位で再帰マージし、それ以外(リスト含む)は上書き側で置き換える。
# リストの部分マージは意図が読みにくいため行わない。
def merge(default, override):
    if isinstance(default, dict) and isinstance(override, dict):
        out = dict(default)
        for key, value in override.items():
            out[key] = merge(default[key], value) if key in default else value
        return out
    return override


# 設定読み込み。config.local.jsonがあれば上書きとして重ねる。オブジェクトでない場合は
# 黙って無視せずエラーにし、設定ミスに気付けるようにする。
def load(base=BASE):
    base = Path(base)
    config = json.loads((base / 'config.json').read_text(encoding='utf-8-sig'))
    local = base / 'config.local.json'
    if local.is_file():
        override = json.loads(local.read_text(encoding='utf-8-sig'))
        if not isinstance(override, dict):
            raise ValueError('config.local.json must contain a JSON object')
        config = merge(config, override)
    return config


# 'remote.proxy_ip'のようなドット区切りで引く。途中が欠けていれば既定値を返す。
def get(config, dotted, default=None):
    value = config
    for part in dotted.split('.'):
        if not isinstance(value, dict) or part not in value:
            return default
        value = value[part]
    return value


# 公開Web UI URLを末尾スラッシュ付きに正規化する。未設定なら空文字=ローカル専用として扱う。
def public_url(config):
    """The public Web UI URL ending in '/', or '' when this installation is local only."""
    url = (get(config, 'remote.public_url') or get(config, 'remote_login.url') or '').strip()
    return url.rstrip('/') + '/' if url else ''


# PowerShell等の起動スクリプトがマージ済み値をJSONで受け取るための小さなCLI。
if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('usage: local_config.py <dotted.key>')
    print(json.dumps(get(load(), sys.argv[1]), ensure_ascii=False))
