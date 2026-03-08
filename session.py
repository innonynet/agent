"""
セッションログ管理
"""

import json
import logging
from datetime import datetime

import config

logger = logging.getLogger(__name__)


class SessionLog:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.started_at = datetime.now().isoformat()
        self.iterations: list = []
        self.current_iter: dict | None = None
        self.quality_history: list = []
        self.status = "running"
        self.final_code = ""
        self.stop_requested = False  # UIからの停止フラグ
        self.agent_config: dict | None = None  # plan_agents が決定した構成
        self.output_files: list[dict] = []    # 生成ファイル一覧 [{path, content}]

    def start_iteration(self, n: int) -> None:
        self.current_iter = {
            "イテレーション": n,
            "開始時刻": datetime.now().isoformat(),
            "オーケストレーター判断": None,
            "エージェント構成": None,
            "エージェントログ": [],
            "品質スコア": None,
            "結果": None,
        }
        self.iterations.append(self.current_iter)

    def record_orchestrator(self, key: str, content) -> None:
        if self.current_iter:
            self.current_iter[key] = content

    def record_agent(
        self, role: str, instruction: str, output: str, adopted: bool, reason: str = ""
    ) -> None:
        entry = {
            "役割": role,
            "指示内容": instruction,
            "出力": output,
            "採用": adopted,
            "採用/却下の理由": reason,
            "実行時刻": datetime.now().isoformat(),
        }
        if self.current_iter:
            self.current_iter["エージェントログ"].append(entry)

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "started_at": self.started_at,
            "status": self.status,
            "iterations": self.iterations,
            "quality_history": self.quality_history,
            "final_code": self.final_code,
            "agent_config": self.agent_config,
            "output_files": self.output_files,
        }

    def save(self) -> None:
        path = config.LOG_DIR / f"{self.session_id}.json"
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error("セッションログの保存に失敗: %s", e)
