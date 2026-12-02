"""Role: Introspects live MySQL 8.0 schema metadata and formats compact DDL context for the LLM."""

from __future__ import annotations

import re
from collections import defaultdict

from db.mysql_client import MySQLConfig, run_read_query

_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")


def _validate_db_identifier(name: str) -> str:
    """Ensure the configured database name is a safe SQL identifier."""
    if not _SAFE_IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"Unsafe database identifier: {name!r}")
    return name


def _format_column_line(col_name: str, col_type: str, is_nullable: str, col_key: str) -> str:
    """Format a single MySQL column definition into a compact prompt line."""
    null_spec = "NULL" if is_nullable == "YES" else "NOT NULL"
    key_badge = " [PK]" if col_key == "PRI" else (" [UNIQUE]" if col_key == "UNI" else "")
    return f"  - {col_name}: {col_type} {null_spec}{key_badge}"


def fetch_schema_summary(config: MySQLConfig | None = None) -> str:
    """Query live MySQL `INFORMATION_SCHEMA` and return a structured schema summary for prompts."""
    cfg = config or MySQLConfig.from_env()
    db_name = _validate_db_identifier(cfg.database)

    # Fetch all table columns including exact ENUM values and key markers.
    cols_sql = f"""
    SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = '{db_name}'
    ORDER BY TABLE_NAME, ORDINAL_POSITION
    """
    cols_res = run_read_query(cols_sql, config=cfg)
    if not cols_res.ok:
        raise RuntimeError(f"Failed to introspect columns for `{db_name}`: {cols_res.error}")
    if not cols_res.rows:
        raise RuntimeError(f"No tables found in MySQL database `{db_name}`.")

    # Fetch foreign-key relationships so the LLM joins tables accurately.
    fks_sql = f"""
    SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
    FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
    WHERE TABLE_SCHEMA = '{db_name}'
      AND REFERENCED_TABLE_NAME IS NOT NULL
    ORDER BY TABLE_NAME, COLUMN_NAME
    """
    fks_res = run_read_query(fks_sql, config=cfg)
    if not fks_res.ok:
        raise RuntimeError(f"Failed to introspect foreign keys for `{db_name}`: {fks_res.error}")

    # Group columns and foreign keys per table.
    table_cols: dict[str, list[str]] = defaultdict(list)
    for tbl, col, ctype, nullable, ckey in cols_res.rows:
        table_cols[str(tbl)].append(_format_column_line(str(col), str(ctype), str(nullable), str(ckey)))

    table_fks: dict[str, list[str]] = defaultdict(list)
    for tbl, col, ref_tbl, ref_col in fks_res.rows:
        table_fks[str(tbl)].append(f"  - FK: {tbl}.{col} -> {ref_tbl}.{ref_col}")

    # Render deterministic schema text block.
    sections: list[str] = [f"Database: `{db_name}` (MySQL 8.0)"]
    for tbl in sorted(table_cols):
        lines = [f"Table `{tbl}`:"]
        lines.extend(table_cols[tbl])
        lines.extend(table_fks.get(tbl, []))
        sections.append("\n".join(lines))

    return "\n\n".join(sections)
