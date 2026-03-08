"""
エージェント定義 & オーケストレーター
"""

import json
import logging
import re

import config
import prompts as _prompts
from analysis import analyze, format_for_review
from events import cleanup, push_event
from providers.base import LLMProvider
from session import SessionLog

logger = logging.getLogger(__name__)


class SessionStopRequested(Exception):
    """UIからの停止リクエストを通知する例外"""


# ── ユーティリティ ────────────────────────────────

def _parse_json(text: str) -> dict:
    """LLM が返すテキストから最初の有効な JSON オブジェクトを抽出してパースする"""
    text = re.sub(r"```json\s*|\s*```", "", text).strip()
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(text, i)
                return obj
            except json.JSONDecodeError:
                continue
    raise ValueError(f"JSONパースエラー: {text[:200]}")


def _check_stop(log: SessionLog) -> None:
    """停止リクエストがあれば SessionStopRequested を送出する"""
    if log.stop_requested:
        raise SessionStopRequested()


# ── エージェント関数 ──────────────────────────────

def design_agent(session_id: str, llm: LLMProvider, requirement: str, feedback: str = "") -> str:
    push_event(session_id, "agent_start", {"role": "設計エージェント", "message": "設計を開始します..."})
    system = _prompts.get("design")
    feedback_section = f"\n\nフィードバック:\n{feedback}" if feedback else ""
    prompt = (
        "以下の要件に基づいて詳細な設計書を作成してください。"
        "クラス構成、関数の責務、データフロー、エラーハンドリング方針を含めること。"
        f"\n\n要件:\n{requirement}{feedback_section}"
    )
    result = llm.call(system, prompt)
    logger.info("[%s] 設計エージェント完了 (%d文字)", session_id, len(result))
    push_event(session_id, "agent_done", {"role": "設計エージェント", "output": result, "chars": len(result)})
    return result


def implement_agent(session_id: str, llm: LLMProvider, design: str, instruction: str = "") -> str:
    push_event(session_id, "agent_start", {"role": "実装エージェント", "message": "コーディングを開始します..."})
    system = _prompts.get("implement")
    extra = f"\n\n追加指示: {instruction}" if instruction else ""
    prompt = f"以下の設計書に基づいてPythonコードを実装してください。{extra}\n\n設計書:\n{design}"
    result = llm.call(system, prompt)
    logger.info("[%s] 実装エージェント完了 (%d文字)", session_id, len(result))
    push_event(session_id, "agent_done", {"role": "実装エージェント", "output": result, "chars": len(result)})
    return result


def reviewer_agent(
    session_id: str, llm: LLMProvider, role: str, perspective: str, code: str
) -> str:
    push_event(session_id, "agent_start", {"role": role, "message": f"レビュー中（{perspective}）..."})
    system = _prompts.get("reviewer", role=role, perspective=perspective)
    prompt = (
        f"以下のコードをレビューしてください。\n\nコード:\n{code}\n\n"
        "## 総評\n## 問題点（重要度: 高/中/低）\n## 改善提案\n## 良い点"
    )
    result = llm.call(system, prompt)
    push_event(session_id, "agent_done", {"role": role, "output": result})
    return result


def improve_agent(
    session_id: str, llm: LLMProvider, code: str, selected_reviews: list, instruction: str
) -> str:
    push_event(session_id, "agent_start", {"role": "改善エージェント", "message": "コードを改善します..."})
    system = _prompts.get("improve")
    reviews_text = "\n\n".join(
        [f"【{r['役割']}のレビュー】\n{r['出力']}" for r in selected_reviews]
    )
    prompt = (
        f"オーケストレーターの指示: {instruction}\n\n"
        f"採用されたレビュー:\n{reviews_text}\n\n"
        f"現在のコード:\n{code}"
    )
    result = llm.call(system, prompt)
    logger.info("[%s] 改善エージェント完了 (%d文字)", session_id, len(result))
    push_event(session_id, "agent_done", {"role": "改善エージェント", "output": result, "chars": len(result)})
    return result


