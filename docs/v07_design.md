# Local AI Studio v0.7 機能設計書

## 概要
v0.6.1 から v0.7 への機能追加：
- **専門モデルへの自動委任**：質問内容に応じて適切な専門モデルを自動選択・委任
- **自動検証**：生成されたコードや設計の自動検証（静的解析、テスト生成）
- **VRAM 実測管理**：GPU メモリ使用量の動的測定と最適化

## 現在のアーキテクチャ

### 主要コンポーネント
1. `app.py` - FastAPI アプリケーション
2. `cli.py` - CLI インターフェース
3. `config.json` - モデル設定
4. SQLite データベース（chats.sqlite3）

### 現在の推論フロー
```
policy_for() → infer() → 回答生成
```

## v0.7 機能設計

### 1. 専門モデルへの自動委任

#### 設計目標
- ユーザーの質問内容から最適な専門モデルを自動選択
- モデルごとの得意分野定義（コード、設計、レビュー、ドキュメントなど）
- 自動委任と手動指定の両方に対応

#### 実装方針
```python
class ModelRouter:
    """専門モデルへの自動委任ルーティング"""
    
    def __init__(self, config):
        self.model_capabilities = {
            'qwen': {'code', 'design', 'review', 'general'},
            'gemma': {'general', 'text'},
            'mellum': {'code', 'java', 'cpp', 'csharp'}
        }
    
    def select_best_model(self, user_query: str) -> str:
        """質問内容から最適なモデルを選択"""
        # 質問のトピック分類
        topic = self.classify_topic(user_query)
        
        # モデル能力とのマッチング
        best_model = None
        for model_name, capabilities in self.model_capabilities.items():
            if topic in capabilities:
                best_model = model_name
                break
        
        return best_model or 'qwen'  # デフォルト
    
    def classify_topic(self, query: str) -> str:
        """質問のトピック分類"""
        keywords = {
            'code': ['def', 'class', 'function', 'import', 'package'],
            'design': ['diagram', 'architecture', 'flowchart', 'uml'],
            'review': ['bug', 'issue', 'fix', 'optimize', 'refactor'],
            'general': []
        }
        
        # キーワードマッチングや NLP 分類を実装
        pass
```

#### データベース拡張
```sql
-- モデル能力テーブル
CREATE TABLE IF NOT EXISTS model_capabilities (
    model_name TEXT PRIMARY KEY,
    capabilities TEXT,  -- JSON 配列: ["code", "design", ...]
    description TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ユーザーのモデル選好設定
CREATE TABLE IF NOT EXISTS user_model_preferences (
    user_id TEXT,  -- 単一ユーザーなので固定値または省略
    model_priority TEXT,  -- JSON 配列: ["qwen", "mellum", ...]
    auto_delegate BOOLEAN DEFAULT TRUE,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
```

### 2. 自動検証機能

#### 設計目標
- コード生成後の自動テスト生成
- 静的解析によるバグ検出
- 設計ドキュメントの自動チェック

#### 実装方針
```python
class AutoVerifier:
    """自動検証コンポーネント"""
    
    def __init__(self, config):
        self.verification_tools = {
            'code': ['pylint', 'mypy', 'flake8'],
            'design': ['diagram-validator'],
            'docs': ['markdown-lint']
        }
    
    async def verify_code(self, code: str) -> dict:
        """コードの自動検証"""
        # 1. 静的解析実行
        static_analysis = await self.run_static_analysis(code)
        
        # 2. テスト生成と実行
        tests = await self.generate_tests(code)
        test_results = await self.run_tests(tests)
        
        # 3. レポート生成
        report = {
            'status': 'pass' if not static_analysis.errors else 'fail',
            'issues': static_analysis.issues,
            'tests_generated': len(tests),
            'test_results': test_results
        }
        
        return report
    
    async def generate_tests(self, code: str) -> list:
        """テストコードの自動生成"""
        # 既存のテストフレームワーク（unittest、pytest）を使用
        pass
```

#### データベース拡張
```sql
-- 検証結果履歴
CREATE TABLE IF NOT EXISTS verification_results (
    id INTEGER PRIMARY KEY,
    chat_id TEXT,
    content_type TEXT,  -- 'code', 'design', 'docs'
    verification_type TEXT,  -- 'static_analysis', 'test_generation', ...
    status TEXT,  -- 'pass', 'fail', 'pending'
    issues TEXT,  -- JSON 配列
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- インデックス
CREATE INDEX IF NOT EXISTS idx_verification_chat_id ON verification_results(chat_id);
```

### 3. VRAM 実測管理

#### 設計目標
- GPU メモリ使用量の動的測定
- モデルごとの VRAM 最適化
- CPU オフロードの自動制御

