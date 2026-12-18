# 委任セッション（設計ID T第1段階）。文脈manifest・期限予算・訂正ループ・
# 却下理由・結果エンベロープを、意味判断を代行せずに記録・強制する層。
# 決定的処理は形式検証・安全境界・資源管理・状態記録に限る。
"""Delegation session records, context manifest, budget and correction helpers."""
import hashlib, json, os, re, time, uuid
from pathlib import Path

# 予算クラス（秒）。役割固定deadlineの廃止に伴う初期値で、実測で見直す。
BUDGET_CLASSES = {'quick': 120, 'standard': 300, 'deep': 600}
BUDGET_MAX_SECONDS = 600
CORRECTION_MAX = 3
FETCH_MAX = 5
EXTENSION_RATIO = 0.5
SESSION_KEEP = 200

# セッション状態。予算切れ・無応答・資源待ち・形式エラーを混同しない。
STATUSES = ('complete', 'partial', 'budget_exceeded', 'model_idle',
            'waiting_resource', 'format_error', 'cancelled', 'failed')

# 意味判断代行の棚卸し表（T-10）。delegate経路のみ。第2段階はチャット経路。
MEANING_JUDGMENT_INVENTORY = [
    {'place': 'integration.specialist 役割固定deadline',
     'behaviour': 'planning90/test_design120/review120/design180/code360秒で一括取消',
     'class': '撤去', 'action': '予算クラス quick/standard/deep と呼び出し側指定へ置換（T-04）'},
    {'place': 'integration.specialist files本文未供給',
     'behaviour': 'filesは指示書探索用で本文がモデルへ渡らない',
     'class': '置換', 'action': '文脈manifest付きで本文供給、切り捨て明示（T-03）'},
    {'place': 'integration.with_web_sources 6000字切り捨て',
     'behaviour': 'URL取得本文を黙ってfit_textで切る',
     'class': '置換', 'action': '切り捨てをmanifestと結果に明示する'},
    {'place': 'engine.ask_specialist 役割固定thinking/予算',
     'behaviour': '役割でthinking既定と生成予算を固定',
     'class': '置換', 'action': '既定値化し purpose/model/thinking で上書き可能に（T-07）'},
    {'place': 'context.plan temperature固定',
     'behaviour': 'temperature=0.2固定',
     'class': '置換', 'action': 'Policy.temperatureで呼び出し側指定可能、既定0.2維持'},
    {'place': 'delegation.parse_object/apply_edits',
     'behaviour': 'JSON厳密解析・編集アンカー一致・件数上限で即却下',
     'class': '置換', 'action': '形式検証は残し、失敗は訂正ループへ差し戻す（T-05）'},
    {'place': 'instruction_conflicts 正規表現矛盾検出',
     'behaviour': '指示書間の明示的矛盾を機械検出して停止',
     'class': '残す', 'action': '安全境界（設計ID K）として維持。意味的矛盾へ拡張しない'},
    {'place': 'classify_delegate_failure キーワード分類',
     'behaviour': '例外文言から失敗原因を分類',
     'class': '残す', 'action': '状態記録のための分類。結論の妥当性判定ではない'},
    {'place': 'prompt長24000字上限',
     'behaviour': '依頼文の長さで拒否',
     'class': '残す', 'action': '資源管理。文脈供給分はmanifest予算で別管理'},
]


def resolve_budget(budget_class=None, budget_seconds=None):
    """予算クラス／秒指定を検証して秒数を返す。未知クラスは明示エラー。"""
    if budget_seconds is not None:
        if type(budget_seconds) is not int or not 5 <= budget_seconds <= BUDGET_MAX_SECONDS:
            raise ValueError(
                f'budget_seconds must be an integer 5-{BUDGET_MAX_SECONDS}')
        return budget_seconds, budget_class or 'custom'
    name = budget_class or 'standard'
    if name not in BUDGET_CLASSES:
        raise ValueError('Unknown budget_class: ' + repr(name)
                         + ' (allowed: ' + ','.join(BUDGET_CLASSES) + ')')
    return BUDGET_CLASSES[name], name