# ── オーケストレーター ─────────────────────────────

class Orchestrator:
    def __init__(self, session_id: str, log: SessionLog, llm: LLMProvider) -> None:
        self.session_id = session_id
        self.log = log
        self.llm = llm

    def plan_agents(self, requirement: str) -> dict:
        push_event(self.session_id, "orchestrator", {"message": "エージェント構成を決定中...", "phase": "planning"})
        system = _prompts.get("orchestrator_plan")
        prompt = f"""要件を分析してエージェント構成をJSONで返してください。

要件: {requirement}

{{
  "エージェント構成": [
    {{"役割": "設計エージェント", "数": 1, "観点": "全体アーキテクチャ"}},
    {{"役割": "実装エージェント", "数": 1, "観点": "コード実装"}},
    {{"役割": "レビュアー", "数": 2, "観点": ["コード品質・可読性", "セキュリティ・エラーハンドリング"]}},
    {{"役割": "改善エージェント", "数": 1, "観点": "改善"}}
  ],
  "判断理由": "理由",
  "重点観点": "注意点"
}}"""
        response = self.llm.call(system, prompt)
        agent_config = _parse_json(response)
        self.log.record_orchestrator("エージェント構成", agent_config)
        push_event(self.session_id, "orchestrator", {
            "message": f"構成決定: {agent_config.get('判断理由', '')}",
            "phase": "planned",
            "config": agent_config,
        })
        return agent_config

    def judge(self, code: str, reviews: list, iteration: int) -> dict:
        push_event(
            self.session_id, "orchestrator",
            {"message": f"イテレーション{iteration}の判断中...", "phase": "judging"},
        )
        system = _prompts.get("orchestrator_judge")
        reviews_text = "\n".join([f"【{r['役割']}】\n{r['出力']}" for r in reviews])
        history = self.log.quality_history
        prompt = f"""イテレーション{iteration}のレビュー結果を踏まえ判断してください。

レビュー結果:
{reviews_text}

品質スコア履歴: {history}

{{
  "アクション": "DONE / IMPROVE / REDESIGN",
  "採用するレビュー": ["役割名"],
  "却下するレビュー": [{{"役割": "名前", "理由": "理由"}}],
  "品質スコア": 0から100,
  "判断理由": "詳細な理由",
  "次への指示": "具体的な指示"
}}"""
        response = self.llm.call(system, prompt)
        judgment = _parse_json(response)
        score = judgment.get("品質スコア", 0)
        self.log.quality_history.append({"イテレーション": iteration, "スコア": score})
        self.log.record_orchestrator("オーケストレーター判断", judgment)
        self.log.record_orchestrator("品質スコア", score)
        push_event(self.session_id, "orchestrator", {
            "message": f"判断: {judgment.get('アクション')} (スコア: {score})",
            "phase": "judged",
            "judgment": judgment,
            "score": score,
            "quality_history": self.log.quality_history,
        })
        logger.info(
            "[%s] Iter%d 判断: %s (score=%s)",
            self.session_id, iteration, judgment.get("アクション"), score,
        )
        return judgment


# ── メイン実行ロジック ─────────────────────────────

