"""
エージェント定義 & オーケストレーター
"""

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import config
import prompts as _prompts
import repo_tools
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


def _extract_code(text: str) -> str:
    """LLM の出力からコードブロックマーカーを除去してクリーンなコードを返す"""
    return re.sub(r"```python\s*|```\s*", "", text).strip()


def _parse_files(text: str) -> list[dict]:
    """
    LLM が返す実装 JSON からファイルリストを取得する。
    パース失敗時は単一ファイル (main.py) にフォールバック。
    """
    try:
        obj = _parse_json(re.sub(r"```json\s*|\s*```", "", text).strip())
        files = obj.get("files", [])
        if files and isinstance(files, list):
            # path / content が揃っているエントリだけ採用
            return [f for f in files if f.get("path") and "content" in f]
    except (ValueError, KeyError):
        pass
    # フォールバック: 単一 .py ファイル
    return [{"path": "main.py", "content": _extract_code(text)}]


def _ensure_readme(files: list[dict], requirement: str = "") -> list[dict]:
    """README.md が含まれていなければ最小限のものを追加する"""
    if any(f["path"].lower() in ("readme.md", "./readme.md") for f in files):
        return files
    file_list = "\n".join(f"- `{f['path']}`" for f in files)
    readme = (
        f"# Project\n\n"
        f"## 概要\n{requirement or '自動生成されたプロジェクトです。'}\n\n"
        f"## ディレクトリ構成\n{file_list}\n\n"
        f"## セットアップ\n```bash\npip install -r requirements.txt\n```\n\n"
        f"## 使い方\nソースコードを参照してください。\n"
    )
    return [{"path": "README.md", "content": readme}] + files


def _write_output_files(session_id: str, files: list[dict]) -> Path:
    """output/{session_id}/ 以下にファイルを書き出してディレクトリを返す"""
    out_dir = config.OUTPUT_DIR / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    for f in files:
        dest = (out_dir / f["path"]).resolve()
        # パストラバーサル防止
        if not str(dest).startswith(str(out_dir.resolve())):
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(f["content"], encoding="utf-8")
    return out_dir


def _check_stop(log: SessionLog) -> None:
    """停止リクエストがあれば SessionStopRequested を送出する"""
    if log.stop_requested:
        raise SessionStopRequested()


# ── エージェント関数 ──────────────────────────────

def design_agent(session_id: str, llm: LLMProvider, requirement: str, feedback: str = "", base_context: str = "") -> str:
    push_event(session_id, "agent_start", {"role": "設計エージェント", "message": "設計を開始します..."})
    system = _prompts.get("design")
    feedback_section = f"\n\nフィードバック:\n{feedback}" if feedback else ""
    base_section = f"\n\n## 引き継ぎ元コード（前回の出力）\n以下の既存コードを拡張・改善する設計を行うこと。\n{base_context}" if base_context else ""
    prompt = (
        "以下の要件に基づいて詳細な設計書を作成してください。"
        "クラス構成、関数の責務、データフロー、エラーハンドリング方針を含めること。"
        f"\n\n要件:\n{requirement}{feedback_section}{base_section}"
    )
    result = llm.call(system, prompt)
    logger.info("[%s] 設計エージェント完了 (%d文字)", session_id, len(result))
    push_event(session_id, "agent_done", {"role": "設計エージェント", "output": result, "chars": len(result)})
    return result