def sha256_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def build_file_context(reader, files, char_budget):
    """files本文を供給し、切り捨て・除外をmanifestへ明示する。

    reader(path) は {'text','total_lines',...} を返すか例外を投げる。
    黙った切り捨てはしない。切れた分は取得方法を明記する。
    """
    manifest = []
    sections = []
    remaining = max(0, int(char_budget))
    for path in files or []:
        try:
            got = reader(path)
            text = got['text']
        except Exception as e:
            manifest.append({'path': path, 'supplied': False,
                             'reason': 'unreadable: ' + str(e)[:200],
                             'how_to_get': 'パスと範囲を確認して再指定する'})
            continue
        digest = sha256_text(text)
        entry = {'path': path, 'supplied': True, 'sha256': digest,
                 'chars_total': len(text),
                 'total_lines': got.get('total_lines')}
        if len(text) <= remaining:
            entry.update({'chars_supplied': len(text), 'truncated': False})
            sections.append(f'--- {path} (sha256:{digest[:12]}) ---\n{text}')
            remaining -= len(text)
        elif remaining > 0:
            entry.update({'chars_supplied': remaining, 'truncated': True,
                          'reason': '文脈予算のため先頭のみ供給',
                          'how_to_get': '追加取得要求で範囲を指定する'})
            sections.append(
                f'--- {path} (sha256:{digest[:12]}, 先頭{remaining}字のみ) ---\n'
                + text[:remaining]
                + '\n（以下切り捨て。必要なら追加取得要求で範囲を指定すること）')
            remaining = 0
        else:
            entry.update({'supplied': False, 'chars_supplied': 0,
                          'truncated': True,
                          'reason': '文脈予算超過のため未供給',
                          'how_to_get': '追加取得要求で範囲を指定する'})
        manifest.append(entry)
    return manifest, '\n\n'.join(sections)


_FETCH_RE = re.compile(r'\{\s*"fetch_requests"\s*:\s*\[.*?\]\s*\}', re.S)
_EVIDENCE_RE = re.compile(r'\[根拠:\s*([^\]]+)\]')


def parse_fetch_requests(answer):
    """モデル出力から構造化追加取得要求を取り出す。無ければ空リスト。"""
    if not isinstance(answer, str):
        return []
    m = _FETCH_RE.search(answer)
    if not m:
        return []
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return []
    reqs = obj.get('fetch_requests')
    if not isinstance(reqs, list):
        return []
    out = []
    for r in reqs[:10]:
        if isinstance(r, dict) and isinstance(r.get('path'), str):
            out.append({'path': r['path'],
                        'start': r.get('start'), 'end': r.get('end'),
                        'reason': str(r.get('reason', ''))[:200]})
    return out


def evidence_refs(answer):
    """回答中の [根拠: path] 参照を列挙する。妥当性は判定しない。"""
    if not isinstance(answer, str):
        return []
    return [m.strip() for m in _EVIDENCE_RE.findall(answer)]


def validate_answer(answer, output_format, manifest_paths):
    """形式検証。失敗は (error, detail) を返し、訂正ループの材料にする。

    散文成果物にJSONを必須にしない。根拠参照はmanifest実在だけを見る。
    """
    if output_format == 'json':
        text = answer.strip()
        if text.startswith('```') and text.endswith('```') and '\n' in text:
            text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as e:
            return (f'JSON解析失敗: {e.msg} (位置 {e.pos})',
                    'JSONオブジェクトだけを返すこと')
        if not isinstance(obj, dict):
            return ('JSONオブジェクトではない', 'オブジェクト形式で返すこと')
    refs = evidence_refs(answer)
    unknown = [r for r in refs
               if r.split(':')[0].strip() not in manifest_paths]
    if unknown:
        allowed = ', '.join(sorted(manifest_paths)) or '（引用可能なファイルなし。根拠参照を付けないこと）'
        return ('根拠参照が文脈manifestに存在しない: ' + ', '.join(unknown),
                '引用できるのは次のパスだけ: ' + allowed
                + '。それ以外は [根拠: path] を付けないこと')
    return None


class SessionStore:
    """委任セッションの永続記録。runtime配下JSON、直近SESSION_KEEP件。"""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, sessions):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(sessions[-SESSION_KEEP:],
                                  ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, self.path)

    def create(self, record):
        record = dict(record)
        record.setdefault('session_id', uuid.uuid4().hex[:16])
        record.setdefault('created_at', time.time())
        record.setdefault('attempts', [])
        record.setdefault('rejections', [])
        sessions = self._load()
        sessions.append(record)
        self._save(sessions)
        return record

    def get(self, session_id):
        for s in self._load():
            if s.get('session_id') == session_id:
                return s
        return None

    def update(self, session_id, **fields):
        sessions = self._load()
        for s in sessions:
            if s.get('session_id') == session_id:
                s.update(fields)
                s['updated_at'] = time.time()
                self._save(sessions)
                return s
        return None

    def add_rejection(self, session_id, category, text):
        s = self.get(session_id)
        if s is None:
            return None
        s.setdefault('rejections', []).append(
            {'category': category, 'text': text, 'at': time.time()})
        return self.update(session_id, rejections=s['rejections'],
                           status='rejected')
