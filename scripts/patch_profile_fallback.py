"""Phase 12.8: one column the database refuses to measure no longer stops the profile.

Usage: python3 scripts/patch_profile_fallback.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

Oracle refuses a distinct count or a maximum on a large-text column (error ORA-22849). The
profile asked for one on a column it should have skipped, and the whole scan stopped. After this
patch, a group of columns that cannot be measured together is measured one by one, a column
that refuses the distinct count keeps its plain counts, and a column that refuses everything is
skipped. It changes one file, src/inspector/profile.py. Run it twice and the second run changes
nothing ("already done").
"""
import hashlib
import sys

PATH = "src/inspector/profile.py"

EDITS = [
    ('''from sqlalchemy.engine import Engine

from src.inspector.model''',
     '''from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from src.inspector.model'''),
    ('''def profile_table(engine: Engine, table: Table, top_n: int = 5,
                  sample_rows: int | None = None) -> None:
    """Fill in Column.profile for every column of one table."""
    q = engine.dialect.identifier_preparer.quote       # quotes only when the database needs it (Oracle: lower case = no quotes)
    source = _source(engine, table, sample_rows)
    columns = list(table.columns)

    with engine.connect() as conn:
        for start in range(0, len(columns), CHUNK):
            chunk = columns[start:start + CHUNK]
            parts = ["COUNT(*) AS n_rows"]
            for i, c in enumerate(chunk):
                col = f"t.{q(c.name)}"
                parts.append(f"COUNT({col}) AS nn_{i}")
                kind = _kind(c)
                if kind != "none":
                    parts.append(f"COUNT(DISTINCT {col}) AS d_{i}")
                if kind == "all":
                    parts.append(f"MIN({col}) AS mn_{i}")
                    parts.append(f"MAX({col}) AS mx_{i}")
            row = conn.execute(text(f"SELECT {', '.join(parts)} FROM {source}")).one()._mapping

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
                    sampled=bool(sample_rows),
                )

        # most common values, only for columns with few distinct values
        for c in columns:
            p = c.profile
            if p is None or not p.distinct or p.distinct > TOP_MAX_DISTINCT:
                continue
            col = f"t.{q(c.name)}"
            sql = (f"SELECT {col} AS v, COUNT(*) AS n FROM {source} "
                   f"WHERE {col} IS NOT NULL GROUP BY {col} ORDER BY COUNT(*) DESC")
            result = conn.execute(text(sql))
            p.top_values = [[str(v), int(n)] for v, n in result.fetchmany(top_n)]
            result.close()
''',
     '''def _stats_sql(q, source: str, chunk: list, counts_only: bool) -> str:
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
'''),
]

BEFORE = "82578f26dff82918e4fd49078e71ceb8"       # the file as Phase 7 left it
AFTER = "c6142cdc50ec7d0b071b80da61e7f811"        # the file after this patch


def main() -> int:
    with open(PATH, encoding="utf-8") as f:
        text = f.read()
    changed = False
    for old, new in EDITS:
        if new in text:
            continue                                      # this piece is already done
        if text.count(old) != 1:
            print(f"PROBLEM {PATH}: the text to replace is not there exactly once:\n{old[:90]}...")
            print("Send me this output, and the result of: md5sum", PATH)
            return 1
        text = text.replace(old, new)
        changed = True
    if changed:
        with open(PATH, "w", encoding="utf-8") as f:
            f.write(text)
    fingerprint = hashlib.md5(text.encode("utf-8")).hexdigest()
    state = "OK" if fingerprint == AFTER else f"DIFFERENT (fingerprint {fingerprint})"
    print(f"{'changed' if changed else 'already done':<13} {PATH}  {state}")
    print("\nPATCH OK" if state == "OK" else "\nPATCH FAILED: send me this output")
    return 0 if state == "OK" else 1


if __name__ == "__main__":
    sys.exit(main())
