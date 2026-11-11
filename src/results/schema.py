"""The result tables, defined ONCE with generic column types.

SQLAlchemy turns these definitions into the right CREATE TABLE for SQL Server,
PostgreSQL or Oracle, so the same code can store results in any of them.
Rules we follow so every database accepts the tables:
  - only plain types: text, whole numbers, decimals, timestamps
  - lists (such as the sample of bad rows) are saved as JSON text
  - no names that are reserved words in some database
  - names of 30 characters or fewer (old Oracle limit)
"""
from __future__ import annotations

from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, Integer, MetaData,
                        Numeric, String, Table, Unicode, UnicodeText)
from sqlalchemy.dialects import mssql

# SQL Server's default text and datetime types are old; ask for the modern ones.
LONG_TEXT = UnicodeText().with_variant(mssql.NVARCHAR("max"), "mssql")
TIMESTAMP = DateTime().with_variant(mssql.DATETIME2(0), "mssql")


def build_tables(schema: str | None = None) -> tuple[Table, Table]:
    """Return (runs table, check results table) inside the given schema."""
    metadata = MetaData(schema=schema)

    runs = Table(
        "dq_run", metadata,
        Column("run_id", String(36), primary_key=True),
        Column("database_name", String(128), nullable=False),     # the database that was checked
        Column("dialect", String(20), nullable=False),
        Column("pack_name", String(128)),
        Column("started_at", TIMESTAMP, nullable=False),           # UTC
        Column("finished_at", TIMESTAMP),
        Column("checks_total", Integer, nullable=False),
        Column("checks_passed", Integer, nullable=False),
        Column("checks_failed", Integer, nullable=False),
        Column("checks_error", Integer, nullable=False),
        Column("checks_skipped", Integer, nullable=False),
        Column("failed_rows_total", BigInteger, nullable=False),
    )

    results = Table(
        "dq_check_result", metadata,
        Column("run_id", String(36), ForeignKey("dq_run.run_id"), primary_key=True),
        Column("check_id", String(200), primary_key=True),
        Column("check_type", String(30), nullable=False),
        Column("table_name", String(300)),
        Column("column_names", Unicode(500)),                     # "a, b"
        Column("severity", String(10), nullable=False),
        Column("description", Unicode(1000)),
        Column("status", String(10), nullable=False),             # pass, fail, error, skipped
        Column("total_rows", BigInteger),
        Column("failed_rows", BigInteger, nullable=False),
        Column("failed_pct", Numeric(7, 2)),
        Column("threshold_pct", Numeric(7, 2), nullable=False),
        Column("duration_ms", BigInteger, nullable=False),
        Column("error_message", LONG_TEXT),
        Column("sample_columns", LONG_TEXT),                    # JSON text: ["id", "email"]
        Column("sample_rows", LONG_TEXT),                       # JSON text: [[1, "a"], [2, "b"]]
    )
    return runs, results
