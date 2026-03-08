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
from agents import run_agent_system
from providers import get_provider
from session import SessionLog

logger = logging.getLogger(__name__)

# ── セッション管理 ─────────────────────────────────
sessions: dict[str, SessionLog] = {}
_executor = ThreadPoolExecutor(max_workers=config.MAX_WORKERS)


# ── 認証 ──────────────────────────────────────────

async def check_auth(x_api_key: str | None = Header(default=None)) -> None:
    """API_KEY が設定されている場合のみ認証チェックを行う"""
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

    session_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    log = SessionLog(session_id)
    sessions[session_id] = log
    events.sse_queues[session_id] = asyncio.Queue()

    llm = get_provider()
    _executor.submit(run_agent_system, session_id, requirement, sessions, llm)
    logger.info("セッション開始: %s (workers: %d/%d)", session_id, len(sessions), config.MAX_WORKERS)

    return JSONResponse({"session_id": session_id})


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
    if config.API_KEY and x_api_key != config.API_KEY:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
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


@app.get("/api/sessions/{session_id}/code")
async def download_code(
    session_id: str,
    x_api_key: str | None = Query(default=None),
):
    """生成コードを .py ファイルとしてダウンロードする"""
    if config.API_KEY and x_api_key != config.API_KEY:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    code = ""
    if session_id in sessions:
        code = sessions[session_id].final_code
    else:
        path = config.LOG_DIR / f"{session_id}.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            code = data.get("final_code", "")

    if not code:
        return JSONResponse({"error": "コードが見つかりません"}, status_code=404)

    return StreamingResponse(
        iter([code.encode("utf-8")]),
        media_type="text/x-python",
        headers={"Content-Disposition": f'attachment; filename="{session_id}_output.py"'},
    )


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


# ── サーバー情報 ──────────────────────────────────

@app.get("/api/info")
async def server_info():
    """フロントエンドが利用するサーバー設定情報"""
    return JSONResponse({
        "provider": config.PROVIDER,
        "model": config.MODEL,
        "auth_required": bool(config.API_KEY),
        "static_analysis": config.ENABLE_STATIC_ANALYSIS,
        "max_iterations": config.MAX_ITERATIONS,
    })


# ── 起動 ──────────────────────────────────────────

if __name__ == "__main__":
    print(f"Provider : {config.PROVIDER}")
    print(f"Model    : {config.MODEL}")
    print(f"Auth     : {'enabled' if config.API_KEY else 'disabled'}")
    print("Dashboard: http://localhost:8000")
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")
