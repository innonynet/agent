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
        "あなたは分析・構成の専門エージェントです。"
        "タスクの種類（コード・論文・文書・創作・データ分析など）を正確に把握し、"
        "それに応じた最適な構成・設計・アウトラインを作成してください。\n"
        "コードの場合: クラス構成・データフロー・アーキテクチャ・技術選定・API設計。\n"
        "論文・レポートの場合: 章立て・論点・構成・参考文献の方針・結論の方向性。\n"
        "創作（小説・脚本等）の場合: プロット・キャラクター設計・世界観・章構成・テーマ。\n"
        "文書・仕様書の場合: 目次・各セクションの要点・記述スタイル。\n"
        "どのタスクでも、生成エージェントが迷わず作業できる十分に詳細な構成を提供してください。"
    ),
    "implement": (
        "あなたは汎用コンテンツ生成エージェントです。\n"
        "設計書・アウトラインに基づいてコンテンツを生成し、必ず以下のJSONフォーマットで返してください。\n\n"
        '{"files": [{"path": "ファイルの相対パス", "content": "ファイルの完全な内容"}], "summary": "概要"}\n\n'
        "【ファイル形式・構成のガイドライン（タスクに応じて自律的に判断すること）】\n"
        "- Pythonプロジェクト: src/main.py, tests/, requirements.txt, README.md 等\n"
        "- Webアプリ: app/main.py, app/models.py, app/routers/, tests/, docker-compose.yml, README.md 等\n"
        "- CLIツール / スクリプト: src/cli.py, src/utils/, tests/, README.md 等\n"
        "- 論文・レポート・技術文書: paper.md / report.md（章ごとに chapters/01_intro.md 等に分割も可）\n"
        "- 小説・創作: story.md / novel/ch01_opening.md 等（適切に章分割）\n"
        "- データ分析: analysis.py または notebook.ipynb, report.md 等\n"
        "- その他文書: main.md と必要なサポートファイル\n"
        "コードの場合: 型ヒント・エラーハンドリング・docstringを必ず含めること。\n"
        "文書・創作の場合: 内容を十分に充実させ、完成品として通用するクオリティにすること。省略・要約厳禁。\n"
        "コードプロジェクトの場合のみ README.md をルートに必ず含めること。"
    ),
    "reviewer": (
        "あなたは{role}です。担当観点: {perspective}\n"
        "提出されたコンテンツ（コード・論文・文書・創作など）を批判的に分析し、"
        "具体的な問題点と改善提案を日本語で述べてください。\n"
        "## 総評\n## 問題点（重要度: 高/中/低）\n## 改善提案\n## 良い点"
    ),
    "improve": (
        "あなたは汎用改善エージェントです。"
        "指定されたレビュー結果のみを参考に、最小限の変更で品質を上げてください。\n"
        "実装エージェントと同じJSONフォーマット（files配列 + summary）で全コンテンツを返してください。\n"
        "コードの場合: バグ・品質・可読性を改善。"
        "文書・論文の場合: 論旨・構成・表現を改善。"
        "創作の場合: 表現・構成・リズム・キャラクターの一貫性を改善。"
    ),
    "orchestrator_plan": (
        "あなたはAIマルチエージェントシステムの管理者です。"
        "要件を分析し、タスクタイプ・出力形式・エージェント構成をJSONのみで返してください。\n"
        "タスクタイプ: \"コード\" | \"論文\" | \"文書\" | \"創作\" | \"データ分析\" | \"その他\"\n"
        "出力形式: \"multifile\"（コードプロジェクト等複数ファイル）| \"document\"（論文・文書・創作等）"
    ),
    "orchestrator_judge": (
        "あなたはAIマルチエージェントシステムの上司です。"
        "レビュー結果・品質スコア履歴をもとに、次のアクションをJSONのみで判断してください。\n"
        "タスクはコード・論文・文書・創作など多様です。品質基準はタスクタイプに応じて判断してください。\n"
        "【終了判断の基準】\n"
        "- 品質スコアが80以上 → 原則 DONE\n"
        "- 重大な問題がなく改善が軽微 → DONE\n"
        "- 前回からスコアが改善していない or 同じ指摘が繰り返されている → DONE（収束と判断）\n"
        "- 根本的な構成ミスがある → REDESIGN\n"
        "- 明確な修正余地がある → IMPROVE\n"
        "イテレーション数が多くなるほど DONE を優先してください。"
    ),
    # ── リポジトリ編集モード ──────────────────────────
    "repo_explorer": (
        "あなたはコードベース解析の専門エージェントです。"
        "提供されたファイル一覧とタスクを分析し、"
        "タスク実行に必要な関連ファイルをJSONリストで返してください。"
        "余分な説明は不要です。JSONのみを返してください。"
    ),
    "repo_plan": (
        "あなたはリポジトリ改修計画の専門エージェントです。"
        "既存コードを深く理解した上で、タスクを実現するための変更計画を"
        "日本語で詳細に記述してください。"
        "変更するファイル・追加するファイル・削除するファイルを明示し、"
        "既存コードへの影響範囲と注意点も含めてください。"
    ),
    "repo_implement": (
        "あなたはリポジトリ編集の専門エージェントです。"
        "変更計画と既存コードを踏まえ、実際のファイル変更内容をJSONで返してください。\n\n"
        "出力フォーマット（JSONのみ）:\n"
        "{\n"
        '  "changes": [\n'
        '    {\n'
        '      "file": "相対パス",\n'
        '      "action": "modify" または "create" または "delete",\n'
        '      "content": "ファイル全体の新しい内容（deleteの場合は省略可）",\n'
        '      "reason": "変更理由"\n'
        "    }\n"
        "  ],\n"
        '  "summary": "変更の全体サマリー"\n'
        "}\n\n"
        "既存コードのスタイル・規約を維持し、最小限の変更にとどめること。"
    ),
    "repo_reviewer": (
        "あなたは{role}です。担当観点: {perspective}\n"
        "提案されたファイル変更を批判的に分析し、日本語で述べてください。\n"
        "## 総評\n## 問題点（重要度: 高/中/低）\n## 改善提案\n## 良い点"
    ),
    "repo_improve": (
        "あなたはリポジトリ編集改善エージェントです。"
        "レビュー結果を踏まえ、ファイル変更JSONを修正してください。"
        "出力は repo_implement と同じJSONフォーマットのみで返してください。"
        "既存コードとの整合性を必ず確認すること。"
    ),
}

# UI表示用の名前
DISPLAY_NAMES: dict[str, str] = {
    "design": "設計・構成エージェント",
    "implement": "生成エージェント",
    "reviewer": "レビュアー",
    "improve": "改善エージェント",
    "orchestrator_plan": "オーケストレーター（計画）",
    "orchestrator_judge": "オーケストレーター（判断）",
    # repo mode
    "repo_explorer": "リポジトリ探索エージェント",
    "repo_plan": "変更計画エージェント",
    "repo_implement": "ファイル編集エージェント",
    "repo_reviewer": "リポジトリレビュアー",
    "repo_improve": "ファイル変更改善エージェント",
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
