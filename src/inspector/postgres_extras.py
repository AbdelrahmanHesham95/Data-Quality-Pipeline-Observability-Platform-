"""PostgreSQL extras: what the portable reader cannot see, read from pg_catalog.

Procedures and functions, triggers, sequences, check constraints, true unique
constraints, comments, and (estimated) row counts. PostgreSQL keeps the row count in
pg_class.reltuples, which ANALYZE refreshes; it is an estimate, not an exact count.
"""
from __future__ import annotations

from sqlalchemy.engine import Engine

from src.inspector.extras_common import read_extras
from src.inspector.model import DatabaseMeta

NOT_SYSTEM = "n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\\_%'"

QUERIES = {
    "version": "SELECT version() AS version",
    "routines": f"""
        SELECT n.nspname AS schema_name, p.proname AS name,
               CASE WHEN p.prokind = 'p' THEN 'procedure' ELSE 'function' END AS kind
        FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace
        WHERE p.prokind IN ('f', 'p') AND {NOT_SYSTEM}
          AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
        ORDER BY n.nspname, p.proname
    """,
    "triggers": f"""
        SELECT n.nspname AS schema_name, t.tgname AS name,
               n.nspname AS table_schema, c.relname AS table_name
        FROM pg_trigger AS t
        JOIN pg_class AS c ON c.oid = t.tgrelid
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE NOT t.tgisinternal AND {NOT_SYSTEM}
        ORDER BY n.nspname, t.tgname
    """,
    "sequences": """
        SELECT schemaname AS schema_name, sequencename AS name,
               CAST(data_type AS text) AS data_type, start_value, increment_by AS increment
        FROM pg_sequences
        WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
        ORDER BY schemaname, sequencename
    """,
    "checks": f"""
        SELECT n.nspname AS schema_name, c.relname AS table_name, k.conname AS name,
               pg_get_constraintdef(k.oid) AS definition
        FROM pg_constraint AS k
        JOIN pg_class AS c ON c.oid = k.conrelid
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE k.contype = 'c' AND {NOT_SYSTEM}
        ORDER BY n.nspname, c.relname, k.conname
    """,
    "uniques": f"""
        SELECT n.nspname AS schema_name, c.relname AS table_name, k.conname AS name,
               a.attname AS column_name, u.ord AS position
        FROM pg_constraint AS k
        JOIN pg_class AS c ON c.oid = k.conrelid
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        CROSS JOIN LATERAL unnest(k.conkey) WITH ORDINALITY AS u(attnum, ord)
        JOIN pg_attribute AS a ON a.attrelid = c.oid AND a.attnum = u.attnum
        WHERE k.contype = 'u' AND {NOT_SYSTEM}
        ORDER BY n.nspname, c.relname, k.conname, u.ord
    """,
    "comments": f"""
        SELECT n.nspname AS schema_name, c.relname AS table_name,
               CAST(NULL AS text) AS column_name, d.description AS comment
        FROM pg_description AS d
        JOIN pg_class AS c ON c.oid = d.objoid AND d.classoid = 'pg_class'::regclass
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE d.objsubid = 0 AND c.relkind IN ('r', 'v') AND {NOT_SYSTEM}
        UNION ALL
        SELECT n.nspname, c.relname, a.attname, d.description
        FROM pg_description AS d
        JOIN pg_class AS c ON c.oid = d.objoid AND d.classoid = 'pg_class'::regclass
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        JOIN pg_attribute AS a ON a.attrelid = c.oid AND a.attnum = d.objsubid
        WHERE d.objsubid > 0 AND c.relkind IN ('r', 'v') AND {NOT_SYSTEM}
    """,
    "row_counts": f"""
        SELECT n.nspname AS schema_name, c.relname AS table_name,
               CAST(c.reltuples AS bigint) AS row_count
        FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE c.relkind = 'r' AND c.reltuples >= 0 AND {NOT_SYSTEM}
    """,
}


def read_postgres_extras(engine: Engine, meta: DatabaseMeta) -> list[str]:
    return read_extras(engine, meta, QUERIES)
