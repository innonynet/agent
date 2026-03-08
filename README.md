# Agent Conductor

AIマルチエージェントによるPythonコード自動生成システム。
設計→実装→静的解析→レビュー→改善のサイクルをエージェントが自律的に回し、Webダッシュボードでリアルタイム確認できる。

## 機能

- **オーケストレーター** がエージェント構成を動的に決定
- **設計・実装・静的解析・レビュー・改善** の各エージェントが連携
- 品質スコアが閾値を超えるまでイテレーションを繰り返す（最大 `MAX_ITERATIONS` 回）
- SSE によるリアルタイムログ配信
- 過去セッションの閲覧・品質スコア推移グラフ
- 生成コードのコピー・ダウンロード
- 実行中セッションの停止
- プロンプトカスタマイズ（UIから変更可能）
- APIキー認証（オプション）

## セットアップ

```bash
pip install -r requirements.txt

cp .env.example .env
# .env を編集して APIキーとプロバイダーを設定

python server.py
# → http://localhost:8000 をブラウザで開く
```

静的解析を有効にしたい場合は `pylint` を追加インストール:
```bash
pip install pylint
```

## LLMプロバイダーの切り替え

`.env` の `LLM_PROVIDER` を変更するだけで切り替えられる。

| プロバイダー | 設定値 | 必要なAPIキー |
|---|---|---|
| Anthropic (Claude) | `anthropic` | `ANTHROPIC_API_KEY` |
| OpenAI | `openai` | `OPENAI_API_KEY` |

## ディレクトリ構成

```
agent/
├── server.py          # FastAPI エントリーポイント
├── config.py          # 設定管理（環境変数読み込み）
├── agents.py          # エージェント関数 & オーケストレーター
├── session.py         # セッションログ管理
├── events.py          # SSE イベントバス
├── prompts.py         # システムプロンプト管理
├── analysis.py        # 静的解析（pylint + 構文チェック）
├── providers/
│   ├── base.py        # LLMProvider 抽象クラス（リトライ付き）
│   ├── anthropic.py   # Anthropic (Claude) 実装
│   ├── openai.py      # OpenAI 実装
│   └── __init__.py    # プロバイダーファクトリ
├── dashboard.html     # フロントエンド（単一ファイル）
├── requirements.txt
├── .env.example
└── .gitignore
```

## 環境変数一覧

| 変数名 | デフォルト | 説明 |
|---|---|---|
| `LLM_PROVIDER` | `anthropic` | 使用するプロバイダー |
| `LLM_MODEL` | プロバイダーのデフォルト | モデル名 |
| `ANTHROPIC_API_KEY` | — | Anthropic APIキー |
| `OPENAI_API_KEY` | — | OpenAI APIキー |
| `MAX_TOKENS` | `4096` | 最大トークン数 |
| `MAX_ITERATIONS` | `5` | 最大イテレーション回数 |
| `MAX_WORKERS` | `3` | 同時実行セッション数上限 |
| `API_KEY` | なし（認証なし） | ダッシュボード認証キー |
| `ENABLE_STATIC_ANALYSIS` | `true` | pylint による静的解析 |
| `LOG_LEVEL` | `INFO` | ログレベル |

## 新しいプロバイダーを追加する方法

1. `providers/` 以下に新しいファイルを作成

```python
# providers/myservice.py
import config
from .base import LLMProvider

class MyServiceProvider(LLMProvider):
    def __init__(self) -> None:
        # クライアント初期化
        ...

    def _call(self, system_prompt: str, user_message: str) -> str:
        # API呼び出しを実装（リトライは基底クラスが自動で行う）
        ...
```

2. `providers/__init__.py` の `get_provider()` に分岐を追加

```python
from .myservice import MyServiceProvider

def get_provider() -> LLMProvider:
    if config.PROVIDER == "myservice":
        return MyServiceProvider()
    ...
```

3. `.env` の `LLM_PROVIDER=myservice` で使用可能になる

## プロンプトのカスタマイズ

ダッシュボード右上の ⚙ ボタンから各エージェントのシステムプロンプトを変更できる。
変更は `prompts.json` に保存され、サーバー再起動後も保持される。
