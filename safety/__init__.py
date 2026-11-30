"""Role: Public entry point for the `safety` package, re-exporting SQL guard types."""

from safety.sql_guard import QueryKind, ValidationResult, validate_sql

# Public symbols exposed to `db/` and `agent/`.
__all__ = ["QueryKind", "ValidationResult", "validate_sql"]
