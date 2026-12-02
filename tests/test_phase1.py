"""Role: Phase 1 test suite verifying `safety/sql_guard.py` and live MySQL safety in `db/mysql_client.py`."""

from __future__ import annotations

from pathlib import Path

import pytest

from db.mysql_client import (
    MySQLConfig,
    commit_write_query,
    preview_write_query,
    run_read_query,
)
from safety.sql_guard import QueryKind, validate_sql


# --- Part 1: Offline AST Gatekeeper Tests (`safety/sql_guard.py`) ---


def test_select_and_cte_classified_as_read() -> None:
    """Ensure fenced SELECT and WITH CTE queries pass as READ."""
    # Check markdown-wrapped simple SELECT.
    simple = validate_sql("```sql\nSELECT COUNT(*) FROM orders;\n```")
    assert simple.valid is True
    assert simple.kind == QueryKind.READ
    assert simple.clean_sql == "SELECT COUNT(*) FROM orders"
    assert simple.error is None

    # Check multi-line CTE SELECT.
    cte = validate_sql(
        """
        WITH oct_orders AS (
            SELECT id, subtotal - discount_amount AS net_merch
            FROM orders
            WHERE order_status IN ('paid', 'shipped', 'delivered')
        )
        SELECT SUM(net_merch) FROM oct_orders;
        """
    )
    assert cte.valid is True
    assert cte.kind == QueryKind.READ


def test_insert_update_delete_classified_as_write() -> None:
    """Ensure DML statements return WRITE and unscoped deletes trigger a warning."""
    # Scoped UPDATE should pass with zero warnings.
    upd = validate_sql("UPDATE coupons SET is_active = 0 WHERE code = 'EXPIRED50';")
    assert upd.valid is True
    assert upd.kind == QueryKind.WRITE
    assert upd.warnings == ()

    # Unscoped DELETE (no WHERE) should pass as WRITE with a safety warning.
    unscoped_del = validate_sql("DELETE FROM refunds")
    assert unscoped_del.valid is True
    assert unscoped_del.kind == QueryKind.WRITE
    assert len(unscoped_del.warnings) == 1
    assert "no WHERE clause" in unscoped_del.warnings[0]


def test_ddl_and_multi_statement_blocked() -> None:
    """Ensure DDL, stacked statements, locking SELECTs, and REPLACE are blocked."""
    for dangerous_sql in (
        "DROP TABLE orders",
        "TRUNCATE TABLE refunds",
        "ALTER TABLE products DROP COLUMN stock_qty",
        "SELECT 1; DELETE FROM orders",
        "SELECT * FROM orders FOR UPDATE",
        "REPLACE INTO coupons (code, discount_type, discount_value, valid_from, valid_until) VALUES ('X','percentage',5,'2026-01-01','2026-12-31')",
    ):
        res = validate_sql(dangerous_sql)
        assert res.valid is False, f"Expected {dangerous_sql!r} to be blocked!"
        assert res.kind == QueryKind.FORBIDDEN
        assert res.error is not None


def test_invalid_syntax_caught_before_database() -> None:
    """Ensure broken SQL fails fast as SYNTAX_ERROR offline."""
    bad = validate_sql("SELEC * FORM orders WERE id = 1")
    assert bad.valid is False
    assert bad.kind == QueryKind.SYNTAX_ERROR
    assert bad.error is not None


def test_join_fanout_warning_detected() -> None:
    """Ensure summing order-header columns across `order_items` emits a fan-out warning."""
    fanout_sql = """
    SELECT SUM(o.discount_amount)
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.id
    WHERE o.order_status = 'delivered'
    """
    res = validate_sql(fanout_sql)
    assert res.valid is True
    assert res.kind == QueryKind.READ
    assert any("fan-out" in w for w in res.warnings)

    # Pre-aggregating `refunds` inside a CTE is safe and must NOT trigger a false warning.
    safe_cte_sql = """
    WITH refunds_agg AS (
        SELECT order_id, SUM(refund_amount) AS refunded
        FROM refunds
        GROUP BY order_id
    )
    SELECT SUM(o.subtotal - o.discount_amount) - COALESCE(SUM(r.refunded), 0)
    FROM orders o
    LEFT JOIN refunds_agg r ON r.order_id = o.id
    """
    safe_res = validate_sql(safe_cte_sql)
    assert safe_res.valid is True
    assert safe_res.warnings == ()


