"""
AIマルチエージェント コーディング自動化システム
FastAPI + SSE リアルタイムダッシュボード

起動:
  python server.py
  または
  uvicorn server:app --reload
"""

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import AsyncGenerator
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
import uvicorn

import config
import events
import prompts
import repo_tools
from agents import run_agent_system, run_repo_agent_system
from providers import get_provider
from session import SessionLog

logger = logging.getLogger(__name__)

# ── セッション管理 ─────────────────────────────────
sessions: dict[str, SessionLog] = {}
_executor = ThreadPoolExecutor(max_workers=config.MAX_WORKERS)

_MAX_IN_MEMORY_SESSIONS = 50

# ── ランタイム設定（再起動なしで変更可能） ────────────
runtime_settings: dict = {
    "max_iterations": config.MAX_ITERATIONS,
}


def _cleanup_old_sessions() -> None:
    """完了済みセッションが上限を超えたら古いものをメモリから削除する（ログは残る）"""
    done = [
        (sid, log) for sid, log in list(sessions.items())
        if log.status in ("done", "stopped", "error")
    ]
    if len(done) <= _MAX_IN_MEMORY_SESSIONS:
        return
    done.sort(key=lambda x: x[1].started_at)
    for sid, _ in done[:-_MAX_IN_MEMORY_SESSIONS]:
        del sessions[sid]
        logger.debug("メモリからセッションを削除: %s", sid)


# ── 認証 ──────────────────────────────────────────

async def check_auth(x_api_key: str | None = Header(default=None)) -> None:
    """API_KEY が設定されている場合のみ認証チェックを行う"""
    if config.API_KEY and x_api_key != config.API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized")


def _require_auth(x_api_key: str | None) -> None:
    """クエリパラメータ認証（EventSource 等カスタムヘッダー非対応エンドポイント用）"""
    if config.API_KEY and x_api_key != config.API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized")


# ── アプリ起動処理 ─────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    events.set_loop(asyncio.get_event_loop())
    logger.info("Provider: %s / Model: %s", config.PROVIDER, config.MODEL)
    logger.info("Dashboard: http://localhost:8000")
    yield
    _executor.shutdown(wait=False)


app = FastAPI(lifespan=lifespan)


# ── エンドポイント ─────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index():
    html_path = Path(__file__).parent / "dashboard.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.post("/api/run", dependencies=[Depends(check_auth)])
async def start_run(request: Request):
    body = await request.json()
    requirement = body.get("requirement", "").strip()
    if not requirement:
        return JSONResponse({"error": "要件を入力してください"}, status_code=400)

    # 実行中セッション数の上限チェック
    running = sum(1 for log in sessions.values() if log.status == "running")
    if running >= config.MAX_WORKERS:
        return JSONResponse(
            {"error": f"サーバーが混雑しています（実行中: {running}/{config.MAX_WORKERS}）。しばらく後に再試行してください。"},
            status_code=429,
        )

    _cleanup_old_sessions()

    # 引き継ぎ元セッションのコンテキストを構築
    base_session_id = body.get("base_session_id", "").strip()
    base_context = ""
    if base_session_id:
        base_files = _get_output_files(base_session_id)
        if base_files:
            parts = []
            for f in base_files[:15]:
                content = f.get("content", "")[:4000]
                parts.append(f"### {f['path']}\n```\n{content}\n```")
            base_context = "\n\n".join(parts)
            logger.info("引き継ぎ元: %s (%d files)", base_session_id, len(base_files))

    session_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    log = SessionLog(session_id)
    sessions[session_id] = log
    events.sse_queues[session_id] = asyncio.Queue()

    llm = get_provider()
    _executor.submit(run_agent_system, session_id, requirement, sessions, llm,
                     runtime_settings["max_iterations"], base_context)
    logger.info("セッション開始: %s (workers: %d/%d, max_iter: %d, base=%s)",
                session_id, running + 1, config.MAX_WORKERS, runtime_settings["max_iterations"], bool(base_context))

    return JSONResponse({"session_id": session_id})


@app.delete("/api/sessions/{session_id}", dependencies=[Depends(check_auth)])
async def delete_session(session_id: str):
    """セッションを削除する（実行中は不可）"""
    log = sessions.get(session_id)
    if log and log.status == "running":
        return JSONResponse({"error": "実行中のセッションは削除できません。先に停止してください。"}, status_code=400)

    if session_id in sessions:
        del sessions[session_id]

    for path in [
        config.LOG_DIR / f"{session_id}.json",
        config.OUTPUT_DIR / f"{session_id}_output.py",
    ]:
        if path.exists():
            path.unlink()

    logger.info("セッション削除: %s", session_id)
    return JSONResponse({"ok": True})


