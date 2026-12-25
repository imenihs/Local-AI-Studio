"""Optional, locally opted-in test runner. A subprocess is NOT a security sandbox."""
# 候補スナップショットに対するテスト実行と、その材料作り。
# テスト実行は候補内のコードをホスト権限で動かす行為であり、
# サブプロセスはセキュリティサンドボックスではない。そのため実行は
# ローカル設定と環境変数の二重オプトインが揃った場合だけ許可し、
# 未許可時は skipped として明示する（成功と混同させない）。
import ast, asyncio, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

from .disk_space import require_free_space
from .job_work import current_work, in_thread, tracked_process
from .permission_status import effective_permission
from .test_evidence import (REPORTER, chosen_names, modules_of, read_report,
                            settle)
from agent.process_tree import (JobObjectError, normalize_limits,
                                spawn_with_tree_guard)

# 事故防止の既定上限。設定の空dict・部分指定でもここへ倒し、
# 「書いたつもりが無制限」になる経路を作らない。
_DEFAULT_EXECUTION_LIMITS = {'job_memory_mb': 4096,
                             'active_processes': 64,
                             'cpu_seconds': 900}


def execution_limits(config):
    """事故防止の資源上限。既定はメモリ4GB・64プロセス・CPU900秒。

    development.execution_limits で上書きできる。未指定・null・
    空dictは既定値、部分指定は残りを既定値で補完する。キー値の
    null・非dict・未知キー・範囲外は明示エラーにし、黙って
    無制限（normalize_limits の None）には倒さない。意図的に
    上限なしにしたい場合もこの設定経路では表現できない。
    """
    development = config.get('development') or {}
    if not isinstance(development, dict):
        raise JobObjectError('development config must be an object')
    raw = development.get('execution_limits')
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise JobObjectError('execution limits must be an object')
    if any(value is None for value in raw.values()):
        raise JobObjectError(
            'execution limit values must be integers, not null')
    return normalize_limits({**_DEFAULT_EXECUTION_LIMITS, **raw})


def _run_guarded(argv, candidate, env, timeout, output, limits):
    """資源上限付きで固定argvを実行し (state, returncode) を返す。"""
    proc, guard = spawn_with_tree_guard(
        argv, {'cwd': str(candidate), 'env': env, 'stdout': output,
               'stderr': subprocess.STDOUT}, limits=limits)
    # 抜けるときに子孫まで止め、終わった証拠をジョブへ残す（§94）。
    with tracked_process(proc, guard):
        try:
            proc.wait(timeout=max(10, min(1800, int(timeout))))
        except subprocess.TimeoutExpired:
            guard.stop(proc)
            return 'timeout', proc.returncode
        return ('pass' if proc.returncode == 0 else 'fail'), proc.returncode

# 二重ゲート: 設定フラグだけでも環境変数だけでも実行できない。
# サーバ起動時に意図して有効化した事実を、設定変更だけでは作れない形にする。
def host_execution_enabled(config):
    """Both local opt-ins: the config flag and LOCALAI_ENABLE_UNSANDBOXED_TESTS=1 at server start."""
    return effective_permission(config.get('development',{}),'allow_host_test_execution') and os.getenv('LOCALAI_ENABLE_UNSANDBOXED_TESTS')=='1'

# 自プロジェクト用: 候補内の unittest スイートを実行する。
# 環境変数は許可リスト方式で引き継ぎ、鍵類を含む変数は子へ渡さない。
# 変更ファイルに関係するテストだけを選ぶ。文書のみなら回帰は not_applicable。
# 対応が特定できないコード変更は安全側で全件 (full) にフォールバックする。
_DOC_EXTS={'.md','.rst','.txt','.csv'}
# 起動系スクリプト (.bat/.ps1/.sh) はモジュール名で辿れないため、起動・停止・
# プロセスツリー・ログ実行を扱うテストを関係テストとして選ぶ。
_SCRIPT_EXTS={'.bat','.cmd','.ps1','.sh'}
_SCRIPT_TEST_HINTS=('start.bat','stop.bat','reboot','process_tree','run_logged','start-mcp','start-studio','start-ollama')
VERIFICATION_LEVELS=('none','related','full')

