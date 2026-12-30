"""保持期間と日次監査ログのローテーション。

役割:
- 監査ログ（JSONL）を日付付きファイルへ日次分割し、保持期間を
  過ぎた日次ファイルだけを削除する。日付なしの旧形式ファイル
  （例: ``remote-audit.jsonl``）は既存ログとして一切消さず、
  追記もしない（新しい記録は日次ファイルへ書く）。
- 保持日数の検証を一箇所に集める。監査ログ（既定90日、2026-12-16確定。拒否監査も90日で期限切れ自動削除）と
  worktree（既定7日）で同じ規則を使う。

削除の安全側の決めごと:
- 対象は ``<stem>-YYYY-MM-DD<suffix>`` 形式で日付が実在し、
  保持期間を過ぎた通常ファイルだけ。未来日付・日付が読めない
  ファイル・他名義のファイル・シンボリックリンクは消さない。
- 削除失敗（使用中など）は監査記録自体を止めない。記録の書込
  失敗は例外として呼び出し側へ伝える（fail-closed は呼び出し側）。
"""
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_AUDIT_RETENTION_DAYS = 90
DEFAULT_WORKTREE_RETENTION_DAYS = 7
# 判断の済んだ候補の写し（copy_cleanup.py）。バックアップの保持と同じ日数。
DEFAULT_COPY_RETENTION_DAYS = 14
MAX_RETENTION_DAYS = 3650


def validate_retention_days(value, label='retention_days', default=None):
    """保持日数を検証する。None は default（無ければエラー）。"""
    if value is None:
        if default is None:
            raise ValueError(f'{label} が必要です')
        value = default
    if type(value) is not int or not 1 <= value <= MAX_RETENTION_DAYS:
        raise ValueError(
            f'{label} は1〜{MAX_RETENTION_DAYS}の整数で指定してください')
    return value


def dated_log_path(base_path, day):
    """基準パスから日次ファイルのパスを作る（stem-YYYY-MM-DD+suffix）。"""
    base = Path(base_path)
    return base.with_name(f'{base.stem}-{day.isoformat()}{base.suffix}')


def _dated_log_day(base, name):
    """ファイル名がこの基準パスの日次ファイルならその日付を返す。"""
    pattern = (r'^' + re.escape(base.stem) + r'-(\d{4}-\d{2}-\d{2})'
               + re.escape(base.suffix) + r'$')
    match = re.match(pattern, name)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None  # 実在しない日付のファイルは勝手に消さない


def prune_dated_logs(base_path, retention_days, today=None):
    """保持期間を過ぎた日次ログだけを削除し、削除した名前を返す。

    保持は「当日を含めて retention_days 日分」（run_logged.py と
    同じ数え方）。旧形式（日付なし）・未来日付・他名義・リンクは
    対象外。削除できないファイルは残して次回に委ねる。
    """
    retention_days = validate_retention_days(retention_days)
    base = Path(base_path)
    today = today or date.today()
    cutoff = today - timedelta(days=retention_days - 1)
    removed = []
    if not base.parent.is_dir():
        return removed
    for path in sorted(base.parent.glob(f'{base.stem}-*{base.suffix}')):
        day = _dated_log_day(base, path.name)
        if day is None or day >= cutoff:
            continue
        if path.is_symlink() or not path.is_file():
            continue
        try:
            path.unlink()
        except OSError:
            continue  # 使用中などで消せなくても記録は止めない
        removed.append(path.name)
    return removed


def append_daily_jsonl(base_path, entry, retention_days, moment=None):
    """entry を当日の日次ファイルへ追記し、期限切れを掃除する。

    戻り値は実際に書いた日次ファイルのパス。書込失敗は例外を
    そのまま上げる（呼び出し側が fail-closed にできるため）。
    旧形式ファイルには触らない。
    """
    retention_days = validate_retention_days(retention_days)
    moment = moment or datetime.now().astimezone()
    base = Path(base_path)
    base.parent.mkdir(parents=True, exist_ok=True)
    path = dated_log_path(base, moment.date())
    with path.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + '\n')
    prune_dated_logs(base, retention_days, today=moment.date())
    return path