@app.post("/api/sessions/{session_id}/stop", dependencies=[Depends(check_auth)])
async def stop_session(session_id: str):
    """実行中のセッションを停止する"""
    if session_id not in sessions:
        return JSONResponse({"error": "セッションが見つかりません"}, status_code=404)
    log = sessions[session_id]
    if log.status != "running":
        return JSONResponse({"error": f"停止できません（status: {log.status}）"}, status_code=400)
    log.stop_requested = True
    logger.info("停止リクエスト: %s", session_id)
    return JSONResponse({"ok": True})


@app.get("/api/stream/{session_id}")
async def stream(
    session_id: str,
    x_api_key: str | None = Query(default=None),
):
    """SSE ストリーム（EventSource は カスタムヘッダー非対応のためクエリパラメータで認証）"""
    _require_auth(x_api_key)
    if session_id not in events.sse_queues:
        return JSONResponse({"error": "セッションが見つかりません"}, status_code=404)

    async def event_generator() -> AsyncGenerator[str, None]:
        queue = events.sse_queues[session_id]
        while True:
            try:
                data = await asyncio.wait_for(queue.get(), timeout=30.0)
                yield f"data: {data}\n\n"
                event_type = json.loads(data).get("type")
                if event_type in ("session_done", "session_stopped", "error"):
                    break
            except asyncio.TimeoutError:
                yield 'data: {"type": "ping"}\n\n'

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/sessions", dependencies=[Depends(check_auth)])
async def list_sessions():
    result = []
    for sid, log in sessions.items():
        result.append({
            "session_id": sid,
            "status": log.status,
            "started_at": log.started_at,
            "iterations": len(log.iterations),
            "quality_history": log.quality_history,
        })
    for f in sorted(config.LOG_DIR.glob("*.json"), reverse=True)[:20]:
        sid = f.stem
        if sid not in sessions:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                result.append({
                    "session_id": sid,
                    "status": data.get("status", "done"),
                    "started_at": data.get("started_at", ""),
                    "iterations": len(data.get("iterations", [])),
                    "quality_history": data.get("quality_history", []),
                })
            except Exception as e:
                logger.warning("セッションログ読み込み失敗 %s: %s", f.name, e)
    return JSONResponse(result)


@app.get("/api/sessions/{session_id}", dependencies=[Depends(check_auth)])
async def get_session(session_id: str):
    if session_id in sessions:
        return JSONResponse(sessions[session_id].to_dict())
    path = config.LOG_DIR / f"{session_id}.json"
    if path.exists():
        return JSONResponse(json.loads(path.read_text(encoding="utf-8")))
    return JSONResponse({"error": "セッションが見つかりません"}, status_code=404)


def _get_output_files(session_id: str) -> list[dict]:
    """セッションの output_files を取得する（メモリ → ログファイルの順で探す）"""
    log = sessions.get(session_id)
    if log and log.output_files:
        return log.output_files
    path = config.LOG_DIR / f"{session_id}.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        files = data.get("output_files", [])
        if files:
            return files
        # 旧形式フォールバック: final_code が単一コードの場合
        code = data.get("final_code", "")
        if code:
            return [{"path": "main.py", "content": code}]
    # output/{session_id}/ ディレクトリから直接読む
    out_dir = config.OUTPUT_DIR / session_id
    if out_dir.is_dir():
        files = []
        for p in sorted(out_dir.rglob("*")):
            if p.is_file():
                try:
                    rel = str(p.relative_to(out_dir)).replace("\\", "/")
                    files.append({"path": rel, "content": p.read_text(encoding="utf-8", errors="replace")})
                except Exception:
                    pass
        return files
    return []


@app.get("/api/sessions/{session_id}/repo")
async def get_repo_info(
    session_id: str,
    x_api_key: str | None = Query(default=None),
):
    """生成リポジトリのディレクトリパスとファイル一覧を返す"""
    _require_auth(x_api_key)
    files = _get_output_files(session_id)
    if not files:
        return JSONResponse({"error": "出力ファイルが見つかりません"}, status_code=404)
    out_dir = (config.OUTPUT_DIR / session_id).resolve()
    return JSONResponse({
        "output_dir": str(out_dir),
        "files": [{"path": f["path"], "size": len(f.get("content", ""))} for f in files],
    })


@app.get("/api/sessions/{session_id}/code")
async def download_code(
    session_id: str,
    x_api_key: str | None = Query(default=None),
):
    """後方互換: 最初の .py ファイルをダウンロードする"""
    _require_auth(x_api_key)

    files = _get_output_files(session_id)
    py = next((f for f in files if f["path"].endswith(".py")), None) or (files[0] if files else None)
    if not py:
        return JSONResponse({"error": "コードが見つかりません"}, status_code=404)

    return StreamingResponse(
        iter([py["content"].encode("utf-8")]),
        media_type="text/x-python",
        headers={"Content-Disposition": f'attachment; filename="{py["path"].replace("/", "_")}"'},
    )


