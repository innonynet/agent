"""
SSEイベントバス

エージェントスレッドから FastAPI の非同期ループへイベントを送信する。
"""

import asyncio
import json
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

# session_id -> asyncio.Queue
sse_queues: dict[str, asyncio.Queue] = {}

# uvicorn が起動したときの event loop を保持
_loop: asyncio.AbstractEventLoop | None = None


def set_loop(loop: asyncio.AbstractEventLoop) -> None:
    """サーバー起動時に event loop を登録する"""
    global _loop
    _loop = loop


def push_event(session_id: str, event_type: str, data: dict) -> None:
    """エージェントの活動をリアルタイムで SSE 送信する"""
    if session_id not in sse_queues or _loop is None:
        return
    payload = json.dumps(
        {"type": event_type, "data": data, "ts": datetime.now().isoformat()},
        ensure_ascii=False,
    )
    asyncio.run_coroutine_threadsafe(sse_queues[session_id].put(payload), _loop)


def cleanup(session_id: str) -> None:
    """セッション終了後にキューを削除してメモリを解放する"""
    if session_id in sse_queues:
        del sse_queues[session_id]
        logger.debug("SSEキューを削除: %s", session_id)
