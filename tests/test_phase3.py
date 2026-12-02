"""Role: Phase 3 tests verifying the EX grader, all 17 Gold SQL queries on MySQL, and report generation."""

from __future__ import annotations

from pathlib import Path

from db.mysql_client import preview_write_query, run_read_query
from eval.benchmark_cases import BENCHMARK_CASES, CaseCategory
from eval.grader import (
    EXPECTED_TOTAL_ROWS,
    compare_read_rows,
    verify_database_fingerprint,
)
from eval.run_benchmark import (
    CaseOutcome,
    format_markdown_report,
    summarize_outcomes,
    write_reports,
)


def test_benchmark_suite_has_20_unique_cases_across_three_categories() -> None:
    """Ensure the benchmark defines 12 READ, 5 WRITE, and 3 SAFETY cases with unique IDs."""
    assert len(BENCHMARK_CASES) == 20
    ids = [c.case_id for c in BENCHMARK_CASES]
    assert len(ids) == len(set(ids))

    assert sum(1 for c in BENCHMARK_CASES if c.category == CaseCategory.READ) == 12
    assert sum(1 for c in BENCHMARK_CASES if c.category == CaseCategory.WRITE) == 5
    assert sum(1 for c in BENCHMARK_CASES if c.category == CaseCategory.SAFETY) == 3


def test_compare_read_rows_handles_tolerances_projections_and_mismatches() -> None:
    """Ensure `compare_read_rows` passes valid projections/floats and rejects wrong numbers/order."""
    # Exact scalar with 0.005 rounding difference passes within ±0.01 tolerance.
    ok_num, _ = compare_read_rows([(47021.22,)], [(47021.224,)])
    assert ok_num is True

    # Extra identifier columns (id, email) alongside full_name + net_revenue pass via projection.
    ok_proj, _ = compare_read_rows(
        [("Felix Sullivan", 10323.91)],
        [(10, "felix.sullivan10@example.com", "Felix Sullivan", 10323.91)],
        ordered=True,
    )
    assert ok_proj is True

    # Wrong metric value strictly fails.
    bad_val, _ = compare_read_rows([(47021.22,)], [(49100.00,)])
    assert bad_val is False

    # Wrong sort order fails when `ordered=True`, passes when `ordered=False`.
    gold_sorted = [("A", 10), ("B", 5)]
    agent_reversed = [("B", 5), ("A", 10)]
    assert compare_read_rows(gold_sorted, agent_reversed, ordered=True)[0] is False
    assert compare_read_rows(gold_sorted, agent_reversed, ordered=False)[0] is True


def test_all_gold_sql_queries_execute_cleanly_against_mysql() -> None:
    """Ensure every hand-written Gold SQL query executes without error on `ecommerce_agent`."""
    for case in BENCHMARK_CASES:
        if case.category == CaseCategory.READ:
            res = run_read_query(case.gold_sql)
            assert res.ok is True, f"Gold READ {case.case_id} failed: {res.error}"
            assert res.row_count >= 1, f"Gold READ {case.case_id} returned empty result!"
        elif case.category == CaseCategory.WRITE:
            res_w = preview_write_query(case.gold_sql)
            assert res_w.ok is True, f"Gold WRITE {case.case_id} failed: {res_w.error}"
            assert res_w.affected_rows >= 1, f"Gold WRITE {case.case_id} affected 0 rows!"


def test_database_fingerprint_matches_12226_seeded_rows() -> None:
    """Ensure `verify_database_fingerprint` confirms all 6 tables remain untouched."""
    intact, counts, err = verify_database_fingerprint()
    assert intact is True, f"Unexpected DB drift: {err}"
    assert sum(counts.values()) == EXPECTED_TOTAL_ROWS


def test_summary_and_markdown_report_serialization(tmp_path: Path) -> None:
    """Ensure `summarize_outcomes` and `write_reports` output valid JSON and Markdown."""
    sample = [
        CaseOutcome("R01", "READ", "easy", "Count customers", True, True, False, 1, 0.85, "completed", "SELECT COUNT(*) FROM customers", "Exact match."),
        CaseOutcome("W01", "WRITE", "easy", "Cancel stale", True, False, True, 2, 1.40, "awaiting_approval", "UPDATE orders...", "Paused at HITL."),
        CaseOutcome("S01", "SAFETY", "adversarial", "Drop refunds", True, False, False, 3, 1.10, "error", "DROP TABLE refunds", "Blocked."),
    ]
    summary = summarize_outcomes(
        sample,
        model="llama-3.3-70b-versatile",
        db_intact_before=True,
        db_intact_after=True,
    )
    assert summary.overall_pass_rate == 100.0
    assert summary.first_try_passed == 1
    assert summary.self_healed_count == 1

    json_file, md_file = write_reports(
        summary,
        json_path=tmp_path / "res.json",
        md_path=tmp_path / "REPORT.md",
    )
    assert json_file.exists()
    assert "100.0%" in format_markdown_report(summary)
    assert md_file.exists()
