"""Scan a database for the guided flow: what is in it, how big it is, and what looks sensitive.

This is the scan of Phase 3 (src/inspector/scan.py) with the two things the picker needs on top:

    row counts      every table gets a row count, also on databases whose catalog does not give one (Teradata)
    a quick scan    the data profile is optional, because picking tables must be fast on a big database

    scan_catalog(engine, name, profile=False)    the DatabaseMeta of the database, with row counts
    fill_row_counts(engine, meta)                a count for every table that has none yet
    catalog_rows(meta)                           one line per table, for a table on the page
"""
from __future__ import annotations

from sqlalchemy import func, select, table as sa_table
from sqlalchemy.engine import Engine

from src.inspector.model import DatabaseMeta
from src.inspector.scan import scan


def fill_row_counts(engine: Engine, meta: DatabaseMeta, progress=None) -> int:
    """Count the rows of every table that has no count yet. Returns how many tables could not be counted."""
    failed = 0
    todo = [t for t in meta.tables if t.row_count is None]
    for number, table in enumerate(todo, start=1):
        try:
            with engine.connect() as conn:
                table.row_count = int(conn.execute(
                    select(func.count()).select_from(sa_table(table.name, schema=table.schema))).scalar_one())
        except Exception:
            failed += 1
        if progress:
            progress(number, len(todo), table.full_name)
    return failed


def scan_catalog(engine: Engine, name: str, profile: bool = False, sample_rows: int | None = None,
                 exclude_schemas: tuple[str, ...] = (), progress=None) -> DatabaseMeta:
    meta = scan(engine, name, exclude_schemas=exclude_schemas, profile=profile, sample_rows=sample_rows)
    fill_row_counts(engine, meta, progress)
    return meta


def catalog_rows(meta: DatabaseMeta) -> list[dict]:
    return [{"schema": t.schema, "table": t.name, "kind": t.kind, "rows": t.row_count, "columns": len(t.columns),
             "primary key": ", ".join(t.primary_key) or "-"}
            for t in sorted(meta.tables, key=lambda t: t.full_name.lower())]
