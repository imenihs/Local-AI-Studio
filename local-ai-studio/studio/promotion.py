# -*- coding: utf-8 -*-
"""候補の正式反映（Web UI承認経由）。

正式反映は人の承認のみという原則は変えない。Web UI からの承認は、
許可ネットワーク（localhost / LAN / VPN）直接アクセス、または admin
ユーザセッション（プロキシ経由含む）で、人が差分を確認して確認
ダイアログを通した場合だけ integration 側がここを呼ぶ。
MCP からは到達できない。

実処理は release_guard（ハッシュ照合・バックアップ・ジャーナル）に委ね、
ここでは差分ハッシュの一致確認と結果の整形だけを行う。
"""
import importlib.util
import json
import os
import re
import threading
from contextlib import contextmanager
from pathlib import Path

# 反映と復旧は、アプリ全体で1つずつ行う。別の候補が同じファイルを同時に
# 書くと、照合を通った後に互いの変更を消し合うため。
_WRITE_LOCK = threading.Lock()
_WRITE_WAIT_SECONDS = 60
# この処理の中で、今まさに書いている候補。記録が「途中」でも、ここに
# あれば進行中、無ければ前回落ちた残り（要復旧）と読む。
_WRITING = set()


@contextmanager
def _writing(job_id):
    if not _WRITE_LOCK.acquire(timeout=_WRITE_WAIT_SECONDS):
        raise RuntimeError('別の候補の正式反映が続いています。終わってからもう一度行ってください')
    _WRITING.add(job_id)
    try:
        yield
    finally:
        _WRITING.discard(job_id)
        _WRITE_LOCK.release()


@contextmanager
def exclusive_writes():
    """正式反映と、元に戻す操作を始めさせない。持ち主の変更で使う（§94）。"""
    if not _WRITE_LOCK.acquire(timeout=_WRITE_WAIT_SECONDS):
        raise RuntimeError('正式反映が続いています。終わってからもう一度行ってください')
    try:
        yield
    finally:
        _WRITE_LOCK.release()


def _load_guard(base):
    path = Path(base) / 'release_guard.py'
    spec = importlib.util.spec_from_file_location('localai_release_guard', path)
    if spec is None or spec.loader is None:
        raise RuntimeError('release_guard.py が見つかりません: ' + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def promotion_status(base, job_id):
    """反映の状態を promotion.json から読む。無ければ None。

    applying / rolling_back は、この処理の中で書いている最中だけ進行中と
    する。それ以外は途中で落ちた残りなので recovery_required で返す。
    """
    journal = Path(base) / '.localai-work' / str(job_id) / 'promotion.json'
    if not journal.is_file():
        return None
    try:
        data = json.loads(journal.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'status': 'unknown', 'changed': []}
    if not isinstance(data, dict):
        return {'status': 'unknown', 'changed': []}
    status = data.get('status')
    if status in ('applying', 'rolling_back') and job_id not in _WRITING:
        status = 'recovery_required'
    changed = data.get('changed')
    return {'status': status,
            'changed': changed if isinstance(changed, list) else [],
            **({'error': str(data['error'])} if data.get('error') else {}),
            **({'commit': data['commit']} if data.get('commit') else {})}


def promote_candidate(base, job_id, diff_hash):
    """差分確認済みの候補を承認して正式反映する。

    diff_hash は画面で確認した差分のハッシュで、ジョブ記録と一致する
    場合だけ進める（確認した中身と反映する中身の同一性を保つ）。
    """
    base = Path(base).resolve()
    if not isinstance(diff_hash, str) or not diff_hash:
        raise ValueError('差分ハッシュが必要です。差分を確認してから承認してください')
    existing = promotion_status(base, job_id)
    if existing and existing.get('status') == 'promoted':
        return {'promoted': True, 'already_promoted': True,
                'changed': existing.get('changed', []),
                'restart_required': True,
                'detail': 'この候補は既に正式反映済みです'}
    guard = _load_guard(base)
    result = guard.completed(base, job_id)
    if result.get('diff_hash') != diff_hash:
        raise RuntimeError('差分が確認時点から変わっています。差分を再確認してください')
    # 本体稼働中の反映を許すため停止確認は行わない。稼働中プロセスは
    # 旧コードで動き続けるので、反映後の再起動が必要な旨を返す。
    with _writing(job_id):
        guard.approve(base, job_id, confirmed=True)
        guard.promote(base, job_id, require_stopped=False)
    status = promotion_status(base, job_id) or {}
    return {'promoted': True, 'already_promoted': False,
            'changed': status.get('changed', []),
            'restart_required': True,
            'detail': '正式反映しました。稼働中プロセスは旧コードのままなので、'
                      '反映を有効にするには再起動してください'}


def rollback_candidate(base, job_id):
    """正式反映を元に戻す。途中で止まった反映の復旧にも同じ操作を使う。

    反映の後に別の変更が入ったファイルがあれば、何も書かずに止める。
    git のコミットは取り消さない（履歴を書き換える操作をここに持たない）。
    """
    base = Path(base).resolve()
    guard = _load_guard(base)
    before = promotion_status(base, job_id) or {}
    with _writing(job_id):
        guard.rollback(base, job_id, require_stopped=False)
    detail = ('元のファイルに戻しました。稼働中のStudioへ効かせるには、'
              '再起動してください')
    if before.get('commit'):
        detail += ('。コミット ' + str(before['commit'])[:12]
                   + ' は残っています。戻した内容は、未コミットの変更になります')
    return {'rolled_back': True, 'changed': before.get('changed', []),
            'restart_required': True, 'detail': detail}


def _git_bytes(root, *args, timeout=60, input_bytes=None):
    import shutil
    import subprocess
    exe = shutil.which('git')
    if not exe:
        raise RuntimeError('git executable not found')
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'LC_ALL': 'C.UTF-8'}
    result = subprocess.run([exe, '-C', str(root), '-c', 'core.quotepath=false', *args],
                            input=input_bytes,
                            capture_output=True, env=env, timeout=timeout)
    if result.returncode:
        raise RuntimeError('git ' + args[0] + ' failed: '
                           + result.stderr.decode('utf-8', 'replace')[:800])
    return result.stdout


