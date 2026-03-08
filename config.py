"""
設定管理モジュール
"""

import logging
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ── LLMプロバイダー設定 ────────────────────────────
PROVIDER: str = os.environ.get("LLM_PROVIDER", "anthropic")

_default_models: dict[str, str] = {
    "anthropic": "claude-sonnet-4-6",
    "openai": "gpt-4o",
}

MODEL: str = os.environ.get("LLM_MODEL") or _default_models.get(PROVIDER, "claude-sonnet-4-6")

# ── 生成パラメータ ─────────────────────────────────
MAX_TOKENS: int = int(os.environ.get("MAX_TOKENS", "4096"))
# 終了はオーケストレーターが DONE を返すことで行う。
# MAX_ITERATIONS は無限ループ防止のセーフティ上限のみ。
MAX_ITERATIONS: int = int(os.environ.get("MAX_ITERATIONS", "30"))

# ── 並列実行 ──────────────────────────────────────
MAX_WORKERS: int = int(os.environ.get("MAX_WORKERS", "3"))

# ── 認証 ──────────────────────────────────────────
# 設定しない場合は認証なし（ローカル開発向け）
API_KEY: str | None = os.environ.get("API_KEY") or None

# ── 静的解析 ──────────────────────────────────────
ENABLE_STATIC_ANALYSIS: bool = os.environ.get("ENABLE_STATIC_ANALYSIS", "true").lower() == "true"

# ── ディレクトリ ──────────────────────────────────
OUTPUT_DIR = Path("output")
LOG_DIR = Path("logs")

OUTPUT_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

# ── ロギング ──────────────────────────────────────
LOG_LEVEL: str = os.environ.get("LOG_LEVEL", "INFO").upper()

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