def implement_agent(session_id: str, llm: LLMProvider, design: str, instruction: str = "", base_context: str = "") -> str:
    push_event(session_id, "agent_start", {"role": "実装エージェント", "message": "コーディングを開始します..."})
    system = _prompts.get("implement")
    extra = f"\n\n追加指示: {instruction}" if instruction else ""
    base_section = f"\n\n## 引き継ぎ元コード（前回セッションの出力）\n以下のコードを基盤として拡張すること。\n{base_context}" if base_context else ""
    prompt = f"以下の設計書に基づいてPythonコードを実装してください。{extra}\n\n設計書:\n{design}{base_section}"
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
        prompt = f"""要件を分析してタスクタイプ・出力形式・エージェント構成をJSONで返してください。

要件: {requirement}

{{
  "タスクタイプ": "コード / 論文 / 文書 / 創作 / データ分析 / その他",
  "出力形式": "multifile（コードプロジェクト等）または document（論文・文書・創作等）",
  "エージェント構成": [
    {{"役割": "設計エージェント", "数": 1, "観点": "全体構成・アーキテクチャ"}},
    {{"役割": "実装エージェント", "数": 1, "観点": "コンテンツ生成"}},
    {{"役割": "レビュアー", "数": 2, "観点": ["品質・完成度", "論理性・一貫性"]}},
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

def run_agent_system(session_id: str, requirement: str, sessions: dict, llm: LLMProvider, max_iterations: int | None = None, base_context: str = "") -> None:
    log: SessionLog = sessions[session_id]
    orchestrator = Orchestrator(session_id, log, llm)
    _max_iter = max_iterations if max_iterations and max_iterations > 0 else config.MAX_ITERATIONS

    logger.info("[%s] セッション開始: %s (上限%d回, 引き継ぎ=%s)", session_id, requirement[:80], _max_iter, bool(base_context))
    push_event(session_id, "session_start", {
        "session_id": session_id,
        "requirement": requirement,
        "max_iterations": _max_iter,
        "has_base": bool(base_context),
    })

    try:
        _check_stop(log)
        agent_config = orchestrator.plan_agents(requirement)
        log.agent_config = agent_config   # セッションレベルで保持

        task_type = agent_config.get("タスクタイプ", "コード")
        output_format = agent_config.get("出力形式", "multifile")
        is_code_task = task_type in ("コード", "データ分析") or output_format == "multifile"

        design = design_agent(session_id, llm, requirement, base_context=base_context)
        code = ""
        final_code = ""

        for iteration in range(1, _max_iter + 1):
            _check_stop(log)
            push_event(session_id, "iteration_start", {"iteration": iteration, "max": _max_iter})
            log.start_iteration(iteration)

            # REDESIGN後はinstructionをリセット（新設計にフィードバック済みのため）
            instruction = ""
            if iteration > 1 and len(log.iterations) >= 2:
                prev = log.iterations[-2]
                if prev.get("結果") != "REDESIGN":
                    prev_judgment = prev.get("オーケストレーター判断", {})
                    instruction = prev_judgment.get("次への指示", "") if prev_judgment else ""

            code = implement_agent(session_id, llm, design, instruction, base_context=base_context)

            reviews_raw: list = []

            # ── 静的解析（コードタスクのみ）────────────
            if config.ENABLE_STATIC_ANALYSIS and is_code_task:
                # 実装JSONから最初の .py ファイルを解析対象にする
                py_files = _parse_files(code)
                py_src = next(
                    (f["content"] for f in py_files if f["path"].endswith(".py")),
                    _extract_code(code),
                )
                analysis_result = analyze(py_src)
                analysis_text = format_for_review(analysis_result)
                reviews_raw.append({"役割": "静的解析", "出力": analysis_text})
                push_event(session_id, "agent_done", {"role": "静的解析", "output": analysis_text})
                logger.info("[%s] 静的解析完了: syntax_ok=%s", session_id, analysis_result["syntax_ok"])

            # ── LLMレビュアー（並列実行）─────────────
            _check_stop(log)
            reviewer_tasks: list[tuple[str, str]] = []
            for reviewer_conf in [r for r in agent_config["エージェント構成"] if r["役割"] == "レビュアー"]:
                perspectives = reviewer_conf.get("観点", [])
                if isinstance(perspectives, list):
                    for p in perspectives:
                        reviewer_tasks.append((f"レビュアー（{p}）", p))
                else:
                    reviewer_tasks.append((f"レビュアー（{perspectives}）", perspectives))

            if reviewer_tasks:
                with ThreadPoolExecutor(max_workers=len(reviewer_tasks)) as rev_ex:
                    futures = {
                        rev_ex.submit(reviewer_agent, session_id, llm, role_name, perspective, code): role_name
                        for role_name, perspective in reviewer_tasks
                    }
                    for future in as_completed(futures):
                        role_name = futures[future]
                        output = future.result()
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

        # 生成ファイルを書き出し（コードタスクのみ README を保証）
        parsed = _parse_files(final_code)
        output_files = _ensure_readme(parsed, requirement) if is_code_task else parsed
        out_dir = _write_output_files(session_id, output_files)

        log.final_code = final_code
        log.output_files = output_files
        log.status = "done"
        log.save()

        logger.info("[%s] セッション完了 (%d iterations, %d files, task=%s) -> %s", session_id, len(log.iterations), len(output_files), task_type, out_dir)
        push_event(session_id, "session_done", {
            "quality_history": log.quality_history,
            "final_code": final_code,
            "output_files": output_files,
            "output_dir": str(out_dir),
            "iterations": len(log.iterations),
            "task_type": task_type,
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
        threading.Timer(10.0, cleanup, args=(session_id,)).start()


# ── リポジトリ編集エージェント ────────────────────────

def repo_explorer_agent(
    session_id: str, llm: LLMProvider, repo_path: Path, task: str
) -> tuple[list[str], str]:
    """
    リポジトリを探索してタスクに関連するファイルを特定し、
    そのコンテキスト文字列を返す。
    Returns: (selected_file_paths, context_string)
    """
    push_event(session_id, "agent_start", {
        "role": "探索エージェント",
        "message": "リポジトリを解析中...",
    })

    all_files = repo_tools.list_files(repo_path)
    git_status = repo_tools.get_git_status(repo_path)

    file_list_text = "\n".join(
        f"  {f['path']} ({f['size']:,} bytes)" for f in all_files
    )
    git_section = f"\n\n### git status\n{git_status}" if git_status else ""

    system = _prompts.get("repo_explorer")
    prompt = (
        f"タスク: {task}\n\n"
        f"### ファイル一覧\n{file_list_text}"
        f"{git_section}\n\n"
        "上記のタスクを達成するために読む必要があるファイルのパスを"
        "JSONリストで返してください。\n"
        '例: ["src/main.py", "tests/test_main.py"]'
    )
    response = llm.call(system, prompt)

    # LLM が返す JSON リストをパース
    selected: list[str] = []
    try:
        text = re.sub(r"```json\s*|\s*```", "", response).strip()
        # リスト形式を探す
        match = re.search(r"\[.*?\]", text, re.DOTALL)
        if match:
            selected = json.loads(match.group())
    except Exception:
        # フォールバック: 拡張子でフィルタして上位20件
        selected = [f["path"] for f in all_files if f["path"].endswith((".py", ".ts", ".js", ".go", ".rs", ".java", ".md"))][:20]

    # 存在確認
    valid_paths = {f["path"] for f in all_files}
    selected = [p for p in selected if p in valid_paths][:30]

    context = repo_tools.build_context(repo_path, selected)

    push_event(session_id, "agent_done", {
        "role": "探索エージェント",
        "output": f"{len(selected)}ファイルを選択: {', '.join(selected[:10])}{'...' if len(selected) > 10 else ''}",
        "selected_files": selected,
    })
    logger.info("[%s] 探索エージェント: %d ファイル選択", session_id, len(selected))
    return selected, context


def repo_plan_agent(
    session_id: str, llm: LLMProvider, task: str, context: str, feedback: str = ""
) -> str:
    """変更計画を策定する"""
    push_event(session_id, "agent_start", {"role": "計画エージェント", "message": "変更計画を策定中..."})
    system = _prompts.get("repo_plan")
    feedback_section = f"\n\nフィードバック:\n{feedback}" if feedback else ""
    prompt = (
        f"タスク: {task}{feedback_section}\n\n"
        f"### 既存コード\n{context}"
    )
    result = llm.call(system, prompt)
    push_event(session_id, "agent_done", {"role": "計画エージェント", "output": result, "chars": len(result)})
    logger.info("[%s] 計画エージェント完了 (%d文字)", session_id, len(result))
    return result


def repo_implement_agent(
    session_id: str, llm: LLMProvider, plan: str, context: str, instruction: str = ""
) -> str:
    """変更計画に基づいてファイル変更JSONを生成する"""
    push_event(session_id, "agent_start", {"role": "ファイル編集エージェント", "message": "ファイル変更を生成中..."})
    system = _prompts.get("repo_implement")
    extra = f"\n\n追加指示: {instruction}" if instruction else ""
    prompt = (
        f"変更計画:\n{plan}{extra}\n\n"
        f"### 既存コード\n{context}"
    )
    result = llm.call(system, prompt)
    push_event(session_id, "agent_done", {"role": "ファイル編集エージェント", "output": result, "chars": len(result)})
    logger.info("[%s] ファイル編集エージェント完了 (%d文字)", session_id, len(result))
    return result


def repo_reviewer_agent(
    session_id: str, llm: LLMProvider, role: str, perspective: str,
    changes_json: str, context: str
) -> str:
    """ファイル変更をレビューする"""
    push_event(session_id, "agent_start", {"role": role, "message": f"変更をレビュー中（{perspective}）..."})
    system = _prompts.get("repo_reviewer", role=role, perspective=perspective)
    prompt = (
        f"### 提案されたファイル変更\n{changes_json}\n\n"
        f"### 既存コード（変更前）\n{context}"
    )
    result = llm.call(system, prompt)
    push_event(session_id, "agent_done", {"role": role, "output": result})
    return result


def repo_improve_agent(
    session_id: str, llm: LLMProvider, changes_json: str,
    selected_reviews: list, instruction: str, context: str
) -> str:
    """レビュー結果を踏まえてファイル変更を改善する"""
    push_event(session_id, "agent_start", {"role": "変更改善エージェント", "message": "変更内容を改善中..."})
    system = _prompts.get("repo_improve")
    reviews_text = "\n\n".join(
        [f"【{r['役割']}のレビュー】\n{r['出力']}" for r in selected_reviews]
    )
    prompt = (
        f"指示: {instruction}\n\n"
        f"採用されたレビュー:\n{reviews_text}\n\n"
        f"現在の変更案:\n{changes_json}\n\n"
        f"### 既存コード（変更前）\n{context}"
    )
    result = llm.call(system, prompt)
    push_event(session_id, "agent_done", {"role": "変更改善エージェント", "output": result, "chars": len(result)})
    logger.info("[%s] 変更改善エージェント完了 (%d文字)", session_id, len(result))
    return result


def _parse_changes_json(text: str) -> list[dict]:
    """LLM が返すテキストからファイル変更リストを抽出する"""
    text = re.sub(r"```json\s*|\s*```", "", text).strip()
    obj = _parse_json(text)
    changes = obj.get("changes", [])
    if not isinstance(changes, list):
        raise ValueError("changes フィールドがリストではありません")
    return changes


# ── リポジトリ編集メイン実行ロジック ──────────────────

def run_repo_agent_system(
    session_id: str, repo_path_str: str, task: str, sessions: dict, llm: LLMProvider,
    max_iterations: int | None = None
) -> None:
    """
    リポジトリ編集モードのメイン実行ロジック。
    指定リポジトリのファイルを読み込み、複数エージェントで変更を生成・適用する。
    """
    log: SessionLog = sessions[session_id]
    orchestrator = Orchestrator(session_id, log, llm)
    _max_iter = max_iterations if max_iterations and max_iterations > 0 else config.MAX_ITERATIONS

    logger.info("[%s] リポジトリセッション開始: %s / %s (上限%d回)", session_id, repo_path_str, task[:80], _max_iter)
    push_event(session_id, "session_start", {
        "session_id": session_id,
        "requirement": task,
        "mode": "repo",
        "repo_path": repo_path_str,
        "max_iterations": _max_iter,
    })

    try:
        repo_path = repo_tools.validate_repo(repo_path_str)

        _check_stop(log)

        # 1. リポジトリ探索
        selected_files, context = repo_explorer_agent(session_id, llm, repo_path, task)

        # 2. エージェント構成決定（通常モードと共用）
        agent_config = orchestrator.plan_agents(task)
        log.agent_config = agent_config   # セッションレベルで保持

        # 3. 変更計画
        plan = repo_plan_agent(session_id, llm, task, context)

        changes_json_str = ""
        final_changes: list[dict] = []

        for iteration in range(1, _max_iter + 1):
            _check_stop(log)
            push_event(session_id, "iteration_start", {"iteration": iteration, "max": _max_iter})
            log.start_iteration(iteration)

            instruction = ""
            if iteration > 1 and len(log.iterations) >= 2:
                prev = log.iterations[-2]
                if prev.get("結果") != "REDESIGN":
                    prev_judgment = prev.get("オーケストレーター判断", {})
                    instruction = prev_judgment.get("次への指示", "") if prev_judgment else ""

            # 4. ファイル変更生成
            changes_json_str = repo_implement_agent(session_id, llm, plan, context, instruction)

            reviews_raw: list = []

            # 5. LLMレビュアー（並列実行）
            _check_stop(log)
            reviewer_tasks: list[tuple[str, str]] = []
            for reviewer_conf in [r for r in agent_config["エージェント構成"] if r["役割"] == "レビュアー"]:
                perspectives = reviewer_conf.get("観点", [])
                if isinstance(perspectives, list):
                    for p in perspectives:
                        reviewer_tasks.append((f"レビュアー（{p}）", p))
                else:
                    reviewer_tasks.append((f"レビュアー（{perspectives}）", perspectives))

            if reviewer_tasks:
                with ThreadPoolExecutor(max_workers=len(reviewer_tasks)) as rev_ex:
                    futures = {
                        rev_ex.submit(
                            repo_reviewer_agent, session_id, llm, role_name, perspective,
                            changes_json_str, context
                        ): role_name
                        for role_name, perspective in reviewer_tasks
                    }
                    for future in as_completed(futures):
                        role_name = futures[future]
                        output = future.result()
                        reviews_raw.append({"役割": role_name, "出力": output})

            _check_stop(log)
            judgment = orchestrator.judge(changes_json_str, reviews_raw, iteration)
            action = judgment.get("アクション", "IMPROVE")

            adopted_roles = judgment.get("採用するレビュー", [])
            rejected = {r["役割"]: r["理由"] for r in judgment.get("却下するレビュー", [])}
            for r in reviews_raw:
                adopted = r["役割"] in adopted_roles
                reason = "" if adopted else rejected.get(r["役割"], "")
                log.record_agent(r["役割"], "ファイル変更レビュー", r["出力"], adopted, reason)

            log.record_orchestrator("結果", action)
            push_event(session_id, "iteration_done", {"iteration": iteration, "action": action})

            if action == "DONE":
                try:
                    final_changes = _parse_changes_json(changes_json_str)
                except Exception as e:
                    logger.warning("[%s] 変更JSONパース失敗: %s", session_id, e)
                break
            elif action == "REDESIGN":
                feedback = judgment.get("次への指示", "")
                plan = repo_plan_agent(session_id, llm, task, context, feedback)
            else:  # IMPROVE
                selected = [r for r in reviews_raw if r["役割"] in adopted_roles] or reviews_raw
                instruction = judgment.get("次への指示", "レビュー指摘を反映してください")
                changes_json_str = repo_improve_agent(
                    session_id, llm, changes_json_str, selected, instruction, context
                )
        else:
            try:
                final_changes = _parse_changes_json(changes_json_str)
            except Exception as e:
                logger.warning("[%s] 最終変更JSONパース失敗: %s", session_id, e)

        # 6. ファイルへ適用
        if final_changes:
            apply_results = repo_tools.apply_changes(repo_path, final_changes)
            push_event(session_id, "repo_applied", {
                "results": apply_results,
                "total": len(apply_results),
                "ok": sum(1 for r in apply_results if r["ok"]),
            })
            logger.info("[%s] %d ファイル変更を適用", session_id, len(apply_results))
        else:
            apply_results = []
            push_event(session_id, "repo_applied", {"results": [], "total": 0, "ok": 0})

        log.final_code = changes_json_str
        log.status = "done"
        log.save()

        push_event(session_id, "session_done", {
            "quality_history": log.quality_history,
            "final_code": changes_json_str,
            "iterations": len(log.iterations),
            "apply_results": apply_results,
        })
        logger.info("[%s] リポジトリセッション完了 (%d iterations)", session_id, len(log.iterations))

    except SessionStopRequested:
        log.status = "stopped"
        log.save()
        logger.info("[%s] セッション停止（ユーザーリクエスト）", session_id)
        push_event(session_id, "session_stopped", {"session_id": session_id})

    except ValueError as e:
        log.status = "error"
        log.save()
        logger.error("[%s] バリデーションエラー: %s", session_id, e)
        push_event(session_id, "error", {"message": str(e)})

    except Exception as e:
        log.status = "error"
        log.save()
        logger.exception("[%s] セッションエラー: %s", session_id, e)
        push_event(session_id, "error", {"message": str(e)})

    finally:
        threading.Timer(10.0, cleanup, args=(session_id,)).start()