#### 実装方針
```python
class VRAMManager:
    """VRAM 管理コンポーネント"""
    
    def __init__(self, config):
        self.gpu_device = 0  # NVIDIA GPU
        self.ollama_url = config.get('ollama_url', 'http://127.0.0.1:11434')
    
    async def measure_vram(self, model_name: str) -> dict:
        """モデルの VRAM 使用量測定"""
        # Ollama API を使用してモデル情報取得
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f'{self.ollama_url}/api/tags',
                    timeout=5
                )
                models_info = response.json().get('models', [])
                
                for model in models_info:
                    if model['name'] == model_name:
                        return {
                            'model': model_name,
                            'size_mb': model.get('size', 0),
                            'estimated_vram_mb': self.estimate_vram(model['size']),
                            'cpu_offload_layers': self.detect_cpu_offload()
                        }
        except Exception as e:
            print(f"VRAM 測定エラー：{e}")
        
        return None
    
    def estimate_vram(self, model_size_bytes: int) -> int:
        """モデルサイズから推定 VRAM 使用量計算"""
        # モデルサイズ + コンテキストオーバーヘッド
        base_vram = model_size_bytes / (1024 * 1024)  # MB
        context_overhead = 512 * 4  # 4096 トークン × 4 バイト/トークン
        return int(base_vram + context_overhead)
    
    async def optimize_model_loading(self, model_name: str, max_vram_mb: int) -> dict:
        """VRAM 制約下でのモデル最適化"""
        # 1. モデル情報取得
        vram_info = await self.measure_vram(model_name)
        
        if not vram_info:
            return {'error': 'Model not found'}
        
        # 2. CPU オフロード層の自動調整
        current_vram = vram_info['estimated_vram_mb']
        if current_vram > max_vram_mb:
            # VRAM 超過の場合、CPU オフロードを適用
            return await self.apply_cpu_offload(model_name)
        
        return vram_info
    
    async def apply_cpu_offload(self, model_name: str) -> dict:
        """CPU オフロードの適用"""
        try:
            # Ollama API を使用してモデル設定変更
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f'{self.ollama_url}/api/pull',  # または既存モデルのリロード
                    json={'name': model_name, 'stream': False}
                )
            
            return {
                'model': model_name,
                'cpu_offload': True,
                'estimated_vram_mb': self.estimate_cpu_offloaded_vram(model_name)
            }
        except Exception as e:
            return {'error': str(e)}
```

#### データベース拡張
```sql
-- VRAM 測定履歴
CREATE TABLE IF NOT EXISTS vram_measurements (
    id INTEGER PRIMARY KEY,
    model_name TEXT,
    measured_at TEXT DEFAULT CURRENT_TIMESTAMP,
    size_mb REAL,
    estimated_vram_mb REAL,
    cpu_offload BOOLEAN DEFAULT FALSE,
    actual_vram_mb REAL  -- 実際の使用量（測定可能なら）
);

-- インデックス
CREATE INDEX IF NOT EXISTS idx_vram_model ON vram_measurements(model_name);
```

## アーキテクチャ変更点

### app.py の拡張

#### 新しいクラス追加
1. `ModelRouter` - 専門モデルへの自動委任
2. `AutoVerifier` - 自動検証機能
3. `VRAMManager` - VRAM 管理

#### 既存関数の拡張
- `policy_for()` にモデル選好パラメータ追加
- `infer()` に検証ステップ追加
- 新しい推論フロー：
```
policy_for() → [モデル選択] → infer() → [自動検証] → 回答生成
```

### config.json の拡張

```json
{
  "models": {
    "qwen": {
      "name": "qwen3.5:9b",
      "capabilities": ["code", "design", "review", "general"],
      "default_num_ctx": 4096,
      "max_num_ctx": 16384
    },
    "mellum": {
      "name": "JetBrains/Mellum2.1-12B-A2.5B-Instruct-GGUF:Q4_K_M",
      "capabilities": ["code", "java", "cpp", "csharp"],
      "default_num_ctx": 4096,
      "max_num_ctx": 16384
    }
  },
  "auto_delegate": {
    "enabled": true,
    "models": ["qwen", "mellum"],
    "priority": ["qwen", "mellum"]
  },
  "verification": {
    "enabled": false,  -- 初期はオフ
    "tools": [],
    "auto_run": false
  },
  "vram_management": {
    "enabled": true,
    "max_vram_mb": 8192,  -- GTX 1080 の制限
    "cpu_offload_threshold": 0.8  -- VRAM 使用率の閾値
  }
}
```

## 実装優先順位

### Phase 1: 専門モデルへの自動委任（最優先）
- [ModelRouter](file://local-ai-studio/app.py#L235-L240) クラスの実装
- データベーススキーマの拡張
- config.json の拡張
- UI/CLI でのモデル選択オプション追加

### Phase 2: VRAM 実測管理（中優先）
- [VRAMManager](file://local-ai-studio/app.py#L242-L247) クラスの実装
- Ollama API との連携
- CPU オフロード制御
- メモリ使用量のモニタリング

### Phase 3: 自動検証（後優先）
- コード解析ライブラリの選定
- テスト生成機能の実装
- 静的解析ツールの統合
- レポート生成

## 依存関係の追加

```txt
# requirements.txt に追加
pylint>=2.17.0
mypy>=1.5.0
flake8>=6.0.0
black>=23.0.0  # コードフォーマットチェック
bandit>=1.7.0  # セキュリティスキャン
```

## テスト戦略

- モデル選好の自動委任テスト
- VRAM 測定の模擬テスト（Ollama が起動していない場合）
- 検証機能の単体テスト
- 統合テスト：エンドツーエンドの推論フロー

## 移行手順

1. config.json の拡張
2. データベーススキーマの更新
3. app.py に新しいクラスを追加
4. 既存関数の拡張
5. テストの実行
6. ドキュメントの更新
