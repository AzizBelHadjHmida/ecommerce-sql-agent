"""Role: LangGraph state machine orchestrating NL-to-SQL, AST validation, self-healing, and MySQL execution."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt

from agent.llm_client import get_chat_llm
from agent.prompts import (
    build_answer_prompts,
    build_sql_system_prompt,
    build_sql_user_prompt,
)
from db.mysql_client import (
    MySQLConfig,
    commit_write_query,
    preview_write_query,
    run_read_query,
)
from db.schema_inspector import fetch_schema_summary
from safety.sql_guard import QueryKind, validate_sql

MAX_SQL_ATTEMPTS = 3

RunStatus = Literal["completed", "awaiting_approval", "rejected", "error"]


class AgentState(TypedDict, total=False):
    """Mutable workflow state passed across LangGraph nodes."""

    question: str
    schema_context: str
    generated_sql: str
    query_kind: str
    warnings: list[str]
    attempts: int
    last_error: str | None
    columns: list[str]
    rows: list[tuple[Any, ...]]
    row_count: int
    preview_affected_rows: int | None
    committed_rows: int | None
    approval_status: Literal["pending", "approved", "rejected"] | None
    status: RunStatus
    final_answer: str


@dataclass(frozen=True)
class AgentRunResult:
    """Immutable outcome returned by `run_agent` and `resume_write_approval`."""

    status: RunStatus
    question: str
    sql: str
    query_kind: str
    attempts: int
    final_answer: str
    columns: list[str]
    rows: list[tuple[Any, ...]]
    row_count: int
    preview_affected_rows: int | None = None
    committed_rows: int | None = None
    warnings: tuple[str, ...] = ()
    error: str | None = None
    thread_id: str = ""


def _extract_text(content: Any) -> str:
    """Normalize LangChain message content into a stripped string."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in content
        ]
        return "\n".join(parts).strip()
    return str(content).strip()


def _format_write_preview_message(sql: str, affected_rows: int, warnings: list[str]) -> str:
    """Format a human-readable summary of a rolled-back WRITE dry run."""
    lines = [
        f"Dry-run preview complete (rolled back): {affected_rows} row(s) would be affected.",
        f"SQL: {sql}",
    ]
    if warnings:
        lines.append("Warnings: " + " | ".join(warnings))
    lines.append("Awaiting user confirmation before committing.")
    return "\n".join(lines)