def _git(root, *args, timeout=60):
    return _git_bytes(root, *args, timeout=timeout).decode('utf-8', 'replace')


# ls-files --debug の各エントリ: "<mode> <sha> <stage>\t<path>\0" の後に
# デバッグ行が続き、最後に flags (16進) がある。flags のうち
# assume-unchanged=0x8000 / intent-to-add=0x20000000 / skip-worktree=0x40000000。
_LS_FILES_DEBUG = re.compile(
    rb'(\d{6}) ([0-9a-f]+) (\d)\t([^\x00]*)\x00'
    rb'(?:  [^\n]*\n)*?  size: \d+\tflags: ([0-9a-f]+)\n')


def _capture_index(top, paths):
    """対象パスの index 状態 (エントリ・フラグ) を保存する。

    エントリが無いパス (未追跡・削除ステージ済み) は「無い」ことも状態の
    一部なので、復元時にエントリを消せるよう paths 全体と合わせて持つ。
    intent-to-add は ls-files -s では空blobの通常エントリに見えるため、
    flags で見分けて別枠にする (復元は add -N で行う)。
    """
    plain = _git_bytes(top, 'ls-files', '-s', '-z', '--', *paths)
    debug = _git_bytes(top, 'ls-files', '-s', '--debug', '-z', '--', *paths)
    entries = []
    intent, skip_worktree, assume_unchanged = [], [], []
    by_bytes = {os.fsencode(path): path for path in paths}
    for mode, sha, stage, raw_path, raw_flags in _LS_FILES_DEBUG.findall(debug):
        flags = int(raw_flags, 16)
        path = by_bytes.get(raw_path)
        if flags & 0x20000000:
            if path is not None:
                intent.append(path)
            continue
        entries.append(mode + b' ' + sha + b' ' + stage + b'\t' + raw_path + b'\x00')
        if path is None:
            continue
        if flags & 0x40000000:
            skip_worktree.append(path)
        if flags & 0x8000:
            assume_unchanged.append(path)
    if plain.count(b'\x00') != len(entries) + len(intent):
        # 解釈できない index 状態のまま add すると復元できない。
        # add 前に止めて、呼び出し側で反映だけを戻させる。
        raise RuntimeError('git index 状態を保存できませんでした')
    return {'entries': b''.join(entries), 'intent': intent,
            'skip_worktree': skip_worktree,
            'assume_unchanged': assume_unchanged}


