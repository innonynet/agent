"""
静的解析モジュール

生成コードに対して構文チェックと pylint を実行する。
pylint がインストールされていない場合は構文チェックのみ実行。
"""

import ast
import logging
import os
import re
import subprocess
import tempfile

logger = logging.getLogger(__name__)


def analyze(code: str) -> dict:
    """
    コードの静的解析を実行する。

    Returns:
        {
            "syntax_ok": bool,
            "syntax_error": str | None,
            "pylint_score": float | None,   # 0-10 スケール
            "pylint_summary": str,
        }
    """
    result: dict = {
        "syntax_ok": False,
        "syntax_error": None,
        "pylint_score": None,
        "pylint_summary": "",
    }

    # ── 構文チェック ─────────────────────────────
    try:
        ast.parse(code)
        result["syntax_ok"] = True
    except SyntaxError as e:
        result["syntax_error"] = f"Line {e.lineno}: {e.msg}"
        logger.info("構文エラー検出: %s", result["syntax_error"])
        return result  # 構文エラーがあれば pylint は意味なし

    # ── pylint（オプション）──────────────────────
    tmp: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            suffix=".py", mode="w", delete=False, encoding="utf-8"
        ) as f:
            f.write(code)
            tmp = f.name

        proc = subprocess.run(
            ["pylint", "--score=yes", "--output-format=text", tmp],
            capture_output=True,
            text=True,
            timeout=30,
        )
        output = proc.stdout + proc.stderr

        # スコア抽出（例: "Your code has been rated at 7.50/10"）
        m = re.search(r"rated at ([\d.]+)/10", output)
        if m:
            result["pylint_score"] = float(m.group(1))

        # 主要な問題を抽出（E=Error, W=Warning, C=Convention）
        issues = [
            line for line in output.splitlines()
            if re.search(r":[0-9]+:[0-9]+: [EWC]", line)
        ]
        result["pylint_summary"] = "\n".join(issues[:15]) if issues else "問題なし"
        logger.info("pylint スコア: %s", result["pylint_score"])

    except FileNotFoundError:
        logger.debug("pylint が見つかりません（未インストール）")
    except subprocess.TimeoutExpired:
        logger.warning("pylint がタイムアウトしました")
    except Exception as e:
        logger.debug("pylint エラー: %s", e)
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass

    return result


def format_for_review(result: dict) -> str:
    """解析結果をレビュー形式のテキストに整形する"""
    lines: list[str] = []

    if not result["syntax_ok"]:
        lines.append(f"## ❌ 構文エラー\n{result['syntax_error']}")
        return "\n".join(lines)

    lines.append("## ✅ 構文チェック: 正常")

    if result["pylint_score"] is not None:
        lines.append(f"\n## pylint スコア: {result['pylint_score']:.1f} / 10")
        if result["pylint_summary"]:
            lines.append(f"\n## 検出された問題\n{result['pylint_summary']}")
    else:
        lines.append("\n## pylint: 未実行（pylint が未インストール）")

    return "\n".join(lines)
