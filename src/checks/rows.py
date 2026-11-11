"""Fetch the rows that break a check, so you can see exactly which ones to fix."""
from __future__ import annotations

from sqlalchemy import inspect
from sqlalchemy.engine import Engine

from src.checks.definition import CheckDef
from src.checks.sqlgen import failing_rows_query, split_name


def primary_key(engine: Engine, full_name: str) -> list[str]:
    """The primary key columns of a table, so every bad row can be identified."""
    schema, name = split_name(full_name)
    pk = inspect(engine).get_pk_constraint(name, schema=schema)
    return list(pk.get("constrained_columns") or [])


def fetch_bad_rows(engine: Engine, check: CheckDef,
                   limit: int | None = 20) -> tuple[list[str], list[tuple]]:
    """Return (column names, rows) for the rows that fail the check.

    limit=None fetches all of them. Rows come back as plain tuples.
    """
    keys = primary_key(engine, check.table) if check.table else []
    query = failing_rows_query(check, key_columns=keys, limit=limit)
    if query is None:
        return [], []
    with engine.connect() as conn:
        result = conn.execute(query)
        columns = list(result.keys())
        rows = [tuple(r) for r in result.fetchall()]
    return columns, rows
