"""Profile the data: how many nulls, distinct values, min, max, top values.

Reads real data, so it is separate from the schema scan and you choose when to
run it. For big tables pass sample_rows=N to look at only the first N rows
(counts then describe the sample, and the profile says so).
"""
from __future__ import annotations

from typing import Callable

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from src.inspector.model import ColumnProfile, DatabaseMeta, Table

# Column families we can safely ask MIN/MAX/DISTINCT of.
COMPARABLE = {"string", "integer", "decimal", "date", "timestamp", "time"}
DISTINCT_ONLY = {"boolean"}            # DISTINCT works, MIN/MAX does not (SQL Server bit)
NO_STATISTICS = {"clob", "nclob", "long", "blob", "bfile", "xmltype", "xml", "json", "jsonb"}   # cannot be counted as distinct
NO_MIN_MAX = {"uuid"}                  # DISTINCT works, MIN/MAX does not (PostgreSQL)
TOP_MAX_DISTINCT = 50                  # list top values only for columns this small
CHUNK = 20                             # columns per query


def _base_type(native_type: str) -> str:
    return (native_type or "").lower().split("(")[0].strip()


def _kind(column) -> str:
    """What can be asked of this column: 'all' (distinct, min, max), 'distinct' or 'none'."""
    base = _base_type(column.native_type)
    if base in NO_STATISTICS or column.generic_type not in COMPARABLE | DISTINCT_ONLY:
        return "none"
    if column.generic_type in DISTINCT_ONLY or base in NO_MIN_MAX:
        return "distinct"
    return "all"


def _source(engine: Engine, table: Table, sample_rows: int | None) -> str:
    """The FROM part: the whole table, or its first N rows."""
    prep = engine.dialect.identifier_preparer
    full = f"{prep.quote_schema(table.schema)}.{prep.quote(table.name)}"
    if not sample_rows:
        return f"{full} t"
    n = int(sample_rows)
    dialect = engine.dialect.name
    if dialect == "mssql":
        return f"(SELECT TOP ({n}) * FROM {full}) t"
    if dialect == "oracle":
        return f"(SELECT * FROM {full} FETCH FIRST {n} ROWS ONLY) t"
    return f"(SELECT * FROM {full} LIMIT {n}) t"      # postgresql, sqlite


def _stats_sql(q, source: str, chunk: list, counts_only: bool) -> str:
    """One SELECT that measures a group of columns (counts only when counts_only is True)."""
    parts = ["COUNT(*) AS n_rows"]
    for i, c in enumerate(chunk):
        col = f"t.{q(c.name)}"
        parts.append(f"COUNT({col}) AS nn_{i}")
        kind = "none" if counts_only else _kind(c)
        if kind != "none":
            parts.append(f"COUNT(DISTINCT {col}) AS d_{i}")
        if kind == "all":
            parts.append(f"MIN({col}) AS mn_{i}")
            parts.append(f"MAX({col}) AS mx_{i}")
    return f"SELECT {', '.join(parts)} FROM {source}"


def _measure_one(conn, q, source: str, column):
    """Measure one column on its own. If the database refuses the distinct count or the
    minimum (an unusual type), fall back to plain counts. Returns None if even that fails."""
    for counts_only in (False, True):
        try:
            return conn.execute(text(_stats_sql(q, source, [column], counts_only))).one()._mapping
        except DBAPIError:
            conn.rollback()                      # PostgreSQL refuses further queries until this
    return None


def _store(chunk: list, row, sampled: bool) -> None:
    """Turn one result row into a ColumnProfile for each column of the chunk."""
    for i, c in enumerate(chunk):
        rows = int(row["n_rows"])
        non_null = int(row[f"nn_{i}"])
        nulls = rows - non_null
        distinct = row[f"d_{i}"] if f"d_{i}" in row else None
        mn = row[f"mn_{i}"] if f"mn_{i}" in row else None
        mx = row[f"mx_{i}"] if f"mx_{i}" in row else None
        c.profile = ColumnProfile(
            rows=rows, non_null=non_null, null_count=nulls,
            null_pct=round(100.0 * nulls / rows, 2) if rows else 0.0,
            distinct=int(distinct) if distinct is not None else None,
            min_value=None if mn is None else str(mn),
            max_value=None if mx is None else str(mx),
            sampled=sampled,
        )


def profile_table(engine: Engine, table: Table, top_n: int = 5,
                  sample_rows: int | None = None) -> None:
    """Fill in Column.profile for every column of one table.

    If a group of columns cannot be measured in one query, each column is tried alone, so one
    odd column (a large-object type the scanner did not recognise) cannot stop the whole scan.
    """
    q = engine.dialect.identifier_preparer.quote       # quotes only when the database needs it (Oracle: lower case = no quotes)
    source = _source(engine, table, sample_rows)
    columns = list(table.columns)
    sampled = bool(sample_rows)

    with engine.connect() as conn:
        for start in range(0, len(columns), CHUNK):
            chunk = columns[start:start + CHUNK]
            try:
                _store(chunk, conn.execute(text(_stats_sql(q, source, chunk, False))).one()._mapping, sampled)
            except DBAPIError:
                conn.rollback()
                for c in chunk:
                    row = _measure_one(conn, q, source, c)
                    if row is not None:
                        _store([c], row, sampled)

        # most common values, only for columns with few distinct values
        for c in columns:
            p = c.profile
            if p is None or not p.distinct or p.distinct > TOP_MAX_DISTINCT:
                continue
            col = f"t.{q(c.name)}"
            sql = (f"SELECT {col} AS v, COUNT(*) AS n FROM {source} "
                   f"WHERE {col} IS NOT NULL GROUP BY {col} ORDER BY COUNT(*) DESC")
            try:
                result = conn.execute(text(sql))
                p.top_values = [[str(v), int(n)] for v, n in result.fetchmany(top_n)]
                result.close()
            except DBAPIError:
                conn.rollback()                  # no top values for this column, the rest is still fine


def profile_database(engine: Engine, meta: DatabaseMeta, top_n: int = 5,
                     sample_rows: int | None = None,
                     progress: Callable[[str], None] | None = None) -> None:
    """Profile every table (views are skipped)."""
    for table in meta.tables:
        if table.kind != "table":
            continue
        if progress:
            progress(table.full_name)
        profile_table(engine, table, top_n, sample_rows)
