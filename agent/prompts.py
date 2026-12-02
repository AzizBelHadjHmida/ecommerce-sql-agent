"""Role: System prompts, canonical e-commerce business rules, and retry templates for NL-to-SQL."""

from __future__ import annotations

from typing import Any

# Frozen reference clock matching `seed_db.py` (`sql/init_ecommerce.sql`).
REFERENCE_TIMESTAMP = "2026-11-28 18:00:00"

# Canonical metric and safety rules injected into every SQL generation call.
ECOMMERCE_BUSINESS_RULES = f"""
1. Reference Clock: Never call `NOW()`, `CURDATE()`, or `CURRENT_TIMESTAMP`. Always use `'{REFERENCE_TIMESTAMP}'` as the current date/time.
2. Recognized Orders: Count only `order_status IN ('paid', 'shipped', 'delivered')` for sales/revenue metrics unless the user explicitly asks about `pending` or `cancelled` orders.
3. Net Revenue Formula: `SUM(orders.subtotal - orders.discount_amount) - COALESCE(SUM(processed_refunds), 0)` where `refunds.status = 'processed'`. Exclude `shipping_fee` unless gross order total (`total_amount`) is explicitly requested.
4. No JOIN Fan-Out: Never `SUM()` or `AVG()` `orders` header columns (`subtotal`, `discount_amount`, `shipping_fee`, `total_amount`) directly after joining `order_items` or `refunds`. Pre-aggregate child tables per `order_id` inside a `WITH` CTE first.
5. Output Rules: Return ONLY one executable MySQL 8.0 SQL statement (`SELECT` / `WITH` for reads; `INSERT` / `UPDATE` / `DELETE` for writes). Never output prose, comments, multiple statements, `REPLACE INTO`, `SELECT ... INTO`, `FOR UPDATE`, or DDL (`DROP`, `ALTER`, `TRUNCATE`, `CREATE`).
""".strip()

_MAX_SYNTHESIS_ROWS = 50


def build_sql_system_prompt(schema_context: str) -> str:
    """Combine live MySQL schema metadata and business rules into the SQL system prompt."""
    return (
        "You are a senior MySQL 8.0 analytics and operations engineer for an e-commerce platform.\n"
        "Translate the user's request into a single accurate, safe MySQL 8.0 query.\n\n"
        f"=== LIVE DATABASE SCHEMA ===\n{schema_context}\n\n"
        f"=== MANDATORY BUSINESS & SAFETY RULES ===\n{ECOMMERCE_BUSINESS_RULES}"
    )


def build_sql_user_prompt(
    question: str,
    previous_sql: str | None = None,
    error_feedback: str | None = None,
) -> str:
    """Build either the initial NL-to-SQL prompt or a self-healing retry prompt."""
    if previous_sql and error_feedback:
        return (
            f"User request:\n{question}\n\n"
            f"Your previous SQL attempt failed validation or execution:\n```sql\n{previous_sql}\n```\n\n"
            f"Database / Guard error:\n{error_feedback}\n\n"
            "Fix the issue and return ONLY the corrected single MySQL 8.0 query."
        )
    return f"User request:\n{question}\n\nReturn ONLY the single MySQL 8.0 query."


def build_answer_prompts(
    question: str,
    sql: str,
    columns: list[str],
    rows: list[tuple[Any, ...]],
    warnings: list[str] | tuple[str, ...] = (),
) -> tuple[str, str]:
    """Build `(system_prompt, user_prompt)` to synthesize query rows into a concise answer."""
    system_prompt = (
        "You are a precise e-commerce data analyst. Answer the user's question strictly using the "
        "provided SQL query results. Format currency and numbers cleanly, stay concise, and never invent figures."
    )
    sample_rows = rows[:_MAX_SYNTHESIS_ROWS]
    truncation_note = (
        f"\n(Showing first {_MAX_SYNTHESIS_ROWS} of {len(rows)} total rows.)"
        if len(rows) > _MAX_SYNTHESIS_ROWS
        else ""
    )
    warn_block = f"\nStatic SQL Warnings: {list(warnings)}" if warnings else ""
    user_prompt = (
        f"Question: {question}\n"
        f"Executed SQL: {sql}\n"
        f"Columns: {columns}\n"
        f"Row count: {len(rows)}\n"
        f"Rows: {sample_rows}{truncation_note}{warn_block}\n\n"
        "Provide a clear, direct business answer."
    )
    return system_prompt, user_prompt
