"""SQL Server extras: what the portable reader cannot see.

Reads procedures, functions, triggers, sequences, check constraints, true
unique constraints, comments (extended properties) and row counts from
SQL Server's own catalog views (the sys.* views).
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.inspector.model import (CheckConstraint, DatabaseMeta, Routine,
                                 Sequence, Trigger)
from src.inspector.portable import is_excluded

QUERIES = {
    "version": "SELECT @@VERSION AS version",
    "routines": """
        SELECT s.name AS schema_name, o.name AS name,
               CASE WHEN o.type = 'P' THEN 'procedure' ELSE 'function' END AS kind
        FROM sys.objects AS o
        JOIN sys.schemas AS s ON s.schema_id = o.schema_id
        WHERE o.type IN ('P', 'FN', 'IF', 'TF') AND o.is_ms_shipped = 0
        ORDER BY s.name, o.name
    """,
    "triggers": """
        SELECT ts.name AS schema_name, tr.name AS name,
               ps.name AS table_schema, po.name AS table_name
        FROM sys.triggers AS tr
        JOIN sys.objects AS tro ON tro.object_id = tr.object_id
        JOIN sys.schemas AS ts ON ts.schema_id = tro.schema_id
        JOIN sys.objects AS po ON po.object_id = tr.parent_id
        JOIN sys.schemas AS ps ON ps.schema_id = po.schema_id
        WHERE tr.parent_class = 1 AND tr.is_ms_shipped = 0
        ORDER BY ts.name, tr.name
    """,
    "sequences": """
        SELECT s.name AS schema_name, q.name AS name, t.name AS data_type,
               CAST(q.start_value AS BIGINT) AS start_value,
               CAST(q.increment AS BIGINT) AS increment
        FROM sys.sequences AS q
        JOIN sys.schemas AS s ON s.schema_id = q.schema_id
        JOIN sys.types AS t ON t.user_type_id = q.user_type_id
        ORDER BY s.name, q.name
    """,
    "checks": """
        SELECT s.name AS schema_name, o.name AS table_name,
               c.name AS name, c.definition AS definition
        FROM sys.check_constraints AS c
        JOIN sys.objects AS o ON o.object_id = c.parent_object_id
        JOIN sys.schemas AS s ON s.schema_id = o.schema_id
        ORDER BY s.name, o.name, c.name
    """,
    "uniques": """
        SELECT s.name AS schema_name, o.name AS table_name, k.name AS name,
               c.name AS column_name, ic.key_ordinal AS position
        FROM sys.key_constraints AS k
        JOIN sys.objects AS o ON o.object_id = k.parent_object_id
        JOIN sys.schemas AS s ON s.schema_id = o.schema_id
        JOIN sys.index_columns AS ic
             ON ic.object_id = k.parent_object_id AND ic.index_id = k.unique_index_id
        JOIN sys.columns AS c
             ON c.object_id = ic.object_id AND c.column_id = ic.column_id
        WHERE k.type = 'UQ' AND ic.is_included_column = 0
        ORDER BY s.name, o.name, k.name, ic.key_ordinal
    """,
    "comments": """
        SELECT s.name AS schema_name, o.name AS table_name, c.name AS column_name,
               CAST(ep.value AS NVARCHAR(4000)) AS comment
        FROM sys.extended_properties AS ep
        JOIN sys.objects AS o ON o.object_id = ep.major_id
        JOIN sys.schemas AS s ON s.schema_id = o.schema_id
        LEFT JOIN sys.columns AS c
               ON c.object_id = ep.major_id AND c.column_id = ep.minor_id AND ep.minor_id > 0
        WHERE ep.class = 1 AND ep.name = N'MS_Description'
    """,
    "row_counts": """
        SELECT s.name AS schema_name, t.name AS table_name, SUM(p.rows) AS row_count
        FROM sys.tables AS t
        JOIN sys.schemas AS s ON s.schema_id = t.schema_id
        JOIN sys.partitions AS p ON p.object_id = t.object_id AND p.index_id IN (0, 1)
        GROUP BY s.name, t.name
    """,
}


def apply_extras(meta: DatabaseMeta, data: dict[str, list[dict]]) -> None:
    """Copy the catalog rows into the metadata model."""
    skip = lambda schema: is_excluded(schema, meta.dialect)  # noqa: E731

    if data["version"]:
        meta.version = str(data["version"][0]["version"]).splitlines()[0].strip()

    for r in data["routines"]:
        if not skip(r["schema_name"]):
            meta.routines.append(Routine(r["schema_name"], r["name"], r["kind"]))
    for r in data["triggers"]:
        if not skip(r["schema_name"]):
            meta.triggers.append(Trigger(r["schema_name"], r["name"],
                                         r["table_schema"], r["table_name"]))
    for r in data["sequences"]:
        if not skip(r["schema_name"]):
            meta.sequences.append(Sequence(r["schema_name"], r["name"], r["data_type"],
                                           r["start_value"], r["increment"]))

    for r in data["checks"]:
        t = meta.table(f"{r['schema_name']}.{r['table_name']}")
        if t is not None:
            t.check_constraints.append(CheckConstraint(r["name"], r["definition"]))

    # True unique constraints replace the guess made from the index list.
    grouped: dict[tuple[str, str], dict[str, list[str]]] = {}
    for r in data["uniques"]:
        key = (r["schema_name"], r["table_name"])
        grouped.setdefault(key, {}).setdefault(r["name"], []).append(r["column_name"])
    for (schema, table_name), constraints in grouped.items():
        t = meta.table(f"{schema}.{table_name}")
        if t is None:
            continue
        t.unique_constraints = list(constraints.values())
        # the index behind a unique constraint has the same name; list it only once
        t.indexes = [i for i in t.indexes if i.name not in constraints]

    for r in data["comments"]:
        t = meta.table(f"{r['schema_name']}.{r['table_name']}")
        if t is None:
            continue
        if r["column_name"] is None:
            t.comment = r["comment"]
        else:
            for c in t.columns:
                if c.name == r["column_name"]:
                    c.comment = r["comment"]

    for r in data["row_counts"]:
        t = meta.table(f"{r['schema_name']}.{r['table_name']}")
        if t is not None:
            t.row_count = int(r["row_count"])


def read_mssql_extras(engine: Engine, meta: DatabaseMeta) -> None:
    """Run the catalog queries and add the results to an existing scan."""
    with engine.connect() as conn:
        data = {name: [dict(row._mapping) for row in conn.execute(text(sql))]
                for name, sql in QUERIES.items()}
    apply_extras(meta, data)
