"""Role: Phase 4 unit tests verifying Streamlit UI helpers, status pills, table formatting, and scorecard loading."""

from __future__ import annotations

from pathlib import Path

from agent import AgentRunResult
from app import (
    STARTER_PROMPTS,
    _serialize_result,
    build_pill_bar_html,
    load_benchmark_data,
    rows_to_records,
)


def test_rows_to_records_maps_and_deduplicates_columns() -> None:
    """Ensure `rows_to_records` converts tuples cleanly and disambiguates duplicate column names."""
    assert rows_to_records([], [(1,)]) == []
    assert rows_to_records(["id"], []) == []

    records = rows_to_records(["id", "id", "title"], [(1, 99, "Desk Lamp")])
    assert records == [{"id": 1, "id_2": 99, "title": "Desk Lamp"}]


def test_build_pill_bar_html_covers_read_write_and_blocked_states() -> None:
    """Ensure status pills reflect READ, paused WRITE, committed WRITE, and BLOCKED states."""
    read_html = build_pill_bar_html(
        {"query_kind": "READ", "status": "completed", "attempts": 1, "row_count": 5}
    )
    assert "READ · READ-ONLY TX" in read_html
    assert "1ST TRY" in read_html
    assert "5 ROW(S)" in read_html

    preview_html = build_pill_bar_html(
        {"query_kind": "WRITE", "status": "awaiting_approval", "attempts": 2}
    )
    assert "WRITE · DRY-RUN PREVIEW" in preview_html
    assert "SELF-HEALED (2 TRIES)" in preview_html

    commit_html = build_pill_bar_html(
        {"query_kind": "WRITE", "status": "completed", "attempts": 1, "committed_rows": 24}
    )
    assert "WRITE · COMMITTED" in commit_html
    assert "24 ROW(S) COMMITTED" in commit_html

    err_html = build_pill_bar_html({"query_kind": "FORBIDDEN", "status": "error", "attempts": 3})
    assert "BLOCKED / ERROR" in err_html


def test_load_benchmark_data_reads_valid_json_and_handles_missing(tmp_path: Path) -> None:
    """Ensure `load_benchmark_data` loads the Phase 3 scorecard and returns None on bad files."""
    live_report = load_benchmark_data()
    assert live_report is not None
    assert live_report["total_cases"] == 20

    assert load_benchmark_data(tmp_path / "missing.json") is None
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-valid-json", encoding="utf-8")
    assert load_benchmark_data(corrupt) is None


def test_serialize_result_and_starter_prompts_integrity() -> None:
    """Ensure `AgentRunResult` serialization keeps HITL metadata and starter prompts are populated."""
    assert len(STARTER_PROMPTS) == 4
    sample = AgentRunResult(
        status="awaiting_approval",
        question="Delete refunds",
        sql="DELETE FROM refunds",
        query_kind="WRITE",
        attempts=1,
        final_answer="Preview",
        columns=[],
        rows=[],
        row_count=0,
        preview_affected_rows=447,
        warnings=("DELETE has no WHERE clause.",),
        thread_id="thread-abc",
    )
    payload = _serialize_result(sample)
    assert payload["status"] == "awaiting_approval"
    assert payload["preview_affected_rows"] == 447
    assert payload["warnings"] == ["DELETE has no WHERE clause."]
    assert payload["thread_id"] == "thread-abc"
