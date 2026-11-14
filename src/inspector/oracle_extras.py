"""Oracle extras: what the portable reader cannot see, read from the ALL_* views.

The ALL_* views show only what the connected login may see, which is exactly right for
a read-only checker. Oracle writes ordinary names in UPPER CASE; they are turned to lower
case so they match the names the portable reader already shows.

Row counts come from the optimizer statistics (ALL_TABLES.NUM_ROWS), so they are
estimates and are empty until statistics have been gathered.
"""
from __future__ import annotations

from sqlalchemy.engine import Engine

from src.inspector.extras_common import read_extras
from src.inspector.model import DatabaseMeta

# owners that Oracle itself maintains are never reported
OWN = "EXISTS (SELECT 1 FROM all_users u WHERE u.username = {col} AND u.oracle_maintained = 'N')"

QUERIES = {
    "version": "SELECT banner AS version FROM v$version WHERE banner LIKE 'Oracle%' FETCH FIRST 1 ROWS ONLY",
    "routines": f"""
        SELECT o.owner AS schema_name, o.object_name AS name, LOWER(o.object_type) AS kind
        FROM all_objects o
        WHERE o.object_type IN ('PROCEDURE', 'FUNCTION') AND {OWN.format(col='o.owner')}
        ORDER BY o.owner, o.object_name
    """,
    "triggers": f"""
        SELECT t.owner AS schema_name, t.trigger_name AS name,
               t.table_owner AS table_schema, t.table_name AS table_name
        FROM all_triggers t
        WHERE t.base_object_type = 'TABLE' AND {OWN.format(col='t.owner')}
        ORDER BY t.owner, t.trigger_name
    """,
    "sequences": f"""
        SELECT s.sequence_owner AS schema_name, s.sequence_name AS name, 'NUMBER' AS data_type,
               s.min_value AS start_value, s.increment_by AS increment
        FROM all_sequences s
        WHERE {OWN.format(col='s.sequence_owner')}
        ORDER BY s.sequence_owner, s.sequence_name
    """,
    "checks": f"""
        SELECT c.owner AS schema_name, c.table_name AS table_name, c.constraint_name AS name,
               c.search_condition_vc AS definition
        FROM all_constraints c
        WHERE c.constraint_type = 'C' AND {OWN.format(col='c.owner')}
          AND c.search_condition_vc NOT LIKE '%IS NOT NULL'
        ORDER BY c.owner, c.table_name, c.constraint_name
    """,
    "uniques": f"""
        SELECT c.owner AS schema_name, c.table_name AS table_name, c.constraint_name AS name,
               cc.column_name AS column_name, cc.position AS position
        FROM all_constraints c
        JOIN all_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
        WHERE c.constraint_type = 'U' AND {OWN.format(col='c.owner')}
        ORDER BY c.owner, c.table_name, c.constraint_name, cc.position
    """,
    "comments": f"""
        SELECT t.owner AS schema_name, t.table_name AS table_name,
               CAST(NULL AS VARCHAR2(128)) AS column_name, t.comments AS "comment"
        FROM all_tab_comments t
        WHERE t.comments IS NOT NULL AND {OWN.format(col='t.owner')}
        UNION ALL
        SELECT c.owner, c.table_name, c.column_name, c.comments
        FROM all_col_comments c
        WHERE c.comments IS NOT NULL AND {OWN.format(col='c.owner')}
    """,
    "row_counts": f"""
        SELECT t.owner AS schema_name, t.table_name AS table_name, t.num_rows AS row_count
        FROM all_tables t
        WHERE t.num_rows IS NOT NULL AND {OWN.format(col='t.owner')}
    """,
}


def read_oracle_extras(engine: Engine, meta: DatabaseMeta) -> list[str]:
    return read_extras(engine, meta, QUERIES, normalize_names=True)
