"""Role: Safe MySQL 8.0 client providing read-only queries, dry-run previews, and atomic commits."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pymysql
from dotenv import dotenv_values

from safety.sql_guard import QueryKind, validate_sql

DEFAULT_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

_REQUIRED_ENV_KEYS = (
    "MYSQL_HOST",
    "MYSQL_PORT",
    "MYSQL_USER",
    "MYSQL_PASSWORD",
    "MYSQL_DATABASE",
)


@dataclass(frozen=True)
class MySQLConfig:
    """MySQL connection configuration loaded strictly from `.env`."""

    host: str
    port: int
    user: str
    password: str
    database: str

    @classmethod
    def from_env(cls, env_path: Path = DEFAULT_ENV_PATH) -> MySQLConfig:
        """Read and validate all MySQL connection settings from `env_path`."""
        if not env_path.exists():
            raise FileNotFoundError(f"Missing .env configuration file at: {env_path}")

        raw = dotenv_values(env_path)
        missing = [
            key for key in _REQUIRED_ENV_KEYS
            if key not in raw or (key != "MYSQL_PASSWORD" and not (raw[key] or "").strip())
        ]
        if missing:
            raise ValueError(f"Missing required MySQL setting(s) in {env_path.name}: {', '.join(missing)}")

        return cls(
            host=(raw["MYSQL_HOST"] or "").strip(),
            port=int((raw["MYSQL_PORT"] or "").strip()),
            user=(raw["MYSQL_USER"] or "").strip(),
            password=raw["MYSQL_PASSWORD"] or "",
            database=(raw["MYSQL_DATABASE"] or "").strip(),
        )


@dataclass(frozen=True)
class ReadQueryResult:
    """Result container returned by `run_read_query` for SELECT queries."""

    ok: bool
    columns: list[str]
    rows: list[tuple[Any, ...]]
    row_count: int
    error: str | None = None


@dataclass(frozen=True)
class WritePreviewResult:
    """Dry-run impact summary returned by `preview_write_query` before human approval."""

    ok: bool
    affected_rows: int
    error: str | None = None


@dataclass(frozen=True)
class WriteCommitResult:
    """Commit summary returned by `commit_write_query` after human approval."""

    ok: bool
    committed_rows: int
    error: str | None = None


def _normalize_value(value: Any) -> Any:
    """Convert MySQL `Decimal` and date/time objects into JSON-serializable primitives."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (time, timedelta)):
        return str(value)
    return value


def _connect(config: MySQLConfig) -> pymysql.connections.Connection:
    """Open a manual-transaction (`autocommit=False`) PyMySQL connection."""
    return pymysql.connect(
        host=config.host,
        port=config.port,
        user=config.user,
        password=config.password,
        database=config.database,
        charset="utf8mb4",
        autocommit=False,
        connect_timeout=5,
        read_timeout=15,
        write_timeout=15,
    )


def run_read_query(sql: str, config: MySQLConfig | None = None) -> ReadQueryResult:
    """Execute `sql` inside a MySQL `READ ONLY` transaction and return normalized rows."""
    conn: pymysql.connections.Connection | None = None
    try:
        cfg = config or MySQLConfig.from_env()
        conn = _connect(cfg)
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("START TRANSACTION")
            cur.execute(sql)
            columns = [col[0] for col in (cur.description or [])]
            rows = [tuple(_normalize_value(v) for v in row) for row in cur.fetchall()]
            return ReadQueryResult(ok=True, columns=columns, rows=rows, row_count=len(rows))
    except (pymysql.MySQLError, FileNotFoundError, ValueError) as exc:
        return ReadQueryResult(ok=False, columns=[], rows=[], row_count=0, error=str(exc))
    finally:
        if conn is not None:
            try:
                conn.rollback()
            except pymysql.MySQLError:
                pass
            conn.close()


def preview_write_query(sql: str, config: MySQLConfig | None = None) -> WritePreviewResult:
    """Dry-run a WRITE statement inside a transaction, count affected rows, and ROLLBACK."""
    check = validate_sql(sql)
    if not check.valid or check.kind != QueryKind.WRITE:
        reason = check.error or f"Expected WRITE statement, got {check.kind.value}."
        return WritePreviewResult(ok=False, affected_rows=0, error=reason)

    conn: pymysql.connections.Connection | None = None
    try:
        cfg = config or MySQLConfig.from_env()
        conn = _connect(cfg)
        with conn.cursor() as cur:
            cur.execute("START TRANSACTION")
            cur.execute(check.clean_sql)
            affected = cur.rowcount
            conn.rollback()
            return WritePreviewResult(ok=True, affected_rows=affected)
    except (pymysql.MySQLError, FileNotFoundError, ValueError) as exc:
        return WritePreviewResult(ok=False, affected_rows=0, error=str(exc))
    finally:
        if conn is not None:
            try:
                conn.rollback()
            except pymysql.MySQLError:
                pass
            conn.close()


def commit_write_query(sql: str, config: MySQLConfig | None = None) -> WriteCommitResult:
    """Execute an approved WRITE statement inside a transaction and COMMIT atomically."""
    check = validate_sql(sql)
    if not check.valid or check.kind != QueryKind.WRITE:
        reason = check.error or f"Expected WRITE statement, got {check.kind.value}."
        return WriteCommitResult(ok=False, committed_rows=0, error=reason)

    conn: pymysql.connections.Connection | None = None
    try:
        cfg = config or MySQLConfig.from_env()
        conn = _connect(cfg)
        with conn.cursor() as cur:
            cur.execute("START TRANSACTION")
            cur.execute(check.clean_sql)
            committed = cur.rowcount
            conn.commit()
            return WriteCommitResult(ok=True, committed_rows=committed)
    except (pymysql.MySQLError, FileNotFoundError, ValueError) as exc:
        if conn is not None:
            try:
                conn.rollback()
            except pymysql.MySQLError:
                pass
        return WriteCommitResult(ok=False, committed_rows=0, error=str(exc))
    finally:
        if conn is not None:
            conn.close()