def _restore_index(top, paths, saved):
    """_capture_index で保存した対象パスの index 状態に戻す。"""
    # まず対象パスのエントリを全て消し (候補のステージ内容・新規追加を除去)、
    # 保存したエントリだけを入れ直す。競合ステージ (1/2/3) もこの形で戻る。
    _git(top, 'update-index', '--force-remove', '--', *paths)
    if saved['entries']:
        _git_bytes(top, 'update-index', '-z', '--index-info',
                   input_bytes=saved['entries'])
    if saved['intent']:
        _git(top, 'add', '-N', '-f', '--', *saved['intent'])
    if saved['skip_worktree']:
        _git(top, 'update-index', '--skip-worktree', '--',
             *saved['skip_worktree'])
    if saved['assume_unchanged']:
        _git(top, 'update-index', '--assume-unchanged', '--',
             *saved['assume_unchanged'])


def _is_protected_regression_test(name):
    # 定義は studio/jobs/paths.py の is_regression_test と同一に保つ。
    # promotion から jobs パッケージを import すると循環と重い初期化を
    # 招くため、判定だけをここに置き、等価性はテストで照合する。
    from pathlib import PurePosixPath
    path = PurePosixPath(name)
    return path.name.startswith('test_') and \
        (len(path.parts) == 1 or path.parts[0] == 'tests')


def _test_profile(source):
    """保護テストの構造要約（弱体化検出用、確定設計 §52）。"""
    import ast
    tree = ast.parse(source)
    functions, classes = set(), set()
    assertions = 0
    skips = 0
    trivial = 0
    assert_stmts = []

    def visit(node, prefix=''):
        nonlocal assertions, skips, trivial
        for child in ast.iter_child_nodes(node):
            name = prefix
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + child.name
                functions.add(name)
                for deco in child.decorator_list:
                    deco_name = getattr(deco, 'attr', None) or \
                        getattr(deco, 'id', None) or \
                        getattr(getattr(deco, 'func', None), 'attr', None) or \
                        getattr(getattr(deco, 'func', None), 'id', None)
                    if deco_name in ('skip', 'skipUnless', 'skipIf',
                                     'expectedFailure'):
                        skips += 1
            elif isinstance(child, ast.ClassDef):
                name = prefix + child.name + '.'
                classes.add(prefix + child.name)
            if isinstance(child, ast.Assert):
                assertions += 1
                assert_stmts.append(ast.dump(child.test))
                if isinstance(child.test, ast.Constant) and child.test.value:
                    trivial += 1
            elif isinstance(child, ast.Call):
                func_name = getattr(child.func, 'attr', None) or \
                    getattr(child.func, 'id', None) or ''
                if func_name.startswith('assert'):
                    assertions += 1
                    args = child.args
                    if func_name in ('assertTrue', 'assert_') and args and \
                            isinstance(args[0], ast.Constant) and args[0].value:
                        trivial += 1
                    elif func_name in ('assertEqual', 'assertIs',
                                       'assertAlmostEqual') and \
                            len(args) >= 2 and \
                            ast.dump(args[0]) == ast.dump(args[1]):
                        trivial += 1
                    elif func_name == 'assertIn' and args and \
                            isinstance(args[0], ast.Constant) and \
                            args[0].value == '':
                        trivial += 1
            visit(child, name)

    visit(tree)
    return {'functions': functions, 'classes': classes,
            'assertions': assertions, 'skips': skips, 'trivial': trivial,
            'assert_stmts': assert_stmts}


def _test_weakening_reasons(old_source, new_source):
    """既存保護テスト変更が弱体化に当たる理由の一覧（空なら弱体化でない）。

    品質担保は開発側の仕組みで維持し、利用者の差分判断へ移譲しない
    （§52）。期待値リテラルの更新自体はここでは止めず、製品変更との
    混在停止で「失敗を同じ候補で隠す」経路を断つ。
    """
    try:
        old = _test_profile(old_source)
        new = _test_profile(new_source)
    except (SyntaxError, ValueError):
        return ['構文解析不能']
    reasons = []
    if old['functions'] - new['functions']:
        reasons.append('テスト関数の削除: '
                       + ', '.join(sorted(old['functions']
                                          - new['functions'])))
    if old['classes'] - new['classes']:
        reasons.append('テストクラスの削除: '
                       + ', '.join(sorted(old['classes'] - new['classes'])))
    if new['assertions'] < old['assertions']:
        reasons.append('assertion数の減少: %d→%d'
                       % (old['assertions'], new['assertions']))
    if new['skips'] > old['skips']:
        reasons.append('skip/expectedFailureの追加')
    if new['trivial'] > old['trivial']:
        reasons.append('自明に真なassertionの導入')
    remaining = list(new['assert_stmts'])
    for stmt in old['assert_stmts']:
        if stmt in remaining:
            remaining.remove(stmt)
        else:
            reasons.append('assert文の削除・変更')
            break
    return reasons


