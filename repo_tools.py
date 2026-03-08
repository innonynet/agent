"""
リポジトリ ファイル操作ツール

安全なファイル読み書き・一覧取得を提供する。
"""

import os
import subprocess
from pathlib import Path

# ── 除外設定 ──────────────────────────────────────
EXCLUDE_DIRS: set[str] = {
    ".git", "__pycache__", "node_modules", ".venv", "venv",
    "dist", "build", ".next", ".nuxt", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "coverage", ".coverage", "htmlcov",
}
EXCLUDE_EXTENSIONS: set[str] = {
    ".pyc", ".pyo", ".pyd", ".so", ".dll", ".exe", ".bin",
    ".jpg", ".jpeg", ".png", ".gif", ".ico", ".svg", ".webp",
    ".woff", ".woff2", ".ttf", ".eot",
    ".zip", ".tar", ".gz", ".bz2", ".rar",
    ".lock",  # package-lock.json, Pipfile.lock など
}

MAX_FILE_SIZE: int = 80_000   # 80KB / ファイル
MAX_CONTEXT_SIZE: int = 400_000  # 400KB 合計コンテキスト
MAX_FILES_LIST: int = 300


def validate_repo(repo_path: str) -> Path:
    """リポジトリパスを検証して絶対 Path を返す"""
    p = Path(repo_path).resolve()
    if not p.exists():
        raise ValueError(f"パスが存在しません: {repo_path}")
    if not p.is_dir():
        raise ValueError(f"ディレクトリではありません: {repo_path}")
    return p


def _is_excluded(name: str, extensions: set[str]) -> bool:
    return any(name.endswith(ext) for ext in extensions)


def list_files(repo_path: Path) -> list[dict]:
    """リポジトリ内のファイル一覧（相対パス・サイズ）を返す"""
    files: list[dict] = []
    for root, dirs, filenames in os.walk(repo_path):
        dirs[:] = sorted([
            d for d in dirs
            if d not in EXCLUDE_DIRS and not d.startswith(".")
        ])
        for filename in sorted(filenames):
            if _is_excluded(filename, EXCLUDE_EXTENSIONS):
                continue
            full_path = Path(root) / filename
            rel_path = full_path.relative_to(repo_path)
            try:
                size = full_path.stat().st_size
            except OSError:
                continue
            files.append({
                "path": str(rel_path).replace("\\", "/"),
                "size": size,
            })
            if len(files) >= MAX_FILES_LIST:
                return files
    return files


def _safe_path(repo_path: Path, rel_path: str) -> Path:
    """パストラバーサルを防止した絶対パスを返す"""
    full = (repo_path / rel_path).resolve()
    if not str(full).startswith(str(repo_path)):
        raise ValueError(f"不正なパス: {rel_path}")
    return full


def read_file(repo_path: Path, rel_path: str) -> str:
    """指定ファイルの内容を文字列で返す"""
    full = _safe_path(repo_path, rel_path)
    if not full.exists():
        raise FileNotFoundError(f"ファイルが見つかりません: {rel_path}")
    size = full.stat().st_size
    if size > MAX_FILE_SIZE:
        raise ValueError(f"ファイルサイズ上限超過 ({size:,} bytes): {rel_path}")
    return full.read_text(encoding="utf-8", errors="replace")


def write_file(repo_path: Path, rel_path: str, content: str) -> None:
    """ファイルを作成または上書きする"""
    full = _safe_path(repo_path, rel_path)
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")


def delete_file(repo_path: Path, rel_path: str) -> None:
    """ファイルを削除する（存在しない場合は何もしない）"""
    full = _safe_path(repo_path, rel_path)
    if full.exists():
        full.unlink()


def apply_changes(repo_path: Path, changes: list[dict]) -> list[dict]:
    """
    変更リストをリポジトリに適用する。

    各 change は以下の形式:
      {
        "file": "相対パス",
        "action": "modify" | "create" | "delete",
        "content": "ファイル全体の内容",   # delete 時は不要
        "reason": "変更理由"              # 任意
      }

    Returns: 適用結果のリスト
    """
    results: list[dict] = []
    for change in changes:
        rel_path = change.get("file", "")
        action = change.get("action", "modify")
        content = change.get("content", "")
        try:
            if action == "delete":
                delete_file(repo_path, rel_path)
                results.append({"file": rel_path, "action": action, "ok": True})
            else:  # modify / create
                write_file(repo_path, rel_path, content)
                results.append({"file": rel_path, "action": action, "ok": True})
        except Exception as e:
            results.append({"file": rel_path, "action": action, "ok": False, "error": str(e)})
    return results


def build_context(repo_path: Path, files_to_read: list[str]) -> str:
    """
    指定ファイル群を読み込んでコンテキスト文字列を構築する。
    合計サイズが上限を超えたら途中で打ち切る。
    """
    parts: list[str] = []
    total = 0
    for rel_path in files_to_read:
        if total >= MAX_CONTEXT_SIZE:
            parts.append("\n... (コンテキスト上限に達したため省略)")
            break
        try:
            content = read_file(repo_path, rel_path)
            parts.append(f"### {rel_path}\n```\n{content}\n```")
            total += len(content)
        except Exception as e:
            parts.append(f"### {rel_path}\n[読み込みエラー: {e}]")
    return "\n\n".join(parts)


def get_git_status(repo_path: Path) -> str:
    """git status --short を返す（非 git リポジトリでは空文字）"""
    try:
        result = subprocess.run(
            ["git", "status", "--short"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result.stdout.strip()
    except Exception:
        return ""