def build_agent_graph(
    llm: BaseChatModel | None = None,
    mysql_config: MySQLConfig | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Compile the Phase 2 LangGraph workflow with self-healing retries and HITL interrupts."""
    model_cache: BaseChatModel | None = llm

    def _get_model() -> BaseChatModel:
        """Lazily resolve the configured Groq model when no custom LLM was injected."""
        nonlocal model_cache
        if model_cache is None:
            model_cache = get_chat_llm()
        return model_cache

    def load_schema(state: AgentState) -> dict[str, Any]:
        """Introspect live MySQL schema metadata once per run."""
        if state.get("schema_context"):
            return {}
        try:
            summary = fetch_schema_summary(config=mysql_config)
            return {"schema_context": summary}
        except (RuntimeError, FileNotFoundError, ValueError) as exc:
            err = str(exc)
            return {
                "last_error": err,
                "status": "error",
                "final_answer": f"Schema introspection failed: {err}",
            }

    def generate_sql(state: AgentState) -> dict[str, Any]:
        """Call the LLM to generate (or self-heal) a single MySQL 8.0 statement."""
        attempt = state.get("attempts", 0) + 1
        sys_prompt = build_sql_system_prompt(state["schema_context"])
        usr_prompt = build_sql_user_prompt(
            question=state["question"],
            previous_sql=state.get("generated_sql") if attempt > 1 else None,
            error_feedback=state.get("last_error") if attempt > 1 else None,
        )
        response = _get_model().invoke(
            [SystemMessage(content=sys_prompt), HumanMessage(content=usr_prompt)]
        )
        return {
            "generated_sql": _extract_text(response.content),
            "attempts": attempt,
            "last_error": None,
        }

    def validate_query(state: AgentState) -> dict[str, Any]:
        """Run the Phase 1 sqlglot AST firewall to classify and sanitize the generated SQL."""
        check = validate_sql(state.get("generated_sql", ""))
        clean_or_raw = check.clean_sql or state.get("generated_sql", "")
        if not check.valid:
            return {
                "generated_sql": clean_or_raw,
                "query_kind": check.kind.value,
                "warnings": list(check.warnings),
                "last_error": check.error,
            }
        return {
            "generated_sql": check.clean_sql,
            "query_kind": check.kind.value,
            "warnings": list(check.warnings),
            "last_error": None,
        }

    def execute_read(state: AgentState) -> dict[str, Any]:
        """Execute a validated SELECT query inside a MySQL READ ONLY transaction."""
        res = run_read_query(state["generated_sql"], config=mysql_config)
        if not res.ok:
            return {"last_error": res.error}
        return {
            "columns": res.columns,
            "rows": res.rows,
            "row_count": res.row_count,
            "last_error": None,
        }

    def synthesize_answer(state: AgentState) -> dict[str, Any]:
        """Convert normalized SELECT rows into a grounded natural-language business answer."""
        sys_prompt, usr_prompt = build_answer_prompts(
            question=state["question"],
            sql=state["generated_sql"],
            columns=state.get("columns", []),
            rows=state.get("rows", []),
            warnings=state.get("warnings", []),
        )
        response = _get_model().invoke(
            [SystemMessage(content=sys_prompt), HumanMessage(content=usr_prompt)]
        )
        return {
            "final_answer": _extract_text(response.content),
            "status": "completed",
        }

    def preview_write(state: AgentState) -> dict[str, Any]:
        """Dry-run a WRITE statement inside a MySQL transaction and immediately ROLLBACK."""
        res = preview_write_query(state["generated_sql"], config=mysql_config)
        if not res.ok:
            return {"last_error": res.error}
        warnings = state.get("warnings", [])
        return {
            "preview_affected_rows": res.affected_rows,
            "approval_status": "pending",
            "status": "awaiting_approval",
            "final_answer": _format_write_preview_message(
                state["generated_sql"], res.affected_rows, warnings
            ),
            "last_error": None,
        }

    def human_approval(state: AgentState) -> dict[str, Any]:
        """Pause graph execution via LangGraph `interrupt` until a human approves or rejects."""
        decision = interrupt(
            {
                "sql": state["generated_sql"],
                "affected_rows": state.get("preview_affected_rows", 0),
                "warnings": state.get("warnings", []),
            }
        )
        if bool(decision):
            return {"approval_status": "approved"}
        return {
            "approval_status": "rejected",
            "committed_rows": 0,
            "status": "rejected",
            "final_answer": "Write operation rejected by user. Zero rows were modified.",
        }

    def commit_write(state: AgentState) -> dict[str, Any]:
        """Execute and atomically COMMIT a human-approved WRITE query."""
        res = commit_write_query(state["generated_sql"], config=mysql_config)
        if not res.ok:
            return {
                "last_error": res.error,
                "committed_rows": 0,
                "status": "error",
                "final_answer": f"Commit failed and rolled back: {res.error}",
            }
        return {
            "committed_rows": res.committed_rows,
            "status": "completed",
            "final_answer": f"Write committed successfully ({res.committed_rows} row(s) affected).",
        }

    def handle_error(state: AgentState) -> dict[str, Any]:
        """Format terminal error state once self-healing retries are exhausted."""
        err = state.get("last_error") or "Unknown SQL execution error."
        tries = state.get("attempts", 0)
        return {
            "status": "error",
            "final_answer": f"Failed after {tries} attempt(s): {err}",
        }

    def route_after_schema(state: AgentState) -> str:
        """Abort immediately if MySQL schema introspection failed."""
        return "handle_error" if state.get("status") == "error" else "generate_sql"

    def route_after_validation(state: AgentState) -> str:
        """Route valid queries by kind, or loop back to `generate_sql` on AST errors."""
        if state.get("last_error"):
            return "generate_sql" if state.get("attempts", 0) < MAX_SQL_ATTEMPTS else "handle_error"
        if state.get("query_kind") == QueryKind.READ.value:
            return "execute_read"
        return "preview_write"

    def route_after_read(state: AgentState) -> str:
        """Synthesize answer on success, or self-heal on MySQL read errors."""
        if state.get("last_error"):
            return "generate_sql" if state.get("attempts", 0) < MAX_SQL_ATTEMPTS else "handle_error"
        return "synthesize_answer"

    def route_after_preview(state: AgentState) -> str:
        """Pause for human approval on dry-run success, or self-heal on MySQL preview errors."""
        if state.get("last_error"):
            return "generate_sql" if state.get("attempts", 0) < MAX_SQL_ATTEMPTS else "handle_error"
        return "human_approval"

    def route_after_approval(state: AgentState) -> str:
        """Commit only when explicitly approved by the user."""
        return "commit_write" if state.get("approval_status") == "approved" else END

    # Wire nodes and conditional edges into the LangGraph state machine.
    builder = StateGraph(AgentState)
    builder.add_node("load_schema", load_schema)
    builder.add_node("generate_sql", generate_sql)
    builder.add_node("validate_query", validate_query)
    builder.add_node("execute_read", execute_read)
    builder.add_node("synthesize_answer", synthesize_answer)
    builder.add_node("preview_write", preview_write)
    builder.add_node("human_approval", human_approval)
    builder.add_node("commit_write", commit_write)
    builder.add_node("handle_error", handle_error)

    builder.add_edge(START, "load_schema")
    builder.add_conditional_edges("load_schema", route_after_schema)
    builder.add_edge("generate_sql", "validate_query")
    builder.add_conditional_edges("validate_query", route_after_validation)
    builder.add_conditional_edges("execute_read", route_after_read)
    builder.add_edge("synthesize_answer", END)
    builder.add_conditional_edges("preview_write", route_after_preview)
    builder.add_conditional_edges("human_approval", route_after_approval)
    builder.add_edge("commit_write", END)
    builder.add_edge("handle_error", END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())


def _state_to_result(state: Mapping[str, Any], thread_id: str) -> AgentRunResult:
    """Convert raw LangGraph state dictionary into an `AgentRunResult`."""
    return AgentRunResult(
        status=state.get("status", "error"),
        question=state.get("question", ""),
        sql=state.get("generated_sql", ""),
        query_kind=state.get("query_kind", ""),
        attempts=state.get("attempts", 0),
        final_answer=state.get("final_answer", ""),
        columns=list(state.get("columns", [])),
        rows=list(state.get("rows", [])),
        row_count=state.get("row_count", 0),
        preview_affected_rows=state.get("preview_affected_rows"),
        committed_rows=state.get("committed_rows"),
        warnings=tuple(state.get("warnings", [])),
        error=state.get("last_error"),
        thread_id=thread_id,
    )


def run_agent(
    question: str,
    *,
    graph: CompiledStateGraph | None = None,
    llm: BaseChatModel | None = None,
    mysql_config: MySQLConfig | None = None,
    thread_id: str | None = None,
) -> AgentRunResult:
    """Run a user question through the LangGraph SQL agent until completion or HITL pause."""
    compiled = graph or build_agent_graph(llm=llm, mysql_config=mysql_config)
    tid = thread_id or str(uuid.uuid4())
    config = {"configurable": {"thread_id": tid}}
    initial_state: AgentState = {
        "question": question,
        "attempts": 0,
        "columns": [],
        "rows": [],
        "row_count": 0,
        "warnings": [],
        "last_error": None,
    }
    final_state = compiled.invoke(initial_state, config=config)
    return _state_to_result(final_state, thread_id=tid)


def resume_write_approval(
    approved: bool,
    *,
    graph: CompiledStateGraph,
    thread_id: str,
) -> AgentRunResult:
    """Resume a paused WRITE workflow at `thread_id` to either commit or reject."""
    config = {"configurable": {"thread_id": thread_id}}
    final_state = graph.invoke(Command(resume=approved), config=config)
    return _state_to_result(final_state, thread_id=thread_id)
