# -*- coding: utf-8 -*-
"""候補の共通の契約（実行能力設計 §95、設計ID H-02）。

画面・チャット・外のAI（MCP）のどこから見ても、候補の中身・確かめたこと・
次にできることが同じになるように、ここ1か所で組み立てる。

- 「できるか」は候補の状態だけで決める。だれに許すかは、これまでどおり各入口の
  認可が決める。ここで possible でも、許可の無い相手は断られる。
- 正式反映・却下・元に戻す操作は、実行の直前にも同じ判定を通す。表示と実際が
  食い違わないようにするため。最後の照合は、これまでどおり release_guard が行う。
- 今ある応答の項目は変えない。`contract` を足すだけにして、つながっている
  外のAIの作業を止めない。
"""
import hashlib
import json
from pathlib import Path

from . import candidate_check, promotion, test_evidence
from .copy_cleanup import REMOVED_MESSAGE, copy_removed
from .test_runner import host_execution_enabled

VERSION = 1
SCREEN, CHAT, MCP = 'screen', 'chat', 'mcp'
ACTIVE = ('queued', 'running')
RETRYABLE = ('failed', 'cancelled', 'interrupted')

# 操作ID（capability_registry と同じ）、画面での呼び名、入口ごとの道具。
# 道具が無い入口では、画面で行うことを伝える。
OPERATIONS = (
    ('candidate.diff', '差分を見る', {
        CHAT: ('get_development_diff',), MCP: ('get_development_diff',)}),
    ('candidate.read', '候補のファイルを読む', {
        CHAT: ('read_candidate_source',), MCP: ('read_candidate_source',)}),
    ('exec.inspect', '自分で選んだ命令で候補を確かめる', {
        CHAT: ('run_isolated_command',), MCP: ('run_isolated_command',)}),
    ('exec.test', '候補のテストを動かす', {
        CHAT: ('run_candidate_tests',), MCP: ('run_candidate_tests',)}),
    ('candidate.create', '候補を継承して直す', {
        CHAT: ('submit_candidate_patch', 'submit_development_job'),
        MCP: ('submit_supervisor_patch', 'submit_development_job')}),
    ('task.cancel', '中止', {MCP: ('cancel_development_job',)}),
    ('task.retry', '再試行', {
        CHAT: ('retry_development_job',), MCP: ('retry_development_job',)}),
    ('task.reject', '却下', {CHAT: ('reject_candidate_job',)}),
    ('release.apply', '正式反映', {CHAT: ('approve_candidate_job',)}),
    ('release.rollback', '反映を元に戻す', {}),
)
PLACE = '開発画面（/dev）で、本人が行います'


def _blocker(code, message, files=()):
    found = {'code': code, 'message': message}
    if files:
        found['files'] = sorted(files)
    return found


def _names(files):
    shown = sorted(files)
    rest = len(shown) - 5
    return ', '.join(shown[:5]) + (' ほか%d件' % rest if rest > 0 else '')


def _folder(base, job_id):
    return Path(base) / '.localai-work' / str(job_id)


def _manifest(base, job_id):
    try:
        data = json.loads((_folder(base, job_id) / 'manifest.json')
                          .read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) \
        and isinstance(data.get('files'), dict) else None


def _verification(row):
    """確かめたこと。「試験をしていない」を、合格と読める形で返さない。"""
    result = row.get('result') or {}
    checked = result.get('verification')
    checked = checked if isinstance(checked, dict) else {}
    tests = checked.get('regressions')
    tests = tests if isinstance(tests, dict) else {}
    outcome = {'pass': 'passed', 'fail': 'failed', 'error': 'failed',
               'timeout': 'failed'}.get(tests.get('status'), 'not_run')
    remote = checked.get('remote')
    found = {'status': checked.get('status') or 'not_run',
             'requested': (row.get('request') or {}).get('verification_level'),
             'tests': outcome, 'test_count': tests.get('test_count'),
             'test_scope': tests.get('test_scope'),
             'skipped': (tests.get('cases') or {}).get('skipped'),
             'remote': remote.get('status') if isinstance(remote, dict)
             else None}
    if checked.get('reason'):
        found['reason'] = checked['reason']
    return found