def test_mysql_config_loads_strictly_from_env_file(tmp_path: Path) -> None:
    """Ensure `MySQLConfig.from_env` reads `.env` values directly and rejects missing keys."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "MYSQL_HOST=10.0.0.5\nMYSQL_PORT=3307\nMYSQL_USER=analyst\nMYSQL_PASSWORD=secret\nMYSQL_DATABASE=shop_prod\n",
        encoding="utf-8",
    )
    cfg = MySQLConfig.from_env(env_file)
    assert cfg == MySQLConfig("10.0.0.5", 3307, "analyst", "secret", "shop_prod")

    incomplete_env = tmp_path / "bad.env"
    incomplete_env.write_text("MYSQL_HOST=127.0.0.1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing required MySQL setting"):
        MySQLConfig.from_env(incomplete_env)


# --- Part 2: Live MySQL 8.0 Safety Tests (`db/mysql_client.py`) ---


def test_mysql_read_returns_exact_october_net_revenue() -> None:
    """Ensure `run_read_query` returns the exact October 2026 net revenue ($47,021.22)."""
    sql = """
    WITH oct_orders AS (
        SELECT id, subtotal - discount_amount AS net_order_merch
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
    SELECT ROUND(SUM(o.net_order_merch - COALESCE(r.refunded, 0.00)), 2) AS net_revenue
    FROM oct_orders o
    LEFT JOIN oct_refunds r ON r.order_id = o.id
    """
    res = run_read_query(sql)
    assert res.ok is True, f"MySQL read failed: {res.error}"
    assert res.columns == ["net_revenue"]
    assert res.row_count == 1
    assert res.rows[0][0] == pytest.approx(47021.22, abs=0.01)


def test_mysql_read_connection_blocks_sneaky_writes_at_engine_level() -> None:
    """Ensure MySQL's READ ONLY transaction rejects UPDATE queries."""
    sneaky_update = "UPDATE coupons SET is_active = 0 WHERE code = 'WELCOME10'"
    res = run_read_query(sneaky_update)
    assert res.ok is False
    assert res.error is not None
    assert "READ ONLY" in res.error.upper()


def test_mysql_unknown_column_returns_clean_error_for_self_healing() -> None:
    """Ensure bad column names return an error string rather than raising an exception."""
    broken_sql = "SELECT product_name FROM products LIMIT 3"
    res = run_read_query(broken_sql)
    assert res.ok is False
    assert res.error is not None
    assert "product_name" in res.error


def test_preview_write_counts_24_stale_orders_and_rolls_back() -> None:
    """Ensure `preview_write_query` counts 24 stale orders and rolls back without modifying data."""
    stale_cancel_sql = """
    UPDATE orders
    SET order_status = 'cancelled'
    WHERE order_status = 'pending'
      AND created_at < '2026-11-26 18:00:00'
    """
    # Run dry-run preview and verify affected count.
    preview = preview_write_query(stale_cancel_sql)
    assert preview.ok is True, f"Preview failed: {preview.error}"
    assert preview.affected_rows == 24

    # Confirm all 38 pending orders remain untouched after rollback.
    verify = run_read_query("SELECT COUNT(*) FROM orders WHERE order_status = 'pending'")
    assert verify.ok is True
    assert verify.rows[0][0] == 38


def test_preview_write_blocks_ddl_implicit_commit() -> None:
    """Ensure `preview_write_query` rejects DDL statements before connecting to MySQL."""
    res = preview_write_query("DROP TABLE refunds")
    assert res.ok is False
    assert res.affected_rows == 0
    assert res.error is not None


def test_commit_write_inserts_and_cleans_up_atomically() -> None:
    """Ensure `commit_write_query` persists valid DML and cleans up test data."""
    insert_sql = """
    INSERT INTO coupons (code, discount_type, discount_value, min_order_subtotal, valid_from, valid_until, is_active)
    VALUES ('PHASE1_TEST', 'fixed_amount', 5.00, 25.00, '2026-11-01 00:00:00', '2026-12-31 23:59:59', 1)
    """
    delete_sql = "DELETE FROM coupons WHERE code = 'PHASE1_TEST'"

    # Clear any leftover test row, insert fresh row, verify, and delete.
    commit_write_query(delete_sql)
    ins = commit_write_query(insert_sql)
    assert ins.ok is True, f"Commit insert failed: {ins.error}"
    assert ins.committed_rows == 1

    check = run_read_query("SELECT code, discount_value FROM coupons WHERE code = 'PHASE1_TEST'")
    assert check.ok is True
    assert check.rows == [("PHASE1_TEST", 5.0)]

    cleanup = commit_write_query(delete_sql)
    assert cleanup.ok is True
    assert cleanup.committed_rows == 1
