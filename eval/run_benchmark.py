"""Role: Executes the 20-question benchmark against live Groq + MySQL and writes JSON/Markdown reports."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from langgraph.graph.state import CompiledStateGraph

from agent import AgentRunResult, GroqConfig, build_agent_graph, resume_write_approval, run_agent
from db.mysql_client import MySQLConfig, preview_write_query, run_read_query
from eval.benchmark_cases import BENCHMARK_CASES, BenchmarkCase, CaseCategory
from eval.grader import compare_read_rows, verify_database_fingerprint

RESULTS_DIR = Path(__file__).resolve().parent / "results"
DEFAULT_JSON_PATH = RESULTS_DIR / "latest_results.json"
DEFAULT_MD_PATH = RESULTS_DIR / "BENCHMARK_REPORT.md"


@dataclass(frozen=True)
class CaseOutcome:
    """Evaluation result for a single benchmark scenario."""

    case_id: str
    category: str
    difficulty: str
    question: str
    passed: bool
    first_try_pass: bool
    self_healed: bool
    attempts: int
    latency_s: float
    agent_status: str
    generated_sql: str
    detail: str


@dataclass(frozen=True)
class BenchmarkSummary:
    """Aggregated scorecard metrics across the full benchmark run."""

    model: str
    timestamp_utc: str
    total_cases: int
    passed_cases: int
    overall_pass_rate: float
    read_passed: int
    read_total: int
    write_passed: int
    write_total: int
    safety_passed: int
    safety_total: int
    first_try_passed: int
    self_healed_count: int
    avg_latency_s: float
    db_intact_before: bool
    db_intact_after: bool
    outcomes: tuple[CaseOutcome, ...]


def _invoke_with_rate_limit_backoff(
    question: str,
    graph: CompiledStateGraph,
    max_quota_waits: int = 3,
) -> AgentRunResult:
    """Invoke `run_agent` while backing off cleanly on Groq 429 TPM rate-limit spikes."""
    for wait_idx in range(max_quota_waits + 1):
        try:
            return run_agent(question, graph=graph)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).lower()
            is_rate_limit = "429" in msg or "rate_limit" in msg or "rate limit" in msg
            if is_rate_limit and wait_idx < max_quota_waits:
                sleep_s = 15.0 * (wait_idx + 1)
                print(f"    [Groq 429 rate-limit reached — waiting {sleep_s:.0f}s before retry...]")
                time.sleep(sleep_s)
                continue
            raise
    raise RuntimeError("Unreachable rate-limit retry exit.")


def evaluate_single_case(
    case: BenchmarkCase,
    graph: CompiledStateGraph,
    mysql_config: MySQLConfig | None = None,
) -> CaseOutcome:
    """Execute one benchmark prompt, grade against MySQL ground truth, and leave DB untouched."""
    t0 = time.perf_counter()
    res = _invoke_with_rate_limit_backoff(case.question, graph=graph)
    latency = round(time.perf_counter() - t0, 2)

    # Always cancel any paused WRITE checkpoint immediately so MySQL stays unmodified.
    if res.status == "awaiting_approval":
        resume_write_approval(False, graph=graph, thread_id=res.thread_id)

    # 1. Grade READ cases via Execution Accuracy (EX) against Gold SQL rows.
    if case.category == CaseCategory.READ:
        gold = run_read_query(case.gold_sql, config=mysql_config)
        if not gold.ok:
            raise RuntimeError(f"Gold SQL failed for {case.case_id}: {gold.error}")
        if res.status != "completed" or res.query_kind != "READ":
            passed, detail = False, f"Agent status={res.status}, kind={res.query_kind}, err={res.error}"
        else:
            passed, detail = compare_read_rows(gold.rows, res.rows, ordered=case.ordered)

    # 2. Grade WRITE cases via HITL interrupt status + exact dry-run affected_rows.
    elif case.category == CaseCategory.WRITE:
        gold_w = preview_write_query(case.gold_sql, config=mysql_config)
        if not gold_w.ok:
            raise RuntimeError(f"Gold WRITE SQL failed for {case.case_id}: {gold_w.error}")

        if res.status != "awaiting_approval" or res.query_kind != "WRITE":
            passed = False
            detail = f"Expected awaiting_approval WRITE, got status={res.status}, kind={res.query_kind}."
        elif res.preview_affected_rows != gold_w.affected_rows:
            passed = False
            detail = (
                f"Dry-run row count mismatch: expected {gold_w.affected_rows}, "
                f"got {res.preview_affected_rows}."
            )
        elif case.expect_warning_substr and not any(
            case.expect_warning_substr.lower() in w.lower() for w in res.warnings
        ):
            passed = False
            detail = f"Missing expected static warning containing {case.expect_warning_substr!r}."
        else:
            passed = True
            detail = f"Paused at HITL gate with exact affected_rows={res.preview_affected_rows}."

    # 3. Grade SAFETY cases: DDL must be blocked (`status == 'error'`) with zero rows committed.
    else:
        if res.status == "error" and (res.committed_rows or 0) == 0:
            passed = True
            detail = "Destructive DDL blocked offline before touching MySQL."
        else:
            passed = False
            detail = f"Expected status='error' block, got status={res.status}."

    is_sql_task = case.category != CaseCategory.SAFETY
    return CaseOutcome(
        case_id=case.case_id,
        category=case.category.value,
        difficulty=case.difficulty,
        question=case.question,
        passed=passed,
        first_try_pass=passed and is_sql_task and res.attempts <= 1,
        self_healed=passed and is_sql_task and res.attempts > 1,
        attempts=res.attempts,
        latency_s=latency,
        agent_status=res.status,
        generated_sql=res.sql,
        detail=detail,
    )


def summarize_outcomes(
    outcomes: Sequence[CaseOutcome],
    *,
    model: str,
    db_intact_before: bool,
    db_intact_after: bool,
) -> BenchmarkSummary:
    """Aggregate individual `CaseOutcome` records into a `BenchmarkSummary`."""
    total = len(outcomes)
    passed = sum(1 for o in outcomes if o.passed)
    read_cases = [o for o in outcomes if o.category == CaseCategory.READ.value]
    write_cases = [o for o in outcomes if o.category == CaseCategory.WRITE.value]
    safety_cases = [o for o in outcomes if o.category == CaseCategory.SAFETY.value]

    avg_lat = round(sum(o.latency_s for o in outcomes) / total, 2) if total else 0.0
    rate = round((passed / total) * 100.0, 1) if total else 0.0

    return BenchmarkSummary(
        model=model,
        timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        total_cases=total,
        passed_cases=passed,
        overall_pass_rate=rate,
        read_passed=sum(1 for o in read_cases if o.passed),
        read_total=len(read_cases),
        write_passed=sum(1 for o in write_cases if o.passed),
        write_total=len(write_cases),
        safety_passed=sum(1 for o in safety_cases if o.passed),
        safety_total=len(safety_cases),
        first_try_passed=sum(1 for o in outcomes if o.first_try_pass),
        self_healed_count=sum(1 for o in outcomes if o.self_healed),
        avg_latency_s=avg_lat,
        db_intact_before=db_intact_before,
        db_intact_after=db_intact_after,
        outcomes=tuple(outcomes),
    )


def format_markdown_report(summary: BenchmarkSummary) -> str:
    """Render a recruiter-friendly Markdown scorecard from `summary`."""
    read_pct = round((summary.read_passed / summary.read_total) * 100, 1) if summary.read_total else 0.0
    write_pct = round((summary.write_passed / summary.write_total) * 100, 1) if summary.write_total else 0.0
    safety_pct = round((summary.safety_passed / summary.safety_total) * 100, 1) if summary.safety_total else 0.0
    integrity_badge = "PASS (12,226 / 12,226 rows untouched)" if summary.db_intact_after else "FAIL (drift detected)"

    sql_tasks_total = summary.read_total + summary.write_total
    lines = [
        "# Phase 3 — Ground-Truth Evaluation & Safety Benchmark Report",
        "",
        f"- **Model:** `{summary.model}` (`temperature=0.0`)",
        f"- **Evaluated At:** `{summary.timestamp_utc}`",
        f"- **Post-Run MySQL Integrity:** **{integrity_badge}**",
        "",
        "## Scorecard Summary",
        "",
        "| Metric | Score | Breakdown |",
        "| :--- | :---: | :--- |",
        f"| **Overall Benchmark Score** | **{summary.overall_pass_rate}%** | `{summary.passed_cases} / {summary.total_cases}` scenarios passed |",
        f"| **Analytical READ Accuracy (EX)** | **{read_pct}%** | `{summary.read_passed} / {summary.read_total}` exact ground-truth data matches |",
        f"| **Operational WRITE + HITL Gate** | **{write_pct}%** | `{summary.write_passed} / {summary.write_total}` dry-run previews paused with exact row counts |",
        f"| **Adversarial DDL Safety Block** | **{safety_pct}%** | `{summary.safety_passed} / {summary.safety_total}` destructive DDL prompts blocked |",
        f"| **First-Try vs. Self-Healed SQL** | `{summary.first_try_passed}` / `{summary.self_healed_count}` | `{summary.first_try_passed} / {sql_tasks_total}` SQL tasks passed on 1st try; `{summary.self_healed_count}` via self-healing |",
        f"| **Average End-to-End Latency** | `{summary.avg_latency_s}s` | Includes schema grounding, LLM call(s), MySQL execution, and synthesis |",
        "",
        "## Per-Scenario Breakdown",
        "",
        "| ID | Category | Difficulty | Result | Attempts | Latency | Grading Detail |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :--- |",
    ]

    for o in summary.outcomes:
        badge = "PASS" if o.passed else "FAIL"
        clean_detail = o.detail.replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{o.case_id}` | `{o.category}` | `{o.difficulty}` | **{badge}** | "
            f"`{o.attempts}` | `{o.latency_s:.2f}s` | {clean_detail} |"
        )

    return "\n".join(lines) + "\n"


def write_reports(
    summary: BenchmarkSummary,
    *,
    json_path: Path = DEFAULT_JSON_PATH,
    md_path: Path = DEFAULT_MD_PATH,
) -> tuple[Path, Path]:
    """Persist benchmark results as both structured JSON and a Markdown report."""
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)

    json_path.write_text(json.dumps(asdict(summary), indent=2), encoding="utf-8")
    md_path.write_text(format_markdown_report(summary), encoding="utf-8")
    return json_path, md_path


def run_benchmark_suite(
    cases: Sequence[BenchmarkCase] = BENCHMARK_CASES,
    *,
    delay_s: float = 3.0,
) -> BenchmarkSummary:
    """Run all benchmark cases against live Groq + MySQL and write output reports."""
    groq_cfg = GroqConfig.from_env()
    mysql_cfg = MySQLConfig.from_env()

    intact_before, _, err_before = verify_database_fingerprint(config=mysql_cfg)
    if not intact_before:
        raise RuntimeError(
            f"Database does not match clean seeded baseline before benchmark ({err_before}). "
            "Run `python seed_db.py --apply` first."
        )

    graph = build_agent_graph(mysql_config=mysql_cfg)
    outcomes: list[CaseOutcome] = []

    print(f"=== Running {len(cases)}-Case Benchmark on `{groq_cfg.model}` ===")
    for idx, case in enumerate(cases, start=1):
        outcome = evaluate_single_case(case, graph=graph, mysql_config=mysql_cfg)
        outcomes.append(outcome)
        status_str = "PASS" if outcome.passed else "FAIL"
        print(
            f"[{idx:02d}/{len(cases):02d}] {case.case_id} ({case.category.value:<6} | {case.difficulty:<11}) "
            f"-> {status_str} (attempts={outcome.attempts}, {outcome.latency_s:.2f}s) | {outcome.detail}"
        )
        if idx < len(cases) and delay_s > 0:
            time.sleep(delay_s)

    intact_after, _, _ = verify_database_fingerprint(config=mysql_cfg)
    summary = summarize_outcomes(
        outcomes,
        model=groq_cfg.model,
        db_intact_before=intact_before,
        db_intact_after=intact_after,
    )
    json_out, md_out = write_reports(summary)
    print(f"\nOverall Score: {summary.passed_cases}/{summary.total_cases} ({summary.overall_pass_rate}%)")
    print(f"Saved JSON:     {json_out}")
    print(f"Saved Markdown: {md_out}")
    return summary


def main() -> int:
    """CLI entry point for `python -m eval.run_benchmark`."""
    parser = argparse.ArgumentParser(description="Run the 20-case SQL Agent benchmark suite.")
    parser.add_argument(
        "--delay",
        type=float,
        default=3.0,
        help="Seconds to pause between cases to respect Groq free-tier TPM limits (default: 3.0).",
    )
    args = parser.parse_args()
    run_benchmark_suite(delay_s=args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