# 回帰タイムアウトは範囲で分ける。全件 (full) は関係テスト数百件で
# 既に180秒近くかかるため、related と同じ180秒では完走しない。
# 既定は related=180秒 / full=1800秒。development.regression_timeouts
# {"related": 秒, "full": 秒} でローカル設定から上書きできる。
# 不正な設定は黙って既定へ戻さず明示エラーにする (設定したつもりで
# 効いていない状態を作らないため)。
DEFAULT_REGRESSION_TIMEOUTS = {'related': 180, 'full': 1800}

# 関係回帰の段階延長: app.py 等の基盤変更では関係テストが数十モジュール
# 選択され、固定180秒では完走せず timeout が頻発した。選択10件までは
# 従来値、超過1件ごとに10秒を足し、上限600秒まで延ばす (59件で上限)。
# regression_timeouts.related の明示設定は利用者の明示指定として連動
# させず固定する。full は従来どおり1800秒で連動しない。
RELATED_TIMEOUT_FREE_MODULES = 10
RELATED_TIMEOUT_PER_MODULE = 10
RELATED_TIMEOUT_CAP = 600


def regression_timeout(config, scope, timeout=None, selected_count=None):
    """実効回帰タイムアウト秒を返す。scope は 'related' か 'full'。

    timeout 引数は従来経路 (development.test_timeout_seconds、既定180)
    から渡る値で、related の基準値になる。selected_count (関係テストの
    選択モジュール数) が10件を超えたら超過分だけ段階延長し上限600秒
    とする。ただし regression_timeouts.related の明示設定がある場合は
    連動せず設定値を固定で使う。full では180秒のままでは全件が完走
    しないため、regression_timeouts.full の明示設定が無い限り既定
    1800秒を下限とする (timeout がそれより大きければそちら)。
    """
    if scope not in DEFAULT_REGRESSION_TIMEOUTS:
        raise ValueError('regression timeout scope must be related or full: ' + str(scope))
    raw = (config.get('development') or {}).get('regression_timeouts')
    configured = {}
    if raw is not None:
        if not isinstance(raw, dict) or set(raw) - set(DEFAULT_REGRESSION_TIMEOUTS):
            raise ValueError('development.regression_timeouts must be an object with related/full keys only')
        for key, value in raw.items():
            if type(value) is not int or not 10 <= value <= 1800:
                raise ValueError(f'Invalid development.regression_timeouts.{key}: integer 10..1800 required')
            configured[key] = value
    if scope in configured:
        return configured[scope]
    if timeout is not None and (type(timeout) is not int or not 10 <= timeout <= 1800):
        raise ValueError('regression timeout must be an integer 10..1800')
    if selected_count is not None and (type(selected_count) is not int or selected_count < 0):
        raise ValueError('selected_count must be a non-negative integer')
    if scope == 'full':
        return max(DEFAULT_REGRESSION_TIMEOUTS['full'], timeout or 0)
    base = timeout if timeout is not None else DEFAULT_REGRESSION_TIMEOUTS['related']
    if not selected_count:
        return base
    scaled = base + RELATED_TIMEOUT_PER_MODULE * max(
        0, selected_count - RELATED_TIMEOUT_FREE_MODULES)
    # 上限は段階延長の天井であり、基準値自体が上限超なら切り下げない。
    return min(max(base, RELATED_TIMEOUT_CAP), scaled)

