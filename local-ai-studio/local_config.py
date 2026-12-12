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

BASE = Path(__file__).resolve().parent


def merge(default, override):
    if isinstance(default, dict) and isinstance(override, dict):
        out = dict(default)
        for key, value in override.items():
            out[key] = merge(default[key], value) if key in default else value
        return out
    return override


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


def get(config, dotted, default=None):
    value = config
    for part in dotted.split('.'):
        if not isinstance(value, dict) or part not in value:
            return default
        value = value[part]
    return value


def public_url(config):
    """The public Web UI URL ending in '/', or '' when this installation is local only."""
    url = (get(config, 'remote.public_url') or get(config, 'remote_login.url') or '').strip()
    return url.rstrip('/') + '/' if url else ''


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('usage: local_config.py <dotted.key>')
    print(json.dumps(get(load(), sys.argv[1]), ensure_ascii=False))
