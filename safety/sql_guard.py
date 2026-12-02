"""Role: Code-level SQL firewall that parses and classifies queries before they touch MySQL."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

import sqlglot
from sqlglot import exp


class QueryKind(str, Enum):
    """Allowed and disallowed categories for incoming SQL strings."""

    READ = "READ"                 # Pure SELECT / CTE / UNION read query
    WRITE = "WRITE"               # Mutating INSERT, UPDATE, or DELETE query
    FORBIDDEN = "FORBIDDEN"       # Blocked DDL, multi-statement, or locking query
    SYNTAX_ERROR = "SYNTAX_ERROR" # Empty or unparseable MySQL query


@dataclass(frozen=True)
class ValidationResult:
    """Structured outcome returned by `validate_sql`."""

    valid: bool                        # True only for safe single READ or WRITE statements
    kind: QueryKind                    # Classified query category
    clean_sql: str                     # Normalized SQL stripped of fences and trailing ';'
    error: str | None = None           # Rejection reason when `valid` is False
    warnings: tuple[str, ...] = ()     # Non-blocking alerts (missing WHERE, JOIN fan-out)


# Matches ```sql ... ``` or ```mysql ... ``` wrappers added by LLMs.
_FENCE_RE = re.compile(
    r"^\s*```(?:sql|mysql)?\s*(.*?)\s*```\s*$",
    re.IGNORECASE | re.DOTALL,
)

# Order-header money columns that duplicate if summed across child line items.
_ORDER_HEADER_MONEY_COLS = frozenset(
    {"subtotal", "discount_amount", "shipping_fee", "total_amount"}
)

# Child tables with a 1-to-many relationship against `orders`.
_FANOUT_CHILD_TABLES = frozenset({"order_items", "refunds"})


def _strip_markdown_fences(raw_sql: str) -> str:
    """Strip outer whitespace and surrounding markdown code fences."""
    text = raw_sql.strip()
    match = _FENCE_RE.match(text)
    return match.group(1).strip() if match else text


def _direct_select_tables(sel: exp.Select, cte_names: set[str]) -> set[str]:
    """Return physical table names referenced directly in one `SELECT`'s `FROM`/`JOIN` clauses."""
    tables: set[str] = set()
    from_clause = sel.args.get("from_") or sel.args.get("from")
    if from_clause is not None and isinstance(from_clause.this, exp.Table) and from_clause.this.name:
        name = from_clause.this.name.lower()
        if name not in cte_names:
            tables.add(name)
    for join in sel.args.get("joins") or []:
        if isinstance(join.this, exp.Table) and join.this.name:
            name = join.this.name.lower()
            if name not in cte_names:
                tables.add(name)
    return tables


def _detect_warnings(stmt: exp.Expression, kind: QueryKind) -> tuple[str, ...]:
    """Return short static warnings for unscoped writes or direct JOIN fan-out queries."""
    notes: list[str] = []

    # Warn when UPDATE or DELETE omits a WHERE filter.
    if kind == QueryKind.WRITE and isinstance(stmt, (exp.Update, exp.Delete)):
        if stmt.args.get("where") is None:
            notes.append(
                f"{stmt.key.upper()} has no WHERE clause and will affect every row in the table."
            )

    # Warn only when the SAME SELECT scope joins `orders` directly with raw child tables
    # (ignoring pre-aggregated WITH CTEs) and sums/averages order-header money columns.
    if kind == QueryKind.READ:
        cte_names = {cte.alias.lower() for cte in stmt.find_all(exp.CTE) if cte.alias}
        found_fanout = False
        for sel in stmt.find_all(exp.Select):
            direct_tables = _direct_select_tables(sel, cte_names)
            if "orders" in direct_tables and (direct_tables & _FANOUT_CHILD_TABLES):
                for agg in sel.find_all(exp.Sum, exp.Avg):
                    if agg.find_ancestor(exp.Select) is not sel:
                        continue
                    cols = {c.name.lower() for c in agg.find_all(exp.Column) if c.name}
                    overlap = cols & _ORDER_HEADER_MONEY_COLS
                    if overlap:
                        joined_cols = ", ".join(sorted(overlap))
                        notes.append(
                            f"Potential JOIN fan-out: aggregating order-level column ({joined_cols}) "
                            "while joining line-item/refund rows."
                        )
                        found_fanout = True
                        break
            if found_fanout:
                break

    return tuple(notes)