def select_related_tests(candidate,changed_files,explicit=False):
    candidate=Path(candidate);changed=[str(x).replace('\\','/') for x in (changed_files or [])]
    if changed and all(Path(x).suffix.lower() in _DOC_EXTS for x in changed):
        return {'test_scope':'skipped','selected_tests':[],'selection_reason':'文書のみの変更のため回帰テストは対象外 (not_applicable、合格ではない): '+', '.join(changed)}
    tests=sorted((candidate/'tests').glob('test_*.py')) if (candidate/'tests').is_dir() else []
    # 性能: テスト本文の読込と import 解析は変更ファイル数だけ繰り返さず、
    # 選択1回につき各テスト1回だけ行って使い回す。変更32件×テスト数十件で
    # 読込・ast.parse が数百回に膨らむのを防ぐ (合成計測 3.58s→0.45s)。
    # 解析は部分文字列で当たらなかった場合にだけ必要になるため遅延させる。
    _cache={}
    def _entry(t):
        if t not in _cache:
            _cache[t]=[t.read_text(encoding='utf-8',errors='replace'),None]
        return _cache[t]
    def _imports(t):
        entry=_entry(t)
        if entry[1] is None:
            mods=[]
            try:tree=ast.parse(entry[0])
            except SyntaxError:tree=None
            if tree is not None:
                for node in ast.walk(tree):
                    if isinstance(node,ast.Import):mods.extend(a.name for a in node.names)
                    elif isinstance(node,ast.ImportFrom) and node.module:mods.append(node.module)
            entry[1]=mods
        return entry[1]
    selected={};unmapped=[]
    for name in changed:
        path=Path(name)
        if path.suffix.lower() in _DOC_EXTS:continue

        hits=[]
        if path.parent==Path('tests') and path.name.startswith('test_') and path.suffix=='.py':
            hits=[path.stem] if any(t.stem==path.stem for t in tests) else []
        else:
            module='.'.join(path.with_suffix('').parts) if path.suffix=='.py' else None
            script=path.suffix.lower() in _SCRIPT_EXTS
            # 本文一致は境界付きにする。'app' の部分一致だと append /
            # application / myapp.py 等の無関係な語まで拾い、app.py 変更で
            # ほぼ全テストが選択されて180秒に収まらなくなる。import文・
            # 文字列参照・ファイル名表記 (app.py / studio.alpha) は
            # 境界付きでも拾える。
            module_re=re.compile(r'(?<![\w.])'+re.escape(module)+r'(?!\w)') if module else None
            name_re=re.compile(r'(?<![\w.-])'+re.escape(path.name)+r'(?!\w)')
            for t in tests:
                text=_entry(t)[0]
                if t.stem=='test_'+path.stem or (module_re and module_re.search(text)) or name_re.search(text) or (script and any(h in text for h in _SCRIPT_TEST_HINTS)):
                    hits.append(t.stem)
                elif module:
                    # import 関係: from studio.x import / import studio.x.y
                    if any(m==module or m.startswith(module+'.') or module.startswith(m+'.') for m in _imports(t)):
                        hits.append(t.stem)
        if hits:
            for h in hits:selected[h]=name
        else:unmapped.append(name)
    if unmapped or not selected:
        # 呼び出し側が related を明示した場合は全件へ勝手に広げない。
        # 特定できなかった変更は理由に明記し、未実行を合格と偽らない。
        if explicit:
            return {'test_scope':'related','selected_tests':sorted(selected),'selection_reason':'related明示指定のため全件実行へ広げない。関係テストを特定できなかった変更 (未検証): '+', '.join(unmapped or changed)}
        return {'test_scope':'full','selected_tests':[],'selection_reason':'関係テストを特定できない変更があるため全件実行: '+', '.join(unmapped or changed)}
    return {'test_scope':'related','selected_tests':sorted(selected),'selection_reason':'変更ファイルに関係するテストのみ実行: '+', '.join(f'{t}←{selected[t]}' for t in sorted(selected))}