# ── リポジトリ編集 ────────────────────────────────

@app.post("/api/repo/run", dependencies=[Depends(check_auth)])
async def start_repo_run(request: Request):
    """リポジトリ編集セッションを開始する"""
    body = await request.json()
    repo_path = body.get("repo_path", "").strip()
    task = body.get("task", "").strip()

    if not repo_path:
        return JSONResponse({"error": "repo_path を指定してください"}, status_code=400)
    if not task:
        return JSONResponse({"error": "task を入力してください"}, status_code=400)

    # リポジトリの存在チェック（パスバリデーション）
    try:
        repo_tools.validate_repo(repo_path)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)

    running = sum(1 for log in sessions.values() if log.status == "running")
    if running >= config.MAX_WORKERS:
        return JSONResponse(
            {"error": f"サーバーが混雑しています（実行中: {running}/{config.MAX_WORKERS}）"},
            status_code=429,
        )

    _cleanup_old_sessions()

    session_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    log = SessionLog(session_id)
    sessions[session_id] = log
    events.sse_queues[session_id] = asyncio.Queue()

    llm = get_provider()
    _executor.submit(run_repo_agent_system, session_id, repo_path, task, sessions, llm,
                     runtime_settings["max_iterations"])
    logger.info("リポジトリセッション開始: %s (path=%s, max_iter: %d)",
                session_id, repo_path, runtime_settings["max_iterations"])

    return JSONResponse({"session_id": session_id})


@app.get("/api/repo/files", dependencies=[Depends(check_auth)])
async def list_repo_files(path: str = Query(...)):
    """リポジトリのファイル一覧を返す"""
    try:
        repo_path = repo_tools.validate_repo(path)
        files = repo_tools.list_files(repo_path)
        git_status = repo_tools.get_git_status(repo_path)
        return JSONResponse({"files": files, "git_status": git_status})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@app.get("/api/repo/file", dependencies=[Depends(check_auth)])
async def read_repo_file(path: str = Query(...), file: str = Query(...)):
    """リポジトリの指定ファイルの内容を返す"""
    try:
        repo_path = repo_tools.validate_repo(path)
        content = repo_tools.read_file(repo_path, file)
        return JSONResponse({"file": file, "content": content})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except FileNotFoundError as e:
        return JSONResponse({"error": str(e)}, status_code=404)


# ── プロンプト管理 ────────────────────────────────

@app.get("/api/prompts")
async def get_prompts():
    return JSONResponse(prompts.all_prompts())


@app.put("/api/prompts", dependencies=[Depends(check_auth)])
async def update_prompts(request: Request):
    data = await request.json()
    if not isinstance(data, dict):
        return JSONResponse({"error": "不正なフォーマット"}, status_code=400)
    prompts.save(data)
    return JSONResponse({"ok": True})


@app.post("/api/prompts/reset", dependencies=[Depends(check_auth)])
async def reset_prompts():
    prompts.reset()
    return JSONResponse({"ok": True})


# ── ランタイム設定 API ────────────────────────────

@app.get("/api/settings")
async def get_settings():
    return JSONResponse(runtime_settings)


@app.put("/api/settings", dependencies=[Depends(check_auth)])
async def update_settings(request: Request):
    body = await request.json()
    if "max_iterations" in body:
        v = int(body["max_iterations"])
        if v < 1:
            return JSONResponse({"error": "max_iterations は1以上にしてください"}, status_code=400)
        runtime_settings["max_iterations"] = v
        logger.info("max_iterations を %d に変更", v)
    return JSONResponse(runtime_settings)


# ── サーバー情報 ──────────────────────────────────

@app.get("/api/info")
async def server_info():
    """フロントエンドが利用するサーバー設定情報"""
    return JSONResponse({
        "provider": config.PROVIDER,
        "model": config.MODEL,
        "auth_required": bool(config.API_KEY),
        "static_analysis": config.ENABLE_STATIC_ANALYSIS,
        "max_iterations": runtime_settings["max_iterations"],
        "repo_mode": True,
    })


# ── 起動 ──────────────────────────────────────────

if __name__ == "__main__":
    print(f"Provider : {config.PROVIDER}")
    print(f"Model    : {config.MODEL}")
    print(f"Auth     : {'enabled' if config.API_KEY else 'disabled'}")
    print("Dashboard: http://localhost:8000")
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")
