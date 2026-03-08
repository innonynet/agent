"""
エージェント システムプロンプト管理

prompts.json が存在すればカスタム値を優先する。
UIから変更・保存が可能。
"""

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_PROMPTS_FILE = Path("prompts.json")

# キー -> デフォルトプロンプト
DEFAULTS: dict[str, str] = {
    "design": (
        "あなたはソフトウェア設計の専門家エージェントです。"
        "拡張性・疎結合・可読性を最優先に設計してください。"
    ),
    "implement": (
        "あなたはPythonの実装専門エージェントです。"
        "型ヒント・エラーハンドリング・docstringを必ず含めてください。"
    ),
    "reviewer": (
        "あなたは{role}です。担当観点: {perspective}\n"
        "コードを批判的に分析し、具体的な問題点と改善提案を日本語で述べてください。"
    ),
    "improve": (
        "あなたはコード改善の専門エージェントです。"
        "指定されたレビュー結果のみを参考に、最小限の変更で品質を上げてください。"
    ),
    "orchestrator_plan": (
        "あなたはAIコーディングシステムの管理者です。"
        "要件を分析し必要なエージェント構成をJSONのみで返してください。"
    ),
    "orchestrator_judge": (
        "あなたはAIコーディングシステムの上司です。"
        "レビュー結果を統合し次のアクションをJSONのみで判断してください。"
    ),
}

# UI表示用の名前
DISPLAY_NAMES: dict[str, str] = {
    "design": "設計エージェント",
    "implement": "実装エージェント",
    "reviewer": "レビュアー",
    "improve": "改善エージェント",
    "orchestrator_plan": "オーケストレーター（計画）",
    "orchestrator_judge": "オーケストレーター（判断）",
}

_custom: dict[str, str] = {}


def load() -> None:
    """prompts.json からカスタムプロンプトを読み込む"""
    global _custom
    if _PROMPTS_FILE.exists():
        try:
            _custom = json.loads(_PROMPTS_FILE.read_text(encoding="utf-8"))
            logger.info("カスタムプロンプトを読み込みました: %s", list(_custom.keys()))
        except Exception as e:
            logger.warning("prompts.json の読み込みに失敗: %s", e)


def get(key: str, **kwargs: str) -> str:
    """キーに対応するプロンプトを返す。kwargs があれば .format() で展開する"""
    template = _custom.get(key) or DEFAULTS[key]
    return template.format(**kwargs) if kwargs else template


def save(data: dict[str, str]) -> None:
    """カスタムプロンプトを prompts.json に保存する"""
    global _custom
    _custom = {k: v for k, v in data.items() if k in DEFAULTS}
    _PROMPTS_FILE.write_text(
        json.dumps(_custom, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info("プロンプトを保存しました")


def reset() -> None:
    """カスタムプロンプトを削除してデフォルトに戻す"""
    global _custom
    _custom = {}
    if _PROMPTS_FILE.exists():
        _PROMPTS_FILE.unlink()
    logger.info("プロンプトをデフォルトにリセットしました")


def all_prompts() -> dict[str, str]:
    """現在有効なプロンプトをすべて返す（display_name 付き）"""
    return {
        k: {
            "key": k,
            "display_name": DISPLAY_NAMES[k],
            "value": _custom.get(k) or DEFAULTS[k],
            "is_custom": k in _custom,
        }
        for k in DEFAULTS
    }


load()