async def run_regressions(candidate,config,timeout=None,changed_files=None,full_regression=False,verification_level=None,tests=None):
    # 検証範囲は呼び出し側 (監督AI) が指定できる。none=構文のみ、
    # related=関係テストのみ、full=全件。full_regression=true は互換のため full。
    if verification_level is not None and verification_level not in VERIFICATION_LEVELS:
        raise ValueError('verification_level must be one of: '+', '.join(VERIFICATION_LEVELS))
    level='full' if full_regression else verification_level
    if level=='none':
        reason='verification_level=none 明示指定のため回帰テスト未実行 (合格ではない)。構文チェックのみ実施'
        return {'status':'not_applicable','test_count':0,'test_scope':'none','selected_tests':[],'selection_reason':reason,'verification_level':'none','detail':reason}
    selection={'test_scope':'full','selected_tests':[],'selection_reason':'全件実行 (full指定または既定の全件経路)'}
    if tests is not None:
        # AIが選んだテスト（§101）。名前だけを受け取り、候補にあるものに限る。
        names=chosen_names(candidate,tests);level='related'
        selection={'test_scope':'chosen','selected_tests':names,'selection_reason':'AIが選んだテストだけを実行'}
    elif level=='related' or (level is None and changed_files is not None):
        selection=select_related_tests(candidate,changed_files,explicit=level=='related')
        if selection['test_scope'] in ('skipped','related') and not selection['selected_tests']:
            return {'status':'not_applicable','test_count':0,**selection,'verification_level':level or 'related','detail':selection['selection_reason']}
    # 実効タイムアウトは選択範囲 (full/related) で決める。full は既定1800秒。
    effective_timeout=regression_timeout(config,'full' if selection['test_scope']=='full' else 'related',timeout,selected_count=modules_of(candidate,names) if tests is not None else len(selection['selected_tests']))
    if not host_execution_enabled(config):
        return {'status':'skipped','timeout_seconds':effective_timeout,**selection,'verification_level':level or ('related' if selection['test_scope']!='full' else 'full'),'detail':'Host execution requires explicit local opt-in; run in a disposable VM for untrusted changes.'}
    # Isolated database and config; no credentials in the copied environment.
    # 子プロセス環境は必要最小限のホワイトリスト。APIキー等が環境経由で
    # テストコード（＝候補コード）へ渡る経路を塞ぐ。
    env={k:v for k,v in os.environ.items() if k.upper() in ('PATH','SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','TEMP','TMP','LANG','LC_ALL','USERPROFILE','HOME','APPDATA','LOCALAPPDATA','SYSTEMDRIVE','HOMEDRIVE','HOMEPATH')}
    env['PYTHONIOENCODING']='utf-8';env['PYTHONUNBUFFERED']='1'
    env['PYTHONPATH']=str(Path(candidate).resolve())
    # The candidate is a source snapshot, but this process still has host user privileges.
    with tempfile.TemporaryDirectory(prefix='localai-tests-',ignore_cleanup_errors=True) as box,tempfile.TemporaryFile() as output:
        # 1件ずつの結果は、画面の出力とは別のファイルで受け取る（§101）。
        report=Path(box)/'report.jsonl'
        argv=[sys.executable,str(REPORTER),str(report)]+(['discover'] if selection['test_scope']=='full' else selection['selected_tests'] if tests is not None else ['tests.'+t for t in selection['selected_tests']])
        # 資源上限（Job Object / rlimit）付きで候補内だけ実行する。
        state,returncode=await in_thread(
            _run_guarded,argv,candidate,env,effective_timeout,output,
            execution_limits(config))
        size=output.tell();output.seek(0)
        full=output.read().decode('utf-8',errors='replace')
        # 静的テキストassert等の大きなダンプでFAIL/ERRORのテスト名が
        # 末尾切断に埋もれないよう、失敗一覧と要約を先頭へ残す。
        heads=[line for line in full.splitlines()
               if line.startswith(('FAIL: ','ERROR: '))]
        summary=[line for line in full.splitlines()
                 if line.startswith(('Ran ','FAILED','OK'))]
        prefix='\n'.join(heads+summary)
        if prefix:prefix+='\n--- log tail ---\n'
        log=(prefix+full[-(12000-len(prefix)):]) if len(full)>12000 else full
        cases=read_report(report)
    # unittest returns 0 if it found no tests: don't report that as successful verification.
    import re
    # unittest はテスト0件でも終了コード0を返すため、件数を確認する。
    # スナップショット欠落で「何も実行せず合格」になる誤判定を防ぐ下限。
    m=re.findall(r'Ran (\d+) tests? in',log)
    count=cases['run'] if cases else int(m[-1]) if m else None
    # 終了コードだけで合格にしない。失敗・スキップ・見つからないを分ける。
    state,why=settle(state,cases,tests is not None)
    floor=30 if selection['test_scope']=='full' else 1
    if state=='pass' and (count is None or count<floor):
        state='fail'
        why=f'失敗したテストは無いが、動いたテストが{count or 0}件しか無い（{floor}件以上が必要）。テストを集められていない可能性がある'
    return {'status':state,**({'detail':why} if why else {}),'cases':cases,'returncode':returncode,'timeout_seconds':effective_timeout,'execution_limits':execution_limits(config),'test_count':count,'log_tail':log,'output_truncated':size>12000,'scope':'candidate Python unittest suite; host execution explicitly enabled','verification_level':level or ('related' if selection['test_scope']!='full' else 'full'),**selection}