def _changes(manifest, result, renamed):
    """変わるファイルだけを、変更の種類と前後のハッシュで並べる。"""
    after = result.get('candidate_hashes')
    if manifest is None or not isinstance(after, dict):
        return None     # 候補ができていない。「変更なし」とは区別する
    found = []
    for path, old in sorted(manifest['files'].items()):
        new = after.get(path)
        if new == old:
            continue
        item = {'path': path, 'before': old, 'after': new, 'change': (
            'add' if old is None else 'delete' if new is None else 'update')}
        if path in renamed:
            item['renamed_from'] = renamed[path]
        found.append(item)
    return found


def _guard(base):
    """照合に使う release_guard。読めなくても、状態の照会は止めない。"""
    try:
        return promotion._load_guard(base)
    except Exception:
        return None


GUARD_MISSING = _blocker(
    'GUARD_MISSING', '反映を確かめる部品（release_guard.py）を読めません。'
    'Studio の導入先のファイルを確かめてください')


def _content_blockers(base, row):
    """候補と元のファイルが、作ったときのままか。書き込みはしない。"""
    job_id, result = row['id'], row.get('result') or {}
    guard = _guard(base)
    if guard is None:
        return [GUARD_MISSING]
    try:
        folder, root, files, candidate = guard.load(Path(base), job_id)
        deleted = guard.load_deleted(folder, files)
        state = guard.candidate_state(candidate, files, deleted)
        diff = (folder / 'changes.diff').read_text(encoding='utf-8')
    except (OSError, ValueError, KeyError, TypeError):
        return [_blocker('CANDIDATE_MISSING',
                         '候補のファイルが無いか、記録を読めません。'
                         '新しいジョブで作り直してください')]
    found = []
    if state is None or state != result.get('candidate_hashes') \
            or hashlib.sha256(diff.encode('utf-8')).hexdigest() \
            != result.get('diff_hash'):
        found.append(_blocker(
            'CANDIDATE_CHANGED', '検証した後に、候補か差分が変わっています。'
            '新しいジョブで作り直してください'))
    moved = []
    for name, old in files.items():
        path = guard.safe_path(root, name)
        if guard.digest(path) != old or (old is None and path.exists()):
            moved.append(name)
    if moved:
        found.append(_blocker(
            'SOURCE_CHANGED', '候補の作成後に、元のファイルが変わりました: '
            + _names(moved) + '。今のファイルに対して、新しいジョブで作り直してください',
            moved))
    try:
        rules = guard.changed_rules(folder)
    except (OSError, ValueError, KeyError, TypeError):
        rules = []      # 旧版の記録。反映するときの扱いと同じにする
    if rules:
        found.append(_blocker(
            'RULES_CHANGED', '候補の作成後に、指示書が変わりました: '
            + _names(rules) + '。この候補を継承して、新しい指示書に合わせて'
            '作り直してください', rules))
    return found


def _state_blockers(row):
    """反映の記録と実行状態から、これ以上進めない理由を1つ返す。"""
    status = (row.get('promotion') or {}).get('status')
    if status == 'recovery_required':
        return [_blocker('RECOVERY_REQUIRED',
                         '前回の正式反映が途中で止まっています。開発画面（/dev）の'
                         '「反映を元に戻す」を先に行ってください')]
    if status in ('applying', 'rolling_back') \
            or row.get('stage') == 'auto-promoting':
        return [_blocker('BUSY', '正式反映か、元に戻す処理が続いています')]
    if status == 'promoted' or row.get('category') == 'integrated':
        return [_blocker('ALREADY_APPLIED', '正式反映済みです')]
    if status not in (None, 'rolled_back'):
        return [_blocker('RECORD_UNREADABLE',
                         '正式反映の記録を読めません。候補のフォルダの '
                         'promotion.json を確かめてください')]
    if row.get('status') != 'needs_review':
        return [_blocker('NOT_READY', '承認待ちの候補ではありません')]
    return []


