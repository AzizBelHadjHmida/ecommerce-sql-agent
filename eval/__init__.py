"""Role: Package exports for the Phase 3 deterministic SQL evaluation benchmark."""

from eval.benchmark_cases import BENCHMARK_CASES, BenchmarkCase, CaseCategory
from eval.grader import (
    EXPECTED_TABLE_COUNTS,
    EXPECTED_TOTAL_ROWS,
    compare_read_rows,
    values_match,
    verify_database_fingerprint,
)

__all__ = [
    "BENCHMARK_CASES",
    "BenchmarkCase",
    "CaseCategory",
    "EXPECTED_TABLE_COUNTS",
    "EXPECTED_TOTAL_ROWS",
    "compare_read_rows",
    "values_match",
    "verify_database_fingerprint",
]