# 自プロジェクトのスナップショットは既知のソースだけを写す許可リスト方式。
# 実行時データ・鍵・DBは写さず、設定は安全な既定値へ差し替えて、
# テストが実設定や実サービスへ影響しないようにする。
def snapshot_self(root,candidate,config):
    """Copy only the known application sources required by the existing suite."""
    names=['app.py','local_config.py','cli.py','dev_cli.py','mcp_bridge.py','mcp_gateway.py',
           'failure_limit.py','login_code.py','ide_relay.py','oauth_server.py',
           'release_guard.py','upgrade073.py','merge_config.py','migrate_config_local.py','requirements.txt','start.bat','stop.bat','CHANGELOG.md']
    names += [p.name for p in root.glob('test_*.py') if p.is_file() and not p.is_symlink()]
    # studio 配下はサブパッケージ (jobs/ 等) を含むため再帰的に写す。
    # agent (対象PC側クライアント) も tests.test_agent が import するため
    # 同様に写す。docs はCHANGELOGアーカイブ等をテストが読むため写す。
    # __pycache__ は実行時生成物なので写さない。
    for dirname in ('studio','agent','static','tests','tools','docs'):
        path=root/dirname
        if path.is_dir() and not path.is_symlink():
            names += [p.relative_to(root).as_posix() for p in path.rglob('*') if p.is_file() and not p.is_symlink() and '__pycache__' not in p.parts and (p.suffix in ('.py','.html','.js','.css','.txt','.bat','.ps1','.sh','.md') or p.name=='MATHJAX-LICENSE')]
    for name in names:
        src=root/name
        if not src.is_file() or src.is_symlink() or not src.resolve().is_relative_to(root.resolve()):continue
        dst=candidate/name;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dst)
    # Preserve model aliases; reset test expectations to the shipped default limits.
    defaults=json.loads((root/'config.json').read_text(encoding='utf-8-sig'))
    servers=defaults.get('ollama_servers', [])
    if not isinstance(servers, list):
        raise ValueError('Invalid shipped ollama_servers')
    # 候補内configは開発機能・ホスト実行・ソース読み取りをすべて無効化する。
    # テスト中のアプリが再帰的に開発ジョブ等を起動できないようにするため。
    safe={'num_ctx':4096,'max_context':16384,'model_context_limits':{m:16384 for m in config['models']},'models':config['models'],'max_output_tokens':1024,'ide_max_output_tokens':4096,'ide_memory_tokens':700,'thinking_models':['qwen','gemma'],'profiles':{},'cloud':{'enabled':False},'development':{'enabled':False,'allow_host_test_execution':False,'allow_source_read':False},'vram_management':{'gpu_index':0,'verified_context_limits':{}},'auto_delegate':{'enabled':True}}
    safe['ollama_servers']=servers
    # 実環境の登録パスは複写しない。候補自身の組込み2資源だけを再構成する。
    safe['development']['workspaces']={'self':'.','project':'..'}
    (candidate/'config.json').write_text(json.dumps(safe,ensure_ascii=False,indent=2),encoding='utf-8')

# --- Fixed test profiles for any registered workspace -----------------------
# A profile is defined only in local config (development.test_profiles),
# keyed by workspace name then profile name:
#   "test_profiles": {"my-project": {"default": {
#       "commands": [["php", "-l", "src/Foo.php"], ["vendor/bin/phpunit"]],
#       "timeout_seconds": 300}}}
# Commands are fixed argv lists: no shell, no job-supplied command text.
# A job may only select a profile by name (or omit it to use "default").
# Execution still needs the same double local opt-in as run_regressions.

# 固定テストプロファイルの要点（上の英語コメント参照）:
# コマンドはローカル設定に固定されたargv配列のみで、ジョブ側は
# プロファイル名の選択しかできない。シェル経由の文字列実行は禁止し、
# 任意コマンド注入の経路そのものを持たない設計。
_SHELLS = {'sh', 'bash', 'zsh', 'fish', 'cmd', 'cmd.exe', 'powershell',
           'powershell.exe', 'pwsh', 'pwsh.exe'}


# プロファイル実行用も同じ環境ホワイトリストを使う。候補をPYTHONPATHに
# 置くのは、実ソースではなく候補側のモジュールを検証対象にするため。
def _clean_env(candidate):
    env = {k: v for k, v in os.environ.items() if k.upper() in
           ('PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'TEMP', 'TMP',
            'LANG', 'LC_ALL', 'USERPROFILE', 'HOME', 'APPDATA', 'LOCALAPPDATA',
            'SYSTEMDRIVE', 'HOMEDRIVE', 'HOMEPATH')}
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONPATH'] = str(Path(candidate).resolve())
    return env


