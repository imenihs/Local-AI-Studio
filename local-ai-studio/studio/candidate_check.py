# -*- coding: utf-8 -*-
"""AIが自分で選んだ、候補の確認（実行能力設計 §96、設計ID C-02・AK-01・H-02）。

隔離したコマンド（isolated_exec.py）へ渡す写しに、候補の変更を重ねる。

- 土台は今のソースで、変わるファイルだけを候補の中身に替える。正式反映した
  後と同じ姿になる。候補のフォルダは、ジョブによって入っているファイルが
  違うので、そのままでは使わない。
- 重ねる中身は、渡す直前に記録のハッシュと照合する。確かめたものと、
  承認する差分が別物にならないようにするため。
- 結果は候補の記録に残すだけで、固定テストの合否にはしない。どの命令で
  何が確かめられるかは、AIが決めたことだから。
"""
import hashlib
import json
import logging
import re
from pathlib import Path

from .remote_ops.masking import mask_secrets

LOG = logging.getLogger('uvicorn.error')
EVENT = 'candidate_check'
MAX_COMMAND = 300   # 記録と画面に出す命令の長さ
SHOWN = 10
CHANGED = ('検証した後に、候補の中身が変わっています。新しいジョブで'
           '作り直してください: ')


def _read(path):
    return path.read_bytes() if path.is_file() else None


def workspace_of(jobs, candidate_id):
    """候補の対象。登録名が無い古い記録は、投入時の既定と同じに読む。"""
    try:
        request = jobs.raw_request(candidate_id)
    except KeyError:
        raise ValueError('Unknown job') from None
    return request.get('workspace') or 'self'


def load(jobs, candidate_id, workspace, root):
    """候補で変わるファイルの中身と、結果に付ける説明を返す。

    戻り値は (重ねる中身, 読ませない名前, 説明)。中身が None の名前は、
    候補で消えるファイル。
    """
    # jobs は候補の契約を通してこのファイルを読むので、使うときに読み込む。
    from .jobs.paths import (ACTIVE, MAX_FILE, JobInProgress, digest,
                             safe_name, source_path)
    if not isinstance(candidate_id, str) or not candidate_id:
        raise ValueError('candidate_id はジョブの番号で指定してください')
    if workspace_of(jobs, candidate_id) != workspace:
        raise ValueError('candidate_id の候補は、別の workspace のものです。'
                         'workspace を省略してください')
    row = jobs.get(candidate_id)
    if row.get('status') in ACTIVE:
        raise JobInProgress(candidate_id, row['status'])
    folder = Path(jobs.base) / '.localai-work' / candidate_id
    try:
        manifest = json.loads(
            (folder / 'manifest.json').read_text(encoding='utf-8'))
        before = dict(manifest['files'])
        same_root = Path(manifest['root']).resolve() == Path(root).resolve()
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError('候補がまだ無いか、残っていません') from None
    if not same_root:
        raise ValueError('候補の作成後に、workspace の場所が変わりました。'
                         '新しいジョブで作り直してください')
    result = row.get('result') or {}
    after = result.get('candidate_hashes')
    known = isinstance(after, dict)     # 途中で失敗した候補には無い
    deleted = set(manifest.get('deleted') or ())
    content, hidden, moved = {}, [], []
    for name, old in sorted(before.items()):
        try:
            data = _read(source_path(folder / 'candidate', safe_name(name)))
            live = _read(source_path(Path(root), name))
        except OSError as error:
            raise ValueError('候補を読めません: %s' % error) from None
        new = None if data is None else digest(data)
        if known and new != after.get(name):
            raise ValueError(CHANGED + name)
        if (None if live is None else digest(live)) != old:
            moved.append(name)
        if new == old:
            continue
        if data is None and not known and name not in deleted:
            continue    # 作る前に失敗したファイル。消したのではない
        if data is not None and len(data) > MAX_FILE:
            hidden.append(name)
        content[name] = data
    if not content:
        raise ValueError('この候補には、変わるファイルがありません')
    info = {'id': candidate_id, 'diff_hash': result.get('diff_hash'),
            'verified_content': known, 'changed_files': sorted(content)}
    if moved:
        info['source_changed'] = moved
    return content, hidden, info


def altered(row, candidate):
    """検証した後に中身が変わったファイル。途中で失敗した候補は確かめられない。"""
    from .jobs.paths import digest, safe_name, source_path
    after = (row.get('result') or {}).get('candidate_hashes')
    found = []
    for name, known in sorted((after if isinstance(after, dict)
                               else {}).items()):
        data = _read(source_path(candidate, safe_name(name)))
        if (None if data is None else digest(data)) != known:
            found.append(name)
    return found


def _unnamed(info, command):
    """変わるファイルの名前が、命令に1つも出てこないか。

    全体を調べる命令（compileall など）でも真になる。だから止めずに、
    事実だけを添える。実モデルは、直したコードを命令に書き写して試し、
    候補を確かめたと答えることがあった。
    """
    # 語の区切りで見る。prices という変数を、price.py と取り違えない。
    return not any(
        re.search(r'(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])'
                  % re.escape(Path(name).stem), command)
        for name in info['changed_files'])


def notes(info, command):
    """結果の先頭に置く注意。読み違えると、確認の意味が変わるものだけ。"""
    found = []
    if info['left_out']:
        found.append('候補で変わるファイルのうち、写しに入っていないものが'
                     'ある: ' + ', '.join(info['left_out'][:5]))
    if _unnamed(info, command):
        found.append('命令に、候補で変わるファイルの名前が出てこない（'
                     + ', '.join(info['changed_files'][:5]) + '）。その中身を'
                     '動かしていなければ、候補を確かめたことにはならない')
    if not info['verified_content']:
        found.append('途中で失敗した候補なので、変更がそろっていないことが'
                     'ある')
    if info.get('source_changed'):
        found.append('候補の作成後に元のファイルが変わったため、このままでは'
                     '正式反映できない: '
                     + ', '.join(info['source_changed'][:5]))
    return found


def record(jobs, info, command, value):
    """候補の記録に、何を動かしてどう終わったかを残す。"""
    store = getattr(jobs, 'events_store', None)
    if store is None:
        return False
    shown = mask_secrets(store.clean(' '.join(command.split())))
    try:
        store.add(info['id'], EVENT, status=value['status'],
                  exit_code=value.get('exit_code'),
                  command=shown[:MAX_COMMAND],
                  command_sha256=hashlib.sha256(
                      command.encode('utf-8')).hexdigest(),
                  elapsed=value.get('elapsed_seconds'),
                  diff_hash=info['diff_hash'],
                  source_sha256=value['source']['sha256'])
    except Exception as error:
        LOG.warning('候補 %s の確認を記録できません: %s: %s', info['id'],
                    type(error).__name__, error)
        return False    # 残せなかったことは、結果でも伝える
    return True


def history(jobs, candidate_id):
    """契約に付ける、新しい順の確認の記録。

    読めないときは None を返す。候補の状態の照会は止めず、「まだ確かめて
    いない」（空の一覧）とも区別する。
    """
    try:
        rows = jobs.events_store.recent(candidate_id, EVENT, SHOWN)
    except Exception as error:
        LOG.warning('候補 %s の確認の記録を読めません: %s: %s', candidate_id,
                    type(error).__name__, error)
        return None
    return [{key: row.get(key) for key in (
        'at', 'command', 'status', 'exit_code', 'diff_hash',
        'source_sha256')} for row in rows]
