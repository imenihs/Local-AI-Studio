"""Web UI から remote 設定（SSH / エージェント / GitHub）を管理するための基盤。

従来、権限設定はローカル config の手編集のみだった。手編集が面倒という
要望に応え、Web UI から設定できるようにする。ただし安全性は落とさない:

- 設定変更 API は許可ネットワーク（初期値: localhost だけ。LAN・VPN は
  ローカル設定で明示する）からの直接アクセス、または
  admin ユーザセッション（プロキシ経由含む）の場合だけ許可する
  （admin 判定は integration.py の共通ゲート）。許可範囲はローカルconfigの
  development.remote.config_allowed_networks でのみ変更でき、Web UIからは
  変更できない。送信元IPは直接接続のもので判定し、X-Forwarded-For は
  信頼しない（プロキシ経由を示すヘッダー付きは許可ネットワークとして
  数えない）。
- 既存の Bearer 認証ミドルウェアもそのまま通る（許可ネットワーク限定は追加の壁）。
- 変更前に UI で内容確認（confirm=true 必須）、変更後は監査ログへ記録する。
  監査ログには有効化フラグと登録名だけを書き、鍵パス・トークン等の
  秘密情報は記録しない。
- SSH 秘密鍵はパスだけを扱い、中身は読まない・受け取らない。
- 入力は保存前にすべて検証する（ホスト形式・ポート・パス・テスト
  プロファイル等）。不正値は明示エラーで、部分保存はしない。
- 保存先は常に config.local.json（git管理外のユーザ設定）だけ。
  配布 config.json は読み取り専用として扱い、実行時に一切書き換えない
  （ユーザ設定と配布既定値を分離し、設定保存が git 追跡ファイルを汚して
  pull を塞いだり、注入された値が配布物へ混ざったりするのを防ぐ）。
  既存の config.local.json を壊さないよう、ディスク上の現在値を読み直して
  development.remote だけを差し替え、バックアップを作ってから原子的に
  書き込む。config.json 側にだけ定義され UI で削除された SSH対象 /
  GitHubソースは、config.local.json 側に墓標（null）を書いて深いマージで
  復活しないようにする（config.json は触らない）。
  書き込み先が config.local.json 以外になる経路はコード上持たず、
  シンボリックリンク越しの書き込みも拒否する。
"""
import copy
import ipaddress
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from .github_source import GitHubSourceConfig
from .retention import (DEFAULT_AUDIT_RETENTION_DAYS,
                        DEFAULT_COPY_RETENTION_DAYS,
                        DEFAULT_WORKTREE_RETENTION_DAYS, append_daily_jsonl,
                        validate_retention_days)
from .ssh_executor import SshTargetConfig, validate_test_profiles

from .remote_settings_validation import (  # noqa: F401 互換再輸出
    DEFAULT_ALLOWED_NETWORKS, SettingsError, is_allowed_client,
    is_loopback_host, require_allowed_client, require_loopback,
    settings_summary, validate_allowed_networks,
    validate_remote_settings)

# 設定ファイルへ書くのは、外部開発の設定とバックアップの設定の2か所。別々の
# インスタンスから同時に保存しても、片方の変更が消えないよう1つにそろえる。
_FILE_LOCK = threading.Lock()
# 保存のたびに残す、変更前の設定ファイルの数。
CONFIG_BACKUPS_KEPT = 10


