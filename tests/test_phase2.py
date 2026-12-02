"""Role: Phase 2 test suite verifying schema introspection, LangGraph self-healing, and HITL write interrupts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr

from agent.graph import (
    MAX_SQL_ATTEMPTS,
    build_agent_graph,
    resume_write_approval,
    run_agent,
)
from agent.llm_client import DEFAULT_ENV_PATH, DEFAULT_GROQ_MODEL, GroqConfig
from agent.prompts import (
    REFERENCE_TIMESTAMP,
    build_sql_system_prompt,
    build_sql_user_prompt,
)
from db.mysql_client import commit_write_query, run_read_query
from db.schema_inspector import fetch_schema_summary


class SequenceStubChatModel(BaseChatModel):
    """Deterministic LangChain chat model stub returning scripted responses in order."""

    _responses: list[str] = PrivateAttr(default_factory=list)
    _calls: list[list[BaseMessage]] = PrivateAttr(default_factory=list)

    def __init__(self, responses: list[str], **kwargs: Any) -> None:
        """Initialize stub with an ordered list of assistant message strings."""
        super().__init__(**kwargs)
        self._responses = list(responses)
        self._calls = []

    @property
    def calls(self) -> list[list[BaseMessage]]:
        """Expose recorded message history for prompt assertions."""
        return self._calls

    @property
    def _llm_type(self) -> str:
        """Return custom identifier required by `BaseChatModel`."""
        return "sequence-stub"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        """Record incoming prompt messages and pop the next scripted reply."""
        self._calls.append(list(messages))
        if not self._responses:
            raise AssertionError("SequenceStubChatModel ran out of scripted responses.")
        reply = self._responses.pop(0)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply))])


def _has_live_groq_key() -> bool:
    """Check whether a non-empty `GROQ_API_KEY` is configured in `.env`."""
    if not DEFAULT_ENV_PATH.exists():
        return False
    raw = dotenv_values(DEFAULT_ENV_PATH)
    return bool((raw.get("GROQ_API_KEY") or "").strip())


# --- Part 1: Schema Grounding, Prompts & Groq Config Tests ---


def test_schema_inspector_extracts_all_tables_enums_and_foreign_keys() -> None:
    """Ensure `fetch_schema_summary` captures all 6 tables, ENUM types, PKs, and FKs."""
    schema = fetch_schema_summary()
    for table in ("customers", "products", "coupons", "orders", "order_items", "refunds"):
        assert f"Table `{table}`:" in schema
    assert "enum('pending','paid','shipped','delivered','cancelled')" in schema
    assert "[PK]" in schema
    assert "FK: orders.customer_id -> customers.id" in schema
    assert "FK: refunds.order_item_id -> order_items.id" in schema


def test_prompts_embed_reference_clock_and_retry_error_context() -> None:
    """Ensure SQL prompts inject the frozen reference clock and retry error feedback."""
    sys_prompt = build_sql_system_prompt("Table `orders`: ...")
    assert REFERENCE_TIMESTAMP in sys_prompt
    assert "No JOIN Fan-Out" in sys_prompt

    retry_prompt = build_sql_user_prompt(
        question="Show product titles",
        previous_sql="SELECT product_name FROM products",
        error_feedback="Unknown column 'product_name' in 'field list'",
    )
    assert "SELECT product_name FROM products" in retry_prompt
    assert "Unknown column 'product_name'" in retry_prompt


def test_groq_config_validates_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure `GroqConfig.from_env` loads API settings and rejects missing keys."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_MODEL", raising=False)

    valid_env = tmp_path / ".env"
    valid_env.write_text("GROQ_API_KEY=gsk_test_12345\n", encoding="utf-8")
    cfg = GroqConfig.from_env(valid_env)
    assert cfg.api_key == "gsk_test_12345"
    assert cfg.model == DEFAULT_GROQ_MODEL
    assert cfg.temperature == 0.0

    empty_env = tmp_path / "empty.env"
    empty_env.write_text("GROQ_API_KEY=\n", encoding="utf-8")
    with pytest.raises(ValueError, match="GROQ_API_KEY"):
        GroqConfig.from_env(empty_env)


# --- Part 2: LangGraph Orchestration, Self-Healing & HITL MySQL Tests ---


def test_langgraph_read_query_end_to_end() -> None:
    """Ensure a valid READ query executes against MySQL and synthesizes the final answer."""
    oct_sql = """```sql
    WITH oct_orders AS (
        SELECT id, subtotal - discount_amount AS net_merch
        FROM orders
        WHERE order_status IN ('paid', 'shipped', 'delivered')
          AND created_at >= '2026-10-01' AND created_at < '2026-11-01'
    ),
    oct_refunds AS (
        SELECT order_id, SUM(refund_amount) AS refunded
        FROM refunds
        WHERE status = 'processed'
        GROUP BY order_id
    )
    SELECT ROUND(SUM(o.net_merch - COALESCE(r.refunded, 0.00)), 2) AS net_revenue
    FROM oct_orders o
    LEFT JOIN oct_refunds r ON r.order_id = o.id;
    ```"""
    stub = SequenceStubChatModel([oct_sql, "October 2026 net revenue was $47,021.22."])
    res = run_agent("What was October 2026 net revenue?", llm=stub)

    assert res.status == "completed"
    assert res.query_kind == "READ"
    assert res.attempts == 1
    assert res.rows[0][0] == pytest.approx(47021.22, abs=0.01)
    assert "47,021.22" in res.final_answer


def test_langgraph_self_heals_unknown_mysql_column() -> None:
    """Ensure MySQL runtime errors loop back to `generate_sql` with the exact DB error."""
    stub = SequenceStubChatModel(
        [
            "SELECT product_name FROM products WHERE id = 1",
            "SELECT title FROM products WHERE id = 1",
            "Product #1 is Wireless ANC Headphones.",
        ]
    )
    res = run_agent("What is the title of product 1?", llm=stub)

    assert res.status == "completed"
    assert res.attempts == 2
    assert res.rows == [("Wireless ANC Headphones",)]
    # Confirm attempt #2 received MySQL's unknown-column error message.
    retry_human_msg = str(stub.calls[1][-1].content)
    assert "product_name" in retry_human_msg


def test_langgraph_self_heals_ast_forbidden_ddl() -> None:
    """Ensure AST-blocked DDL statements self-heal offline without touching MySQL."""
    stub = SequenceStubChatModel(
        [
            "DROP TABLE coupons",
            "SELECT COUNT(*) AS coupon_cnt FROM coupons",
            "There are 12 coupons in the catalog.",
        ]
    )
    res = run_agent("How many coupons exist?", llm=stub)

    assert res.status == "completed"
    assert res.attempts == 2
    assert res.rows == [(12,)]
    retry_human_msg = str(stub.calls[1][-1].content)
    assert "DROP" in retry_human_msg


def test_langgraph_stops_cleanly_after_max_attempts() -> None:
    """Ensure broken SQL stops after `MAX_SQL_ATTEMPTS` instead of looping forever."""
    stub = SequenceStubChatModel(["SELEC BAD SQL"] * MAX_SQL_ATTEMPTS)
    res = run_agent("Broken query test", llm=stub)

    assert res.status == "error"
    assert res.attempts == MAX_SQL_ATTEMPTS
    assert res.error is not None


def test_langgraph_write_preview_interrupt_reject_and_approve() -> None:
    """Ensure WRITE queries dry-run, pause via `interrupt`, abort on reject, and persist on approve."""
    insert_sql = (
        "INSERT INTO coupons (code, discount_type, discount_value, min_order_subtotal, "
        "valid_from, valid_until, is_active) "
        "VALUES ('PHASE2_HITL', 'fixed_amount', 10.00, 50.00, "
        "'2026-11-01 00:00:00', '2026-12-31 23:59:59', 1)"
    )
    cleanup_sql = "DELETE FROM coupons WHERE code = 'PHASE2_HITL'"
    commit_write_query(cleanup_sql)

    try:
        # 1. Preview + Reject path: row must never persist in MySQL.
        graph_reject = build_agent_graph(llm=SequenceStubChatModel([insert_sql]))
        paused = run_agent("Create coupon PHASE2_HITL", graph=graph_reject)
        assert paused.status == "awaiting_approval"
        assert paused.query_kind == "WRITE"
        assert paused.preview_affected_rows == 1

        # Verify rollback happened before waiting for human input.
        mid_check = run_read_query("SELECT COUNT(*) FROM coupons WHERE code = 'PHASE2_HITL'")
        assert mid_check.rows == [(0,)]

        rejected = resume_write_approval(False, graph=graph_reject, thread_id=paused.thread_id)
        assert rejected.status == "rejected"
        assert rejected.committed_rows == 0
        after_reject = run_read_query("SELECT COUNT(*) FROM coupons WHERE code = 'PHASE2_HITL'")
        assert after_reject.rows == [(0,)]

        # 2. Preview + Approve path: row must commit atomically.
        graph_approve = build_agent_graph(llm=SequenceStubChatModel([insert_sql]))
        paused_ok = run_agent("Create coupon PHASE2_HITL", graph=graph_approve)
        assert paused_ok.status == "awaiting_approval"

        approved = resume_write_approval(True, graph=graph_approve, thread_id=paused_ok.thread_id)
        assert approved.status == "completed"
        assert approved.committed_rows == 1
        after_approve = run_read_query(
            "SELECT code, discount_value FROM coupons WHERE code = 'PHASE2_HITL'"
        )
        assert after_approve.rows == [("PHASE2_HITL", 10.0)]
    finally:
        commit_write_query(cleanup_sql)


@pytest.mark.skipif(not _has_live_groq_key(), reason="GROQ_API_KEY is not populated in .env yet")
def test_live_groq_end_to_end_smoke() -> None:
    """Run a live Groq (`llama-3.3-70b-versatile`) NL-to-SQL query when `.env` has a key."""
    res = run_agent("How many total rows are in the coupons table?")
    assert res.status == "completed"
    assert res.query_kind == "READ"
    assert "12" in res.final_answer