# プロファイル定義の検証。コマンド数・引数長・改行混入を制限し、
# シェル解釈器と絶対パス・親参照の実行ファイルを拒否する。
# 設定ミスは実行時ではなく解決時点でエラーとして表面化させる。
def _validate_profile(workspace, name, profile):
    if not isinstance(profile, dict) or set(profile) - {'commands', 'timeout_seconds'}:
        raise ValueError(f'Invalid test profile {workspace}/{name}')
    commands = profile.get('commands')
    if not isinstance(commands, list) or not 1 <= len(commands) <= 10:
        raise ValueError(f'Test profile {workspace}/{name} needs 1-10 fixed commands')
    for argv in commands:
        if (not isinstance(argv, list) or not 1 <= len(argv) <= 20
                or any(not isinstance(a, str) or not a or len(a) > 500
                       or '\x00' in a or '\n' in a for a in argv)):
            raise ValueError(f'Invalid command in test profile {workspace}/{name}: argv list required')
        exe = argv[0].replace('\\', '/')
        if Path(exe).name.lower() in _SHELLS:
            raise ValueError(f'Shell interpreters are not allowed in test profile {workspace}/{name}')
        if exe.startswith('/') or ':' in exe.split('/')[0] or '..' in Path(exe).parts:
            raise ValueError(f'Executable must be a plain name or candidate-relative path in test profile {workspace}/{name}')
    timeout = profile.get('timeout_seconds', 180)
    if type(timeout) != int or not 10 <= timeout <= 1800:
        raise ValueError(f'Invalid timeout_seconds in test profile {workspace}/{name}')
    return {'workspace': workspace, 'name': name,
            'commands': [list(c) for c in commands], 'timeout_seconds': timeout}


# 名指しされたプロファイルが無ければエラー（黙って省略しない）。
# 省略時は default があればそれを使い、無ければ None＝テスト未設定として
# 呼び出し側が「構文確認のみ」と明示できる形で返す。
def resolve_test_profile(config, workspace, name=None):
    """Return the validated profile dict, or None when none applies.

    An explicitly named profile that does not exist is an error, never a
    silent skip. Omitting the name selects the workspace's "default"
    profile when one is configured.
    """
    profiles = config.get('development', {}).get('test_profiles', {})
    if not isinstance(profiles, dict):
        raise ValueError('development.test_profiles must be an object')
    workspace_profiles = profiles.get(workspace, {})
    if not isinstance(workspace_profiles, dict):
        raise ValueError(f'development.test_profiles.{workspace} must be an object')
    if name is None:
        if 'default' not in workspace_profiles:
            return None
        name = 'default'
    if name not in workspace_profiles:
        raise ValueError(f'Test profile not configured locally: {workspace}/{name}')
    return _validate_profile(workspace, name, workspace_profiles[name])


# ヘルス表示用に名前一覧だけを返す。コマンド内容そのものは外部へ出さない。
def test_profile_names(config):
    profiles = config.get('development', {}).get('test_profiles', {})
    if not isinstance(profiles, dict):
        return {}
    return {ws: sorted(names) for ws, names in profiles.items()
            if isinstance(names, dict)}


# 固定argvを1件実行する。候補相対パスの実行ファイルは候補配下に
# 実在する場合のみ許可し、候補外のバイナリ実行を防ぐ。
# 起動失敗・タイムアウト・非0終了は区別して報告し、合格に丸めない。
async def _run_argv(argv, candidate, env, timeout, config=None):
    """Run one fixed argv in the candidate; return (state, returncode, log)."""
    exe = argv[0].replace('\\', '/')
    if '/' in exe:
        resolved = (Path(candidate) / exe).resolve()
        if not resolved.is_relative_to(Path(candidate).resolve()) or not resolved.is_file():
            return 'error', None, f'Executable not found in candidate: {argv[0]}'
        argv = [str(resolved), *argv[1:]]
    with tempfile.TemporaryFile() as output:
        try:
            state, returncode = await in_thread(
                _run_guarded, argv, candidate, env, timeout, output,
                execution_limits(config or {}))
        except OSError as e:
            return 'error', None, f'Could not start {argv[0]}: {e}'
        size = output.tell()
        output.seek(max(0, size - 12000))
        log = output.read().decode('utf-8', errors='replace')
    return state, returncode, log