def _rollback_blockers(base, row):
    status = (row.get('promotion') or {}).get('status')
    if status not in ('promoted', 'recovery_required'):
        return [_blocker('BUSY', '正式反映か、元に戻す処理が続いています')
                if status in ('applying', 'rolling_back') else
                _blocker('NOT_APPLIED', '正式反映していないため、戻すものがありません')]
    guard, changed, lost = _guard(base), [], []
    if guard is None:
        return [GUARD_MISSING]
    try:
        folder, root, _files, _candidate = guard.load(Path(base), row['id'])
        journal = guard.read_journal(folder)
        for name in journal['changed']:
            old = journal['original_hashes'][name]
            if guard.digest(guard.safe_path(root, name)) not in (
                    old, journal['candidate_hashes'][name]):
                changed.append(name)
            if old is not None and guard.digest(
                    guard.safe_path(folder / 'backup', name)) != old:
                lost.append(name)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return [_blocker('RECORD_UNREADABLE',
                         '正式反映の記録か控えを読めません。候補のフォルダを'
                         '確かめてください')]
    found = []
    if changed:
        found.append(_blocker(
            'APPLIED_FILE_CHANGED', '反映の後に変更されたファイルがあります: '
            + _names(changed) + '。戻すと、その変更が消えます。反映する前の'
            '内容は ' + str(folder / 'backup') + ' にあります', changed))
    if lost:
        found.append(_blocker(
            'BACKUP_MISSING', '反映する前の控えが無いか、壊れています: '
            + _names(lost), lost))
    return found