def validate_sql(raw_sql: str) -> ValidationResult:
    """Parse `raw_sql` in MySQL dialect and classify it as READ, WRITE, FORBIDDEN, or SYNTAX_ERROR."""
    # Reject empty strings immediately.
    if not raw_sql or not raw_sql.strip():
        return ValidationResult(
            valid=False,
            kind=QueryKind.SYNTAX_ERROR,
            clean_sql="",
            error="SQL query is empty.",
        )

    # Strip LLM markdown fences and re-check for empty content.
    cleaned = _strip_markdown_fences(raw_sql)
    if not cleaned:
        return ValidationResult(
            valid=False,
            kind=QueryKind.SYNTAX_ERROR,
            clean_sql="",
            error="SQL query is empty after stripping markdown fences.",
        )

    # Parse SQL into a MySQL AST; catch syntax errors before hitting the database.
    try:
        parsed = sqlglot.parse(cleaned, read="mysql", error_level=sqlglot.ErrorLevel.RAISE)
    except sqlglot.errors.ParseError as exc:
        return ValidationResult(
            valid=False,
            kind=QueryKind.SYNTAX_ERROR,
            clean_sql=cleaned,
            error=f"MySQL syntax error: {exc}",
        )

    # Filter out empty trailing-semicolon nodes and enforce single-statement execution.
    statements = [s for s in parsed if s is not None]
    if not statements:
        return ValidationResult(
            valid=False,
            kind=QueryKind.SYNTAX_ERROR,
            clean_sql="",
            error="No executable SQL statement found.",
        )
    if len(statements) > 1:
        return ValidationResult(
            valid=False,
            kind=QueryKind.FORBIDDEN,
            clean_sql=cleaned,
            error=f"Only single SQL statements are allowed (received {len(statements)} statements).",
        )

    stmt = statements[0]
    normalized_sql = cleaned.rstrip().rstrip(";").rstrip()

    # Classify pure SELECT / UNION / CTE queries as READ unless they write files or lock rows.
    if isinstance(stmt, (exp.Select, exp.SetOperation)):
        if stmt.find(exp.Into) is not None:
            return ValidationResult(
                valid=False,
                kind=QueryKind.FORBIDDEN,
                clean_sql=normalized_sql,
                error="SELECT ... INTO is not allowed.",
            )
        if stmt.find(exp.Lock) is not None:
            return ValidationResult(
                valid=False,
                kind=QueryKind.FORBIDDEN,
                clean_sql=normalized_sql,
                error="Locking SELECT clauses (FOR UPDATE / LOCK IN SHARE MODE) are not allowed.",
            )
        forbidden_nested = stmt.find(
            exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Alter, exp.Create, exp.Command
        )
        if forbidden_nested is not None:
            return ValidationResult(
                valid=False,
                kind=QueryKind.FORBIDDEN,
                clean_sql=normalized_sql,
                error=f"Disallowed nested operation '{forbidden_nested.key.upper()}' inside read query.",
            )
        return ValidationResult(
            valid=True,
            kind=QueryKind.READ,
            clean_sql=normalized_sql,
            warnings=_detect_warnings(stmt, QueryKind.READ),
        )

    # Classify INSERT, UPDATE, and DELETE as WRITE (blocking REPLACE INTO).
    if isinstance(stmt, (exp.Insert, exp.Update, exp.Delete)):
        if isinstance(stmt, exp.Insert) and cleaned.lstrip().upper().startswith("REPLACE"):
            return ValidationResult(
                valid=False,
                kind=QueryKind.FORBIDDEN,
                clean_sql=normalized_sql,
                error="REPLACE statements are not allowed; use INSERT or UPDATE.",
            )
        return ValidationResult(
            valid=True,
            kind=QueryKind.WRITE,
            clean_sql=normalized_sql,
            warnings=_detect_warnings(stmt, QueryKind.WRITE),
        )

    # Block all remaining statement types (DROP, ALTER, TRUNCATE, CREATE, SET, GRANT, etc.).
    stmt_type = stmt.key.upper()
    return ValidationResult(
        valid=False,
        kind=QueryKind.FORBIDDEN,
        clean_sql=normalized_sql,
        error=(
            f"Statement type '{stmt_type}' is not allowed. "
            "Only SELECT, INSERT, UPDATE, and DELETE are permitted."
        ),
    )
