"""Role: Deterministic Execution Accuracy (EX) row comparator and MySQL integrity verifier."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from typing import Any

from db.mysql_client import MySQLConfig, run_read_query

# Expected immutable row counts for the seeded `ecommerce_agent` database (`seed=42`).
EXPECTED_TABLE_COUNTS: dict[str, int] = {
    "customers": 500,
    "products": 48,
    "coupons": 12,
    "orders": 3500,
    "order_items": 7719,
    "refunds": 447,
}
EXPECTED_TOTAL_ROWS = sum(EXPECTED_TABLE_COUNTS.values())  # 12,226

_MAX_PROJECTION_COLS = 8


def _to_float(val: Any) -> float | None:
    """Attempt to convert numeric primitives (excluding booleans) into a float."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    return None


def values_match(gold_val: Any, agent_val: Any, *, tol: float = 0.01) -> bool:
    """Compare two SQL cell values with numeric tolerance (`±0.01`) and string trimming."""
    if gold_val is None and agent_val is None:
        return True
    if gold_val is None or agent_val is None:
        return False

    g_num = _to_float(gold_val)
    a_num = _to_float(agent_val)
    if g_num is not None and a_num is not None:
        return math.isclose(g_num, a_num, abs_tol=tol, rel_tol=0.0)

    return str(gold_val).strip().lower() == str(agent_val).strip().lower()


def _canonical_sort_key(row: Sequence[Any]) -> tuple[tuple[int, Any], ...]:
    """Build a type-safe sort key for unordered SQL result sets."""
    key: list[tuple[int, Any]] = []
    for cell in row:
        if cell is None:
            key.append((0, ""))
        else:
            num = _to_float(cell)
            if num is not None:
                key.append((1, round(num, 2)))
            else:
                key.append((2, str(cell).strip().lower()))
    return tuple(key)


def _rows_equal(
    gold_rows: Sequence[Sequence[Any]],
    agent_rows: Sequence[Sequence[Any]],
    *,
    ordered: bool,
    tol: float,
) -> bool:
    """Compare two equal-width row sequences, respecting `ordered` when required."""
    g_list = list(gold_rows) if ordered else sorted(gold_rows, key=_canonical_sort_key)
    a_list = list(agent_rows) if ordered else sorted(agent_rows, key=_canonical_sort_key)
    return all(
        len(g_row) == len(a_row)
        and all(values_match(g_cell, a_cell, tol=tol) for g_cell, a_cell in zip(g_row, a_row))
        for g_row, a_row in zip(g_list, a_list)
    )


def compare_read_rows(
    gold_rows: Sequence[Sequence[Any]],
    agent_rows: Sequence[Sequence[Any]],
    *,
    ordered: bool = False,
    tol: float = 0.01,
) -> tuple[bool, str]:
    """Grade `READ` Execution Accuracy (`EX`) against MySQL ground-truth rows."""
    if len(gold_rows) != len(agent_rows):
        return False, f"Row count mismatch: expected {len(gold_rows)}, got {len(agent_rows)}."

    if not gold_rows:
        return True, "Matched empty result set."

    gold_width = len(gold_rows[0])
    agent_width = len(agent_rows[0])

    if agent_width < gold_width:
        return False, f"Column count too small: expected at least {gold_width}, got {agent_width}."

    # Direct column-by-column comparison when widths match.
    if agent_width == gold_width:
        if _rows_equal(gold_rows, agent_rows, ordered=ordered, tol=tol):
            return True, "Exact row and column match."
        # Also allow column reordering (e.g. `(metric, label)` vs `(label, metric)`).
        if gold_width <= _MAX_PROJECTION_COLS:
            for perm in itertools.permutations(range(agent_width), gold_width):
                projected = [tuple(row[idx] for idx in perm) for row in agent_rows]
                if _rows_equal(gold_rows, projected, ordered=ordered, tol=tol):
                    return True, "Matched all values (reordered columns)."
        return False, f"Value mismatch: expected {list(gold_rows[:3])}, got {list(agent_rows[:3])}."

    # Extra-column projection check (e.g. agent included `customer_id` alongside `full_name` and `net_revenue`).
    if agent_width <= _MAX_PROJECTION_COLS:
        for cols in itertools.permutations(range(agent_width), gold_width):
            projected = [tuple(row[idx] for idx in cols) for row in agent_rows]
            if _rows_equal(gold_rows, projected, ordered=ordered, tol=tol):
                return True, f"Matched ground-truth columns via projection {cols}."

    return False, f"Value mismatch: expected {list(gold_rows[:3])}, got {list(agent_rows[:3])}."


def verify_database_fingerprint(
    config: MySQLConfig | None = None,
) -> tuple[bool, dict[str, int], str | None]:
    """Verify that all 6 MySQL tables retain their exact seeded row counts (`12,226` total)."""
    actual_counts: dict[str, int] = {}
    for table, expected in EXPECTED_TABLE_COUNTS.items():
        res = run_read_query(f"SELECT COUNT(*) FROM `{table}`", config=config)
        if not res.ok or not res.rows:
            return False, actual_counts, f"Failed counting `{table}`: {res.error}"
        actual_counts[table] = int(res.rows[0][0])

    mismatches = [
        f"{tbl}: expected {EXPECTED_TABLE_COUNTS[tbl]}, got {actual_counts[tbl]}"
        for tbl in EXPECTED_TABLE_COUNTS
        if actual_counts[tbl] != EXPECTED_TABLE_COUNTS[tbl]
    ]
    if mismatches:
        return False, actual_counts, "Database integrity drift: " + "; ".join(mismatches)
    return True, actual_counts, None