def run_agent_system(session_id: str, requirement: str, sessions: dict, llm: LLMProvider) -> None:
    log: SessionLog = sessions[session_id]
    orchestrator = Orchestrator(session_id, log, llm)

    logger.info("[%s] セッション開始: %s", session_id, requirement[:80])
    push_event(session_id, "session_start", {"session_id": session_id, "requirement": requirement})

    try:
        _check_stop(log)
        agent_config = orchestrator.plan_agents(requirement)
        design = design_agent(session_id, llm, requirement)
        code = ""
        final_code = ""

        for iteration in range(1, config.MAX_ITERATIONS + 1):
            _check_stop(log)
            push_event(session_id, "iteration_start", {"iteration": iteration, "max": config.MAX_ITERATIONS})
            log.start_iteration(iteration)

            instruction = ""
            if iteration > 1 and len(log.iterations) >= 2:
                prev_judgment = log.iterations[-2].get("オーケストレーター判断", {})
                instruction = prev_judgment.get("次への指示", "") if prev_judgment else ""

            code = implement_agent(session_id, llm, design, instruction)

            reviews_raw: list = []

            # ── 静的解析 ──────────────────────────
            if config.ENABLE_STATIC_ANALYSIS:
                clean = re.sub(r"```python\s*|```\s*", "", code).strip()
                analysis_result = analyze(clean)
                analysis_text = format_for_review(analysis_result)
                reviews_raw.append({"役割": "静的解析", "出力": analysis_text})
                push_event(session_id, "agent_done", {"role": "静的解析", "output": analysis_text})
                logger.info("[%s] 静的解析完了: syntax_ok=%s", session_id, analysis_result["syntax_ok"])

            # ── LLMレビュアー ─────────────────────
            reviewers = [r for r in agent_config["エージェント構成"] if r["役割"] == "レビュアー"]
            for reviewer_conf in reviewers:
                _check_stop(log)
                perspectives = reviewer_conf.get("観点", [])
                if isinstance(perspectives, list):
                    for perspective in perspectives:
                        role_name = f"レビュアー（{perspective}）"
                        output = reviewer_agent(session_id, llm, role_name, perspective, code)
                        reviews_raw.append({"役割": role_name, "出力": output})
                else:
                    role_name = f"レビュアー（{perspectives}）"
                    output = reviewer_agent(session_id, llm, role_name, perspectives, code)
                    reviews_raw.append({"役割": role_name, "出力": output})

            _check_stop(log)
            judgment = orchestrator.judge(code, reviews_raw, iteration)
            action = judgment.get("アクション", "IMPROVE")

            adopted_roles = judgment.get("採用するレビュー", [])
            rejected = {r["役割"]: r["理由"] for r in judgment.get("却下するレビュー", [])}
            for r in reviews_raw:
                adopted = r["役割"] in adopted_roles
                reason = "" if adopted else rejected.get(r["役割"], "")
                log.record_agent(r["役割"], "コードレビュー", r["出力"], adopted, reason)

            log.record_orchestrator("結果", action)
            push_event(session_id, "iteration_done", {"iteration": iteration, "action": action})

            if action == "DONE":
                final_code = code
                break
            elif action == "REDESIGN":
                feedback = judgment.get("次への指示", "")
                design = design_agent(session_id, llm, requirement, feedback)
            else:  # IMPROVE
                selected = [r for r in reviews_raw if r["役割"] in adopted_roles] or reviews_raw
                instruction = judgment.get("次への指示", "レビュー指摘を反映してください")
                code = improve_agent(session_id, llm, code, selected, instruction)
                final_code = code
        else:
            final_code = code

        # 生成コードを保存
        clean_code = re.sub(r"```python\s*|```\s*", "", final_code).strip()
        code_path = config.OUTPUT_DIR / f"{session_id}_output.py"
        with open(code_path, "w", encoding="utf-8") as f:
            f.write(clean_code)

        log.final_code = clean_code
        log.status = "done"
        log.save()

        logger.info("[%s] セッション完了 (%d iterations)", session_id, len(log.iterations))
        push_event(session_id, "session_done", {
            "quality_history": log.quality_history,
            "final_code": clean_code,
            "iterations": len(log.iterations),
        })

    except SessionStopRequested:
        log.status = "stopped"
        log.save()
        logger.info("[%s] セッション停止（ユーザーリクエスト）", session_id)
        push_event(session_id, "session_stopped", {"session_id": session_id})

    except Exception as e:
        log.status = "error"
        log.save()
        logger.exception("[%s] セッションエラー: %s", session_id, e)
        push_event(session_id, "error", {"message": str(e)})

    finally:
        # SSEキューを遅延クリーンアップ（フロントエンドが最後のイベントを受信する猶予）
        import threading
        threading.Timer(10.0, cleanup, args=(session_id,)).start()