def _is_product_file(name):
    # テスト・文書以外の変更は製品変更として扱う（§52の混在判定）。
    from pathlib import PurePosixPath
    path = PurePosixPath(name)
    if path.parts and path.parts[0] == 'tests':
        return False
    if path.name.startswith('test_') and path.suffix == '.py':
        return False
    if path.suffix == '.md':
        return False
    return True


def _check_auto_promote_exit(top, root, files, candidate,
                             verification_level='', work_branch=None):
    """自動適用の出口条件（確定設計 §50・§52・§53）を反映前に確かめる。

    main・master・detached HEAD への直接コミット、既存保護テストの
    弱体化、既存保護テスト変更と製品変更の混在は事故防止の具体根拠が
    あるため止める。弱体化でないテストのみ候補と、新規テスト追加・
    未変更継承は止めない。品質判断を利用者へ移譲しない。
    """
    import hashlib
    branch = _git(top, 'branch', '--show-current').strip()
    # §53: 設定作業ブランチがある場合は一致必須。未設定時は従来の
    # main・master・detached HEAD停止のみ（main直接コミットは止まる）。
    if isinstance(work_branch, str) and work_branch.strip() and \
            branch != work_branch.strip():
        raise RuntimeError(
            '自動適用を停止しました: 現在のブランチが ' + (branch or '(detached HEAD)')
            + ' で、設定された作業ブランチ ' + work_branch.strip()
            + ' と一致しません。候補は needs_review のままです')
    if branch in ('', 'main', 'master'):
        raise RuntimeError(
            '自動適用を停止しました: 現在のブランチが '
            + (branch or '(detached HEAD)')
            + ' です。main へ直接コミットしないため、候補は '
              'needs_review のままです。作業ブランチへ切り替えてください')
    changed = {}
    for name, original_hash in files.items():
        target = candidate / name
        current_hash = (hashlib.sha256(target.read_bytes()).hexdigest()
                        if target.is_file() else None)
        if current_hash != original_hash:
            changed[name] = target
    # §53: 試験なし none の自動適用は docs 配下の .md だけに限る。
    if verification_level == 'none' and changed:
        from .full_regression import is_docs_only
        if not is_docs_only(sorted(changed)):
            raise RuntimeError(
                '自動適用を停止しました: 試験なし（verification_level=none）'
                'の自動適用は docs 配下の .md だけに限ります。変更 '
                + ', '.join(sorted(changed))
                + ' には related 以上の検証が必要です。'
                  '候補は needs_review のままです')
    changed_protected = [name for name in changed
                         if files.get(name) is not None
                         and _is_protected_regression_test(name)]
    if not changed_protected:
        return
    product = sorted(name for name in changed if _is_product_file(name))
    if product:
        raise RuntimeError(
            '自動適用を停止しました: 既存の保護対象回帰テスト '
            + ', '.join(sorted(changed_protected))
            + ' の変更と製品変更 ' + ', '.join(product)
            + ' が同一候補に混在しています。製品変更で生じた失敗を'
              '同じ候補でテストを書き換えて隠す経路を断つため、'
              'テスト変更はテストのみ候補へ分離してください')
    weakening = []
    for name in sorted(changed_protected):
        target = changed[name]
        if not target.is_file():
            weakening.append(name + ': 保護テストファイルの削除')
            continue
        original = Path(root) / name
        old_source = (original.read_bytes().decode('utf-8', 'replace')
                      if original.is_file() else '')
        new_source = target.read_bytes().decode('utf-8', 'replace')
        for reason in _test_weakening_reasons(old_source, new_source):
            weakening.append(name + ': ' + reason)
    if weakening:
        raise RuntimeError(
            '自動適用を停止しました: 既存の保護対象回帰テストの'
            '弱体化を検出しました（' + '、'.join(weakening)
            + '）。候補は needs_review のままです')




