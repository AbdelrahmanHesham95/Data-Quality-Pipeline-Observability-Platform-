"""Shared code for the PostgreSQL and Oracle "extras" readers.

SQL Server's extras live in mssql_extras.py. The other two databases need the same
facts (procedures, triggers, sequences, check constraints, unique constraints,
comments, row counts), so they reuse apply_extras() from that file: each database only
has to supply its own catalog queries, with the same column names.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.inspector.mssql_extras import apply_extras
from src.inspector.model import DatabaseMeta

NAME_COLUMNS = ("schema_name", "table_name", "column_name", "name", "table_schema")


def _lower_if_plain(value):
    """Oracle writes ordinary names in UPPER CASE. SQLAlchemy shows them in lower case, so do the same."""
    return value.lower() if isinstance(value, str) and value == value.upper() else value


def read_extras(engine: Engine, meta: DatabaseMeta, queries: dict[str, str],
                normalize_names: bool = False) -> list[str]:
    """Run the catalog queries and add what they find to an existing scan.

    A query that fails (for example because the login may not read that catalog view) is
    skipped and reported; it never stops the scan. Returns the names of the queries that failed."""
    data: dict[str, list[dict]] = {}
    failed = []
    for name, sql in queries.items():
        try:
            with engine.connect() as conn:
                rows = [{k.lower(): v for k, v in row._mapping.items()} for row in conn.execute(text(sql))]
        except Exception:
            rows, failed = [], failed + [name]
        if normalize_names:
            rows = [{k: _lower_if_plain(v) if k in NAME_COLUMNS else v for k, v in r.items()} for r in rows]
        data[name] = rows
    apply_extras(meta, data)
    return failed
