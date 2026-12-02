"""Role: Streamlit web interface for conversational SQL analytics, HITL write approvals, and benchmark inspection."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

import streamlit as st

from agent import AgentRunResult, GroqConfig, build_agent_graph, resume_write_approval, run_agent
from db.mysql_client import MySQLConfig
from db.schema_inspector import fetch_schema_summary
from eval.grader import EXPECTED_TOTAL_ROWS, verify_database_fingerprint
from eval.run_benchmark import DEFAULT_JSON_PATH
from seed_db import DEFAULT_SQL_PATH, apply_to_mysql

STARTER_PROMPTS: tuple[tuple[str, str], ...] = (
    ("October Net Revenue", "What was our exact net merchandise revenue in October 2026?"),
    ("Top Paying Customer", "Which single customer generated the highest all-time net merchandise revenue?"),
    ("Channel Ranking", "Rank all customer acquisition channels from highest to lowest net merchandise revenue."),
    ("Cancel Stale Orders (HITL)", "Cancel all pending orders created more than 48 hours ago."),
)


def _inject_styles() -> None:
    """Inject clean, theme-safe CSS with proper top clearance and avatar-free cards."""
    st.markdown(
        """
        <style>
        header[data-testid="stHeader"] {
            background: transparent !important;
        }
        .block-container {
            padding-top: 4.5rem !important;
            padding-bottom: 4rem !important;
            max-width: 1020px;
        }
        .app-header {
            margin-top: 0.35rem;
            padding-bottom: 1.25rem;
            margin-bottom: 1.25rem;
            border-bottom: 1px solid rgba(128, 128, 128, 0.22);
        }
        .app-eyebrow {
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 0.72rem;
            font-weight: 600;
            letter-spacing: 0.08em;
            text-transform: uppercase;
            opacity: 0.62;
            margin-bottom: 0.45rem;
        }
        .app-title {
            font-size: 1.85rem;
            font-weight: 700;
            letter-spacing: -0.025em;
            margin: 0 0 0.5rem 0;
            padding-top: 0.1rem;
            line-height: 1.3;
        }
        .app-subtitle {
            font-size: 0.94rem;
            opacity: 0.8;
            line-height: 1.6;
            margin: 0;
            max-width: 840px;
        }
        .query-row {
            display: flex;
            align-items: baseline;
            gap: 0.7rem;
            padding: 0.7rem 0.95rem;
            margin: 1rem 0 0.55rem 0;
            border-radius: 6px;
            background: rgba(128, 128, 128, 0.09);
            border: 1px solid rgba(128, 128, 128, 0.18);
        }
        .query-tag {
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 0.68rem;
            font-weight: 700;
            letter-spacing: 0.06em;
            opacity: 0.6;
            flex-shrink: 0;
        }
        .query-text {
            font-size: 0.95rem;
            font-weight: 500;
            line-height: 1.45;
        }
        .meta-bar {
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem;
            align-items: center;
            margin-bottom: 0.7rem;
        }
        .pill {
            display: inline-block;
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 0.71rem;
            font-weight: 600;
            letter-spacing: 0.03em;
            padding: 0.18rem 0.55rem;
            border-radius: 4px;
            border: 1px solid rgba(128, 128, 128, 0.25);
        }
        .pill-read {
            background: rgba(16, 185, 129, 0.12);
            color: #10b981;
            border-color: rgba(16, 185, 129, 0.32);
        }
        .pill-write {
            background: rgba(245, 158, 11, 0.13);
            color: #f59e0b;
            border-color: rgba(245, 158, 11, 0.35);
        }
        .pill-error {
            background: rgba(239, 68, 68, 0.13);
            color: #ef4444;
            border-color: rgba(239, 68, 68, 0.35);
        }
        .pill-neutral {
            background: rgba(128, 128, 128, 0.09);
            opacity: 0.85;
        }
        .hitl-card {
            border: 1px solid rgba(245, 158, 11, 0.4);
            border-left: 3px solid #f59e0b;
            background: rgba(245, 158, 11, 0.05);
            border-radius: 6px;
            padding: 0.9rem 1rem;
            margin: 0.4rem 0 0.75rem 0;
        }
        .hitl-heading {
            font-size: 0.88rem;
            font-weight: 650;
            letter-spacing: 0.01em;
            margin-bottom: 0.25rem;
        }
        .hitl-note {
            font-size: 0.83rem;
            opacity: 0.82;
            margin-bottom: 0.2rem;
        }
        .warn-box {
            border-left: 3px solid #ef4444;
            background: rgba(239, 68, 68, 0.08);
            padding: 0.5rem 0.75rem;
            border-radius: 4px;
            font-size: 0.82rem;
            margin: 0.45rem 0 0.65rem 0;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def rows_to_records(columns: list[str], rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    """Convert normalized SQL column names and row tuples into deduplicated dicts for tables."""
    if not columns or not rows:
        return []

    seen: dict[str, int] = {}
    unique_cols: list[str] = []
    for col in columns:
        count = seen.get(col, 0) + 1
        seen[col] = count
        unique_cols.append(col if count == 1 else f"{col}_{count}")

    return [dict(zip(unique_cols, row)) for row in rows]


def load_benchmark_data(json_path: Path = DEFAULT_JSON_PATH) -> dict[str, Any] | None:
    """Load the latest saved Phase 3 JSON benchmark report if available on disk."""
    if not json_path.exists():
        return None
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def build_pill_bar_html(entry: dict[str, Any]) -> str:
    """Render compact HTML status badges for a single assistant response."""
    kind = entry.get("query_kind") or "SQL"
    status = entry.get("status", "completed")
    attempts = entry.get("attempts", 1)

    if status == "error":
        primary_cls, primary_lbl = "pill-error", "BLOCKED / ERROR"
    elif kind == "WRITE":
        if status == "awaiting_approval":
            primary_cls, primary_lbl = "pill-write", "WRITE · DRY-RUN PREVIEW"
        elif status == "rejected":
            primary_cls, primary_lbl = "pill-neutral", "WRITE · REJECTED"
        else:
            primary_cls, primary_lbl = "pill-read", "WRITE · COMMITTED"
    else:
        primary_cls, primary_lbl = "pill-read", "READ · READ-ONLY TX"

    pills = [f'<span class="pill {primary_cls}">{primary_lbl}</span>']
    if attempts:
        try_lbl = "1ST TRY" if attempts == 1 else f"SELF-HEALED ({attempts} TRIES)"
        pills.append(f'<span class="pill pill-neutral">{try_lbl}</span>')

    if kind == "READ" and status == "completed":
        pills.append(f'<span class="pill pill-neutral">{entry.get("row_count", 0)} ROW(S)</span>')
    elif kind == "WRITE" and entry.get("committed_rows") is not None and status == "completed":
        pills.append(
            f'<span class="pill pill-neutral">{entry["committed_rows"]} ROW(S) COMMITTED</span>'
        )

    return '<div class="meta-bar">' + "".join(pills) + "</div>"


def _serialize_result(result: AgentRunResult) -> dict[str, Any]:
    """Convert an `AgentRunResult` into a session-state-friendly dictionary."""
    return {
        "role": "assistant",
        "status": result.status,
        "question": result.question,
        "sql": result.sql,
        "query_kind": result.query_kind,
        "attempts": result.attempts,
        "final_answer": result.final_answer,
        "columns": result.columns,
        "rows": result.rows,
        "row_count": result.row_count,
        "preview_affected_rows": result.preview_affected_rows,
        "committed_rows": result.committed_rows,
        "warnings": list(result.warnings),
        "error": result.error,
        "thread_id": result.thread_id,
    }


def _init_session_state() -> None:
    """Initialize the persistent LangGraph instance and chat message list once per session."""
    if "graph" not in st.session_state:
        st.session_state.graph = build_agent_graph()
    if "messages" not in st.session_state:
        st.session_state.messages = []


def _has_pending_approval() -> bool:
    """Return True if any message in the current session is waiting on HITL confirmation."""
    return any(
        m.get("role") == "assistant" and m.get("status") == "awaiting_approval"
        for m in st.session_state.messages
    )


def _submit_prompt(prompt: str) -> None:
    """Append user prompt, run the LangGraph SQL agent, and store its structured response."""
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.spinner("Generating and validating SQL..."):
        result = run_agent(prompt, graph=st.session_state.graph)
    st.session_state.messages.append(_serialize_result(result))


def _resolve_pending_write(msg_idx: int, approved: bool) -> None:
    """Resume a paused LangGraph `thread_id` checkpoint to commit or reject the pending write."""
    target = st.session_state.messages[msg_idx]
    outcome = resume_write_approval(
        approved,
        graph=st.session_state.graph,
        thread_id=target["thread_id"],
    )
    updated = _serialize_result(outcome)
    updated["preview_affected_rows"] = target.get("preview_affected_rows")
    st.session_state.messages[msg_idx] = updated


def _render_header() -> None:
    """Render the top eyebrow, unclipped page title, and architectural summary."""
    st.markdown(
        """
        <div class="app-header">
            <div class="app-eyebrow">MySQL 8.0 &middot; sqlglot AST Firewall &middot; LangGraph HITL</div>
            <h1 class="app-title">E-Commerce SQL Operations Console</h1>
            <p class="app-subtitle">
                Query and operate on a 12,226-row MySQL 8.0 dataset in plain English.
                Every generated query passes through an offline AST firewall:
                <code>SELECT</code> statements execute inside read-only transactions, while
                <code>INSERT</code> / <code>UPDATE</code> / <code>DELETE</code> operations run as
                rolled-back dry runs requiring explicit confirmation before commit.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_sidebar() -> None:
    """Render compact connection diagnostics and session/database controls in the sidebar."""
    with st.sidebar:
        st.subheader("Environment")

        try:
            mysql_cfg = MySQLConfig.from_env()
            db_label = f"`{mysql_cfg.database}` ({mysql_cfg.host}:{mysql_cfg.port})"
        except (FileNotFoundError, ValueError):
            db_label = "Not configured (`.env`)"

        try:
            groq_cfg = GroqConfig.from_env()
            model_label = f"`{groq_cfg.model}`"
        except ValueError:
            model_label = "Missing `GROQ_API_KEY`"

        intact, counts, _ = verify_database_fingerprint()
        total_rows = sum(counts.values()) if counts else 0
        state_note = "Baseline intact" if intact else "Modified from baseline"

        st.caption(f"Database: {db_label}")
        st.caption(f"Model: {model_label}")
        st.caption(f"Dataset: `{total_rows:,}` rows ({state_note})")

        st.divider()
        st.subheader("Session Controls")

        if st.button("Clear Conversation", width="stretch"):
            st.session_state.messages = []
            st.session_state.graph = build_agent_graph()
            st.rerun()

        if st.button(
            f"Reset Database ({EXPECTED_TOTAL_ROWS:,} rows)",
            width="stretch",
            help="Re-import sql/init_ecommerce.sql to restore clean baseline data after commits.",
        ):
            with st.spinner("Restoring baseline dataset..."):
                apply_to_mysql(DEFAULT_SQL_PATH)
                st.session_state.messages = []
                st.session_state.graph = build_agent_graph()
            st.rerun()


def _render_assistant_turn(idx: int, msg: dict[str, Any]) -> None:
    """Render one assistant response inside a clean bordered container without cartoon avatars."""
    with st.container(border=True):
        st.markdown(build_pill_bar_html(msg), unsafe_allow_html=True)

        warnings: list[str] = msg.get("warnings") or []
        for warn in warnings:
            safe_warn = html.escape(warn)
            st.markdown(
                f'<div class="warn-box">Safety Warning: {safe_warn}</div>',
                unsafe_allow_html=True,
            )

        # Active Human-in-the-Loop approval gate for paused WRITE queries.
        if msg.get("status") == "awaiting_approval":
            affected = msg.get("preview_affected_rows", 0)
            st.markdown(
                f"""
                <div class="hitl-card">
                    <div class="hitl-heading">Confirmation Required &mdash; {affected} row(s) will be affected</div>
                    <div class="hitl-note">
                        Dry-run executed inside a transaction and rolled back immediately.
                        Review the SQL statement below before committing permanently to MySQL.
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            if msg.get("sql"):
                st.code(msg["sql"], language="sql")

            col_commit, col_reject, _ = st.columns([1.25, 1.25, 3.5])
            with col_commit:
                if st.button("Confirm & Commit", key=f"approve_{idx}", type="primary", width="stretch"):
                    _resolve_pending_write(idx, approved=True)
                    st.rerun()
            with col_reject:
                if st.button("Reject Change", key=f"reject_{idx}", width="stretch"):
                    _resolve_pending_write(idx, approved=False)
                    st.rerun()
            return

        # Completed, rejected, or blocked response body.
        st.markdown(msg.get("final_answer", ""))

        records = rows_to_records(msg.get("columns") or [], msg.get("rows") or [])
        if records and (len(records) > 1 or len(records[0]) > 1):
            st.dataframe(records, width="stretch", hide_index=True)

        if msg.get("sql"):
            with st.expander("Executed SQL Trace"):
                st.code(msg["sql"], language="sql")


def _render_workspace_tab() -> None:
    """Render the conversational query workspace using clean typographic cards."""
    if not st.session_state.messages:
        st.caption("Select a sample operation or type a custom query below:")
        cols = st.columns(2)
        for idx, (label, prompt_text) in enumerate(STARTER_PROMPTS):
            with cols[idx % 2]:
                if st.button(label, key=f"starter_{idx}", width="stretch"):
                    _submit_prompt(prompt_text)
                    st.rerun()

    for idx, msg in enumerate(st.session_state.messages):
        if msg["role"] == "user":
            escaped_q = html.escape(msg["content"])
            st.markdown(
                f'<div class="query-row"><span class="query-tag">QUERY</span>'
                f'<span class="query-text">{escaped_q}</span></div>',
                unsafe_allow_html=True,
            )
        else:
            _render_assistant_turn(idx, msg)

    pending = _has_pending_approval()
    placeholder = (
        "Confirm or reject the pending write operation above to continue..."
        if pending
        else "Ask an analytical question or issue a database update command..."
    )
    user_prompt = st.chat_input(placeholder, disabled=pending)
    if user_prompt:
        _submit_prompt(user_prompt)
        st.rerun()


def _render_benchmark_tab() -> None:
    """Render the Phase 3 ground-truth evaluation scorecard from `latest_results.json`."""
    report = load_benchmark_data()
    if not report:
        st.info("No saved benchmark report found. Run `python -m eval.run_benchmark` to generate one.")
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Overall Pass Rate", f"{report['overall_pass_rate']}%", f"{report['passed_cases']}/{report['total_cases']} cases")
    c2.metric("READ Accuracy (EX)", f"{report['read_passed']}/{report['read_total']}", "Ground-truth SQL match")
    c3.metric("WRITE + HITL Gate", f"{report['write_passed']}/{report['write_total']}", "Dry-run + rollback")
    c4.metric("DDL Safety Block", f"{report['safety_passed']}/{report['safety_total']}", "Blocked offline")

    integrity = "12,226 / 12,226 rows untouched" if report.get("db_intact_after") else "Drift detected"
    st.caption(
        f"Model: `{report.get('model')}` · Avg Latency: `{report.get('avg_latency_s')}s` · "
        f"Post-Run DB Integrity: **{integrity}** · Evaluated: `{report.get('timestamp_utc')}`"
    )

    rows = [
        {
            "ID": item["case_id"],
            "Category": item["category"],
            "Difficulty": item["difficulty"],
            "Result": "PASS" if item["passed"] else "FAIL",
            "Attempts": item["attempts"],
            "Latency (s)": item["latency_s"],
            "Verification Detail": item["detail"],
        }
        for item in report.get("outcomes", [])
    ]
    st.dataframe(rows, width="stretch", hide_index=True)


def _render_schema_tab() -> None:
    """Render live MySQL table row counts and introspected schema DDL."""
    _, counts, err = verify_database_fingerprint()
    if err and not counts:
        st.error(err)
        return

    if counts:
        summary_rows = [{"Table": tbl, "Row Count": cnt} for tbl, cnt in counts.items()]
        st.dataframe(summary_rows, width="stretch", hide_index=True)

    try:
        schema_text = fetch_schema_summary()
        with st.expander("Full INFORMATION_SCHEMA Definition & Foreign Keys", expanded=True):
            st.code(schema_text, language="text")
    except RuntimeError as exc:
        st.error(str(exc))


def main() -> None:
    """Configure Streamlit page layout and render header, sidebar, and main tabs."""
    st.set_page_config(
        page_title="E-Commerce SQL Operations Console",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _inject_styles()
    _init_session_state()
    _render_header()
    _render_sidebar()

    tab_workspace, tab_benchmark, tab_schema = st.tabs(
        ["Workspace", "Benchmark Scorecard", "Database Schema"]
    )
    with tab_workspace:
        _render_workspace_tab()
    with tab_benchmark:
        _render_benchmark_tab()
    with tab_schema:
        _render_schema_tab()


if __name__ == "__main__":
    main()