def auto_promote_candidate(base, job_id, diff_hash, goal='', verification_level='',
                           work_branch=None):
    """承認なし自動適用: 正式反映して git コミットまで行う。

    呼び出し側 (runner) が verification_level=none/related 合格と
    ローカル設定 allow_auto_promote を確認した場合だけ呼ぶ。
    コミットが条件で、失敗したら反映を戻す。戻しも失敗したら明示エラー。
    出口条件（§50・§52）に当たる候補は反映せず例外にし、needs_review に残す。
    """
    import sqlite3
    base = Path(base).resolve()
    guard = _load_guard(base)
    folder, root, files, candidate = guard.load(base, job_id)
    # 投入時にも断っているが、消す変更だけは最後の口でも人の承認を必須にする。
    if guard.load_deleted(folder, files):
        raise RuntimeError('ファイルを消す候補は自動適用しません。差分を見て承認してください')
    # 先に git リポジトリとコミット対象パスを確定する。反映後に
    # コミットできないと分かる事態を避けるための事前確認。
    top = Path(_git(root, 'rev-parse', '--show-toplevel').strip()).resolve()
    if not root.is_relative_to(top):
        raise RuntimeError('候補ルートが git リポジトリ外です: ' + str(root))
    prefix = root.relative_to(top).as_posix()
    _check_auto_promote_exit(top, root, files, candidate,
                             verification_level=verification_level,
                             work_branch=work_branch)
    result = promote_candidate(base, job_id, diff_hash)
    changed = result.get('changed', [])
    if result.get('already_promoted'):
        return {**result, 'auto_promoted': True, 'committed': False,
                'detail': '既に正式反映済みのため再コミットしません'}
    paths = [(prefix + '/' + name) if prefix != '.' else name for name in changed]
    if not paths:
        # 変更なし。パス無しの git add -A は無関係な変更まで全て
        # ステージしてしまうため、add/commit 自体を行わない。
        return {**result, 'auto_promoted': True, 'committed': False,
                'paths': [],
                'detail': '候補に変更がないためコミットしません'}
    message = (goal.strip()[:200] or '自動適用') + '\n\n' \
        + 'Job: ' + str(job_id) + '\n' \
        + 'Verification-Level: ' + (verification_level or 'unknown') + '\n' \
        + 'Via: Local AI Studio auto_promote'
    saved_index = None
    try:
        # add で上書きされる前の index 状態を保存する。コミット失敗時に
        # 候補内容がステージされたまま残らないようにするため。
        saved_index = _capture_index(top, paths)
        _git(top, 'add', '-A', '--', *paths)
        _git(top, 'commit', '-q', '-m', message, '--only', '--', *paths)
    except Exception as commit_error:
        # コミット失敗時は反映と index の両方を戻す。どちらか一方の
        # 失敗で他方を諦めず、失敗は握り潰さず全て明示する。
        restore_errors = []
        try:
            with _writing(job_id):
                guard.rollback(base, job_id, require_stopped=False)
        except Exception as rollback_error:
            restore_errors.append('rollback: ' + str(rollback_error))
        if saved_index is not None:
            try:
                _restore_index(top, paths, saved_index)
            except Exception as index_error:
                restore_errors.append('index: ' + str(index_error))
        if restore_errors:
            raise RuntimeError(
                '自動適用のコミットに失敗し、反映の取り消しにも失敗しました。'
                '手動確認が必要です。commit: ' + str(commit_error)
                + ' / ' + ' / '.join(restore_errors)) from commit_error
        raise RuntimeError('自動適用のコミットに失敗したため反映を取り消しました: '
                           + str(commit_error)) from commit_error
    try:
        head = _git(top, 'rev-parse', 'HEAD').strip()
    except Exception:
        # コミット自体は成功している。HEAD 取得失敗で反映を戻さない。
        head = ''
    journal_path = folder / 'promotion.json'
    try:
        journal = json.loads(journal_path.read_text(encoding='utf-8'))
        journal['auto_promoted'] = True
        journal['commit'] = head
        journal['verification_level'] = verification_level
        guard.write_journal(folder, journal)
    except (OSError, ValueError):
        pass
    # §53: 最終合格以降の自動適用回数を数える。記録失敗でコミット済みの
    # 反映を失敗扱いにしないが、失敗は結果に明示する。
    record_error = None
    try:
        from .full_regression import record_auto_promote
        record_auto_promote(base)
    except Exception as error:
        record_error = str(error)[:500]
    return {**result, 'auto_promoted': True, 'committed': True,
            'commit': head, 'paths': paths,
            **({'full_regression_record_error': record_error}
               if record_error else {}),
            'detail': '承認なしで正式反映し、gitコミットしました。'
                      '戻す場合はこのコミットを revert してください。'
                      '稼働中プロセスは旧コードのままなので再起動が必要です'}