class CandidateContractMixin:
    """Jobs に、候補の契約と実行直前の判定を足す。"""

    def _owner_blockers(self, job_id):
        try:
            self.grants.require_unmoved(job_id)
        except ValueError as error:
            return [_blocker('OWNER_CHANGED', str(error))]
        return []

    def _content_blockers(self, row):
        return _content_blockers(self.base, row)

    def _check_blockers(self, row):
        """隔離した環境で候補を確かめられない理由（§96）。

        設定が無効だと道具そのものが動かない。隔離がまだ未確認なのは
        理由にしない。最初に使うときに確かめる。
        """
        if row.get('status') in ACTIVE:
            return [_blocker('NOT_READY', '候補を作っている途中です')]
        found = self.blockers(row, 'candidate.read')
        if found:
            return found
        isolated = getattr(self, 'isolated', None)
        state = isolated.status() if isolated is not None else {
            'state': 'disabled'}
        if state['state'] == 'disabled':
            return [_blocker(
                'CHECK_DISABLED', '隔離した調査コマンドが無効です。使うには、'
                '利用者が「システム設定」の「共通設定」で許可します')]
        if state['state'] == 'unavailable':
            return [_blocker('CHECK_UNAVAILABLE',
                             '隔離した環境を使えません: '
                             + str(state['reason']))]
        return []

    def _test_blockers(self, row):
        """候補のテストを動かせない理由（§101）。"""
        if row.get('status') not in ('needs_review', 'failed'):
            return [_blocker('NOT_READY', '候補ができてから動かせます')]
        found = self.blockers(row, 'candidate.read')
        if found:
            return found
        if copy_removed(self.base, row['id']):
            return [_blocker('COPY_REMOVED', REMOVED_MESSAGE)]
        if not host_execution_enabled(self.config):
            return [_blocker(
                'TESTS_DISABLED', 'このPCでのテストの実行が許可されていません。'
                '必要な設定は、開発画面（/dev）の「ホスト試験実行」に出ます')]
        return []

    def blockers(self, row, operation):
        """この操作が今できない理由。空なら、候補の状態としてはできる。"""
        status = row.get('status')
        state = _state_blockers(row)
        if operation == 'task.cancel':
            return [] if status in ACTIVE else [_blocker(
                'NOT_ACTIVE', '実行中・待機中のジョブだけ中止できます')]
        if operation == 'task.retry':
            return [] if status in RETRYABLE else [_blocker(
                'NOT_FAILED', '失敗・中止・中断したジョブだけ再試行できます')]
        if operation == 'exec.inspect':
            return self._check_blockers(row)
        if operation == 'exec.test':
            return self._test_blockers(row)
        if operation in ('candidate.diff', 'candidate.read'):
            folder = _folder(self.base, row['id'])
            kept = (folder / 'changes.diff').is_file() \
                if operation == 'candidate.diff' \
                else (folder / 'candidate').is_dir() \
                and _manifest(self.base, row['id']) is not None
            return [] if kept else [_blocker(
                'CANDIDATE_MISSING', '候補がまだ無いか、残っていません')]
        if operation == 'task.reject':
            if not state and row.get('rejection'):
                return [_blocker('ALREADY_REJECTED', '却下済みです')]
            return state
        if operation == 'release.rollback':
            return self._owner_blockers(row['id']) \
                + _rollback_blockers(self.base, row)
        if operation == 'candidate.create':
            if state and state[0]['code'] == 'ALREADY_APPLIED':
                return [_blocker('ALREADY_APPLIED',
                                 '正式反映済みです。続きは、今のファイルに対する'
                                 '新しいジョブで作ってください')]
            # 指示書の変更は、継承して作り直すのが直し方なので止めない。
            return state or [b for b in self._content_blockers(row)
                             if b['code'] != 'RULES_CHANGED']
        if operation != 'release.apply':
            raise ValueError('Unknown candidate operation: %s' % (operation,))
        if state:
            return state
        found = []
        if row.get('rejection'):
            found.append(_blocker(
                'REJECTED', 'この候補は却下記録があります。継承して、'
                '修正した候補を作ってください'))
        checked = _verification(row)
        if checked['status'] == 'fail' or checked['tests'] == 'failed':
            found.append(_blocker(
                'VERIFICATION_FAILED', '検証に失敗した候補は正式反映できません。'
                '検証結果を確認し、修正した候補を作ってください'))
        return found + self._owner_blockers(row['id']) \
            + self._content_blockers(row)

    def require_possible(self, id, operation, allow=()):
        """実行の直前の判定。画面や応答に出した理由と、同じ理由で断る。

        allow には、済んでいてもエラーにしない理由（二重押しなど）を渡す。
        """
        row = self.get(id)
        found = [b for b in self.blockers(row, operation)
                 if b['code'] not in allow]
        if found:
            raise ValueError(' / '.join(b['message'] for b in found))
        return row

    def describe(self, id, entry=SCREEN):
        """状態照会の応答に、契約（contract）を足して返す。"""
        row = self.get(id)
        request, result = row.get('request') or {}, row.get('result') or {}
        manifest = _manifest(self.base, id)
        operations = []
        for operation, label, tools in OPERATIONS:
            found = self.blockers(row, operation)
            item = {'operation': operation, 'label': label,
                    'possible': not found, 'blockers': found}
            if entry != SCREEN:
                item['tools'] = list(tools.get(entry, ()))
                if not item['tools']:
                    item['place'] = PLACE
            operations.append(item)
        row['contract'] = {
            'version': VERSION, 'candidate_id': id,
            'target': 'workspace:' + str(request.get('workspace') or 'self'),
            'parent': request.get('parent_job_id'),
            'base_revision': result.get('source_revision') or (
                manifest or {}).get('source_revision') or None,
            'state': row.get('category'),
            'changes': _changes(manifest, result, self._renames(id)),
            'diff_hash': result.get('diff_hash'),
            'verification': _verification(row),
            # AIが選んだ確認の記録（§96）。試験の合否とは分けて返す。
            'checks': candidate_check.history(self, id),
            # 候補ができた後に動かしたテスト（§101）。
            'test_runs': test_evidence.history(self, id),
            'operations': operations}
        self._explain(row, entry)
        return row

    def _renames(self, id):
        # 照会用の応答はパッチを伏せてあるので、元の記録から名前だけを取る。
        try:
            patches = self.raw_request(id).get('patches')
        except (KeyError, ValueError):
            return {}
        return {name: item['from'] for name, item in patches.items()
                if isinstance(item, dict) and isinstance(item.get('from'), str)
                } if isinstance(patches, dict) else {}

    @staticmethod
    def _explain(row, entry):
        """「次の行動」を、今できることと入口に合わせる。"""
        state = {o['operation']: o for o in row['contract']['operations']}
        apply, undo = state['release.apply'], state['release.rollback']
        category = row.get('category')
        # 押せないボタンを案内しない。戻せない理由と、手で直す材料を出す。
        # 反映済みの古い候補では、後の変更で戻せないのが普通なので何も足さない。
        if category == 'recovery_required' and undo['blockers']:
            row['next_action'] = '反映を元に戻すことはできません。' + ' / '.join(
                b['message'] for b in undo['blockers'])
            return
        if category != 'awaiting_review':
            return
        if not apply['possible']:
            row['next_action'] = 'このままでは正式反映できません。' + ' / '.join(
                b['message'] for b in apply['blockers'])
        elif entry == MCP:
            row['next_action'] = (
                '差分と検証結果を確かめて、利用者に伝えてください。正式反映は、'
                '利用者が開発画面（/dev）で差分を見て承認します。直すときは、'
                'parent_job_id にこの番号を指定して新しい候補を作れます。')