class RemoteSettingsStore:
    """remote設定の読み書き。保存先は config.local.json のみ。

    配布 config.json は読み取り専用で、ここから書き込む経路は無い。
    保存は既存 local 設定へのマージ＋バックアップ＋原子的置換。
    """

    # ユーザ設定の保存先ファイル名。配布 config.json と混同しないよう固定。
    LOCAL_CONFIG_NAME = 'config.local.json'
    DISTRIBUTED_CONFIG_NAME = 'config.json'

    def __init__(self, base, audit_retention_days=None):
        self.base = Path(base)
        self._lock = _FILE_LOCK
        # 明示指定が無ければ監査記録時に config から読む。
        self._audit_retention_days = (
            validate_retention_days(audit_retention_days,
                                    'audit_retention_days')
            if audit_retention_days is not None else None)

    @property
    def _local_path(self):
        return self.base / self.LOCAL_CONFIG_NAME

    @property
    def _distributed_path(self):
        return self.base / self.DISTRIBUTED_CONFIG_NAME

    def _read_json(self, path):
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except ValueError as e:
            raise SettingsError(f'{path.name} がJSONとして読めません: {e}') from None
        if not isinstance(data, dict):
            raise SettingsError(f'{path.name} はJSONオブジェクトである必要があります')
        return data

    def current_remote(self, merged_config):
        """現在の有効な remote 設定（表示用。秘密情報は含まない形に整える）。"""
        dev = (merged_config or {}).get('development') or {}
        remote = dev.get('remote') if isinstance(dev, dict) else None
        remote = copy.deepcopy(remote) if isinstance(remote, dict) else {}
        # 墓標(null)が未マージのまま来ても表示・編集対象にしない。
        for group in ('ssh_targets', 'github_sources'):
            entries = remote.get(group)
            if isinstance(entries, dict):
                remote[group] = {k: v for k, v in entries.items()
                                 if v is not None}
        # 表示・編集用に不足キーを補う。既存の未知キーはそのまま見せる。
        remote.setdefault('config_allowed_networks',
                          list(DEFAULT_ALLOWED_NETWORKS))
        remote.setdefault('allow_isolated_exec', False)
        remote.setdefault('allow_ssh', False)
        remote.setdefault('ssh_targets', {})
        remote.setdefault('agent', {'enabled': False, 'lease_seconds': 120})
        remote.setdefault('allow_github_source', False)
        remote.setdefault('github_sources', {})
        remote.setdefault('audit_retention_days',
                          DEFAULT_AUDIT_RETENTION_DAYS)
        remote.setdefault('worktree_retention_days',
                          DEFAULT_WORKTREE_RETENTION_DAYS)
        remote.setdefault('candidate_copy_retention_days',
                          DEFAULT_COPY_RETENTION_DAYS)
        return remote

    def _write_local_json(self, data):
        """config.local.json へバックアップ＋原子的に書き込み、バックアップ名を返す。

        保存先はこの関数で config.local.json に固定する。配布 config.json
        へ書く経路は持たない。config.local.json 自体がシンボリックリンク
        の場合は、リンク先（配布ファイル等）を上書きしないよう拒否する。
        一時ファイルとバックアップは排他作成し、事前に仕込まれた
        シンボリックリンクを辿って別ファイルを書き換えることも防ぐ。
        """
        path = self._local_path
        if path.is_symlink():
            raise SettingsError(
                'config.local.json がシンボリックリンクのため保存できません'
                '（リンクを外して実ファイルにしてください）')
        backup = None
        if path.is_file():
            stamp = time.strftime('%Y%m%d%H%M%S')
            # 同じ秒に続けて保存したら、一番大きい番号の次から付ける。掃除で
            # 空いた小さい番号を使うと、新しい控えが古い扱いで消えるため。
            suffix = max((number for made, number, _
                          in self._config_backups() if made == stamp),
                         default=-1) + 1
            while True:
                name = (f'{path.name}.bak-{stamp}' if suffix == 0
                        else f'{path.name}.bak-{stamp}-{suffix}')
                candidate = path.with_name(name)
                try:
                    # 'xb' 排他作成: 既存ファイル/リンクがあれば失敗する。
                    with open(candidate, 'xb') as fh:
                        fh.write(path.read_bytes())
                except FileExistsError:
                    suffix += 1
                    continue
                backup = candidate
                break
        # 書き込み途中の破損を避けるため、一時ファイル経由で置き換える。
        # mkstemp は排他作成なので、仕込まれたリンクを辿らない。
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.base), prefix=path.name + '.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                fh.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        self._prune_config_backups()
        return backup.name if backup else None

    def _config_backups(self):
        """変更前の設定ファイルを (日時, 番号, パス) の一覧で返す。"""
        pattern = re.compile(re.escape(self.LOCAL_CONFIG_NAME)
                             + r'\.bak-(\d{14})(?:-(\d+))?')
        found = []
        for path in self.base.iterdir():
            match = pattern.fullmatch(path.name)
            if match and path.is_file() and not path.is_symlink():
                found.append((match.group(1), int(match.group(2) or 0), path))
        return found

    def _prune_config_backups(self):
        """変更前の設定ファイルを、新しい順に CONFIG_BACKUPS_KEPT 件だけ残す。"""
        found = sorted(self._config_backups(), reverse=True)
        for _, _, path in found[CONFIG_BACKUPS_KEPT:]:
            try:
                path.unlink()
            except OSError:
                pass  # 保存は済んでいる。残っても次の保存でまた試す

    def save_section(self, key, value):
        """config.local.json の最上位の1項目だけを差し替える。

        検証は呼び出し側で済ませる。ほかの項目は触らない。
        """
        with self._lock:
            data = self._read_json(self._local_path)
            data[key] = value
            return self._write_local_json(data)

    def update_development(self, change):
        """development の一部の項目だけを差し替える（§79）。

        change には今の development を渡し、書き換える項目の辞書を受け取る。
        値が None の項目は消す。change が None を返したら何も書かない。
        読み取り・照合・書き込みを同じロックの中で行い、間に入った別の
        保存を消さない。戻り値はバックアップ名（元のファイルが無ければ
        空文字）、書かなかったときは None。
        """
        with self._lock:
            data = self._read_json(self._local_path)
            development = data.get('development')
            development = dict(development) \
                if isinstance(development, dict) else {}
            values = change(dict(development))
            if values is None:
                return None
            for key, value in values.items():
                if value is None:
                    development.pop(key, None)
                else:
                    development[key] = value
            data['development'] = development
            return self._write_local_json(data) or ''

    def _distributed_remote(self):
        """配布 config.json の development.remote を読むだけ（書き込まない）。

        壊れた配布ファイルは保存前に弾く。ファイルが無ければ空扱い。
        """
        if not self._distributed_path.is_file():
            return {}
        data = self._read_json(self._distributed_path)
        development = data.get('development')
        remote = (development.get('remote')
                  if isinstance(development, dict) else None)
        return remote if isinstance(remote, dict) else {}

    def _with_tombstones(self, remote):
        """保存用 remote に、配布側で削除済み項目の墓標(null)を足す。

        config.json 側にだけ定義され保存内容に無い SSH対象 / GitHub
        ソースは、そのままでは深いマージで復活する。配布ファイルを
        書き換える代わりに、config.local.json 側へ null を書いて
        マージ時に消す（local_config.merge / load_merged_config 参照）。
        戻り値は保存用コピーで、呼び出し側へ返す remote は汚さない。
        """
        stored = copy.deepcopy(remote)
        distributed = self._distributed_remote()
        for group in ('ssh_targets', 'github_sources'):
            entries = distributed.get(group)
            if not isinstance(entries, dict):
                continue
            for name in entries:
                if isinstance(name, str) and name not in stored[group]:
                    stored[group][name] = None
        return stored

    def save(self, payload, preserve_allowed_networks=None):
        """検証済み remote 設定を config.local.json へ保存する。

        配布 config.json は読み取り専用で、ここでは一切書き換えない。
        config_allowed_networks はローカルconfigでのみ変更できるため、
        preserve_allowed_networks が渡された場合は payload の値を無視して
        現在値を保持する（許可範囲をWeb UIから広げさせない）。
        config.local.json が壊れている場合は上書きせず明示エラーにする
        （黙って配布側へ逃がしたり、既存のユーザ設定を消したりしない）。
        """
        remote = validate_remote_settings(payload)
        if preserve_allowed_networks is not None:
            remote['config_allowed_networks'] = validate_allowed_networks(
                preserve_allowed_networks)
        with self._lock:
            # 読み取りを全部終えてから書く。壊れたファイルがあれば
            # 何も書かずに弾く。
            data = self._read_json(self._local_path)
            stored_remote = self._with_tombstones(remote)
            # 既存のユーザ設定（remote 以外）を壊さないよう、
            # development.remote だけを差し替える。
            development = data.get('development')
            if not isinstance(development, dict):
                development = {}
                data['development'] = development
            development['remote'] = stored_remote
            backup = self._write_local_json(data)
        # config_backup は後方互換のため残すが、配布 config.json は
        # もう書き換えないので常に None。
        return {'remote': remote, 'saved_to': self.LOCAL_CONFIG_NAME,
                'backup': backup, 'config_backup': None}

    def load_merged_config(self):
        """config.json + config.local.json を local_config と同じ規則で読む。

        保存直後に再起動なしで反映するため、ディスクから読み直す。
        ssh_targets / github_sources の null は墓標として配布側の
        定義を消す（local_config.merge と同じ規則を保つこと）。
        """
        tombstone_groups = {('development', 'remote', 'ssh_targets'),
                            ('development', 'remote', 'github_sources')}

        def merge(default, override, path=()):
            if isinstance(default, dict) and isinstance(override, dict):
                out = dict(default)
                for key, value in override.items():
                    if value is None and path in tombstone_groups:
                        out.pop(key, None)
                    elif key in default:
                        out[key] = merge(default[key], value, path + (key,))
                    elif path + (key,) in tombstone_groups \
                            and isinstance(value, dict):
                        out[key] = {k: v for k, v in value.items()
                                    if v is not None}
                    else:
                        out[key] = value
                return out
            return override
        config = self._read_json(self._distributed_path)
        if self._local_path.is_file():
            config = merge(config, self._read_json(self._local_path))
        return config

    # --- 監査ログ -----------------------------------------------------------
    def _audit_retention(self):
        """監査ログ保持日数。config が読めなければ既定値で記録を続ける。"""
        if self._audit_retention_days is not None:
            return self._audit_retention_days
        try:
            remote = self.current_remote(self.load_merged_config())
            return validate_retention_days(
                remote.get('audit_retention_days'), 'audit_retention_days',
                default=DEFAULT_AUDIT_RETENTION_DAYS)
        except Exception:
            # 設定が壊れていても監査記録自体は止めない。
            return DEFAULT_AUDIT_RETENTION_DAYS

    def audit(self, action, summary, client='allowed_network'):
        """設定変更を監査ログへ記録する（秘密情報は summary に入れない）。

        日次ファイル（remote-settings-audit-YYYY-MM-DD.jsonl）へ追記し、
        保持期間を過ぎた日次ファイルだけを削除する。
        日付なしの旧形式ファイルは消さず、追記もしない。
        """
        path = self.base.parent / 'runtime' / 'remote-settings-audit.jsonl'
        entry = {'ts': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                 'action': action, 'client': client, 'summary': summary}
        with self._lock:
            append_daily_jsonl(path, entry, self._audit_retention())
        return entry