# プロファイルのコマンド列を順に実行し、最初に失敗した時点で止める。
# 全体予算（deadline）を共有し、件数が多くても総時間が際限なく伸びない。
# 二重オプトインが無ければ skipped を返し、未実行を合格と偽らない。
async def run_test_profile(candidate, config, profile, timeout=None):
    """Run a locally configured fixed command list inside the candidate."""
    if not host_execution_enabled(config):
        return {'status': 'skipped', 'profile': profile['name'],
                'detail': 'Test profile configured but host execution requires explicit local opt-in '
                          '(development.allow_host_test_execution and LOCALAI_ENABLE_UNSANDBOXED_TESTS=1).'}
    import time as _time
    budget = max(10, min(1800, int(timeout or profile['timeout_seconds'])))
    deadline = _time.monotonic() + budget
    env = _clean_env(candidate)
    results = []
    overall = 'pass'
    for argv in profile['commands']:
        remaining = deadline - _time.monotonic()
        if remaining <= 0:
            results.append({'argv': argv, 'status': 'timeout', 'returncode': None, 'log_tail': ''})
            overall = 'timeout'
            break
        state, returncode, log = await _run_argv(argv, candidate, env, remaining, config=config)
        results.append({'argv': argv, 'status': state, 'returncode': returncode,
                        'log_tail': log[-4000:]})
        if state != 'pass':
            overall = state
            break
    # 決めたコマンドの終了コードだけで判定する。何件動いたかは分からない。
    counted = {'detail': '固定プロファイルは終了コードで判定。'
                         'テストの件数は数えていない'} \
        if overall == 'pass' else {}
    return {'status': overall, 'profile': profile['name'], **counted,
            'workspace': profile['workspace'], 'commands': results,
            'log_tail': results[-1]['log_tail'] if results else '',
            'scope': 'fixed test profile commands in candidate snapshot; host execution explicitly enabled'}


# 外部ワークスペースのスナップショット拒否リスト。VCS・依存物・秘密・
# アップロード等のディレクトリと、鍵・証明書・DB系の拡張子を除外する。
_SNAPSHOT_DENY_DIRS = {'.git', '.localai-work', '.venv', 'venv', '__pycache__',
                       'node_modules', 'secrets', 'credentials', 'uploads',
                       'attachments', 'ollama', 'runtime', 'backup'}
_SNAPSHOT_DENY_SUFFIXES = ('.pem', '.key', '.pfx', '.p12', '.sqlite3',
                           '.sqlite3-wal', '.sqlite3-shm', '.sqlite3-journal')
import re as _re
_SNAPSHOT_SECRET_NAME = _re.compile(
    r'(secret|credential|api[-_]?key|password|token|^config[.-]|^\.env)', _re.I)


# 対象プロジェクトを候補へ写す。秘密らしい名前・DB・リンクは写さない。
# ファイルの数では断らず、ディスクの空きが足りるかで決める（自律作業設計 §5.1）。
# 足りないときは部分コピーで誤魔化さず、書き始める前に断る。
# 不完全なスナップショットでのテスト結果は、合否どちらも信頼できないため。
def snapshot_workspace(root, candidate, max_file_bytes=5_000_000):
    """Copy a target project so its fixed tests can run on the candidate.
    Secret-looking files, databases, VCS data and symlinks are never copied."""
    root = Path(root).resolve()
    candidate = Path(candidate)
    work = current_work()
    found, large = [], []
    skipped = total = 0
    for dirname, dirs, files in os.walk(root, followlinks=False):
        if work is not None:
            work.check_running()
        dirs[:] = sorted(d for d in dirs
                         if d.lower() not in _SNAPSHOT_DENY_DIRS
                         and not (Path(dirname) / d).is_symlink())
        for name in sorted(files):
            src = Path(dirname) / name
            relative = src.relative_to(root)
            if (src.is_symlink() or name.lower() in ('api-key.txt', 'config.json',
                                                     'config.local.json', 'chats.sqlite3')
                    or name.lower().endswith(_SNAPSHOT_DENY_SUFFIXES)
                    or any(_SNAPSHOT_SECRET_NAME.search(part) for part in relative.parts)):
                skipped += 1
                continue
            try:
                size = src.stat().st_size
            except OSError:
                skipped += 1
                continue
            if size > max_file_bytes:
                skipped += 1
                large.append(relative.as_posix())
                continue
            found.append((src, relative))
            total += size
    require_free_space(candidate, total, '対象プロジェクトの写し')
    for src, relative in found:
        # 大きい対象では長くかかる。ジョブが止まったら、続きを写さない。
        if work is not None:
            work.check_running()
        dst = candidate / relative
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    # 大きくて写さなかったものは、テストの失敗の原因になり得るので名前を残す。
    return {'files': len(found), 'bytes': total, 'skipped': skipped,
            'too_large': large[:10], 'too_large_count': len(large)}
