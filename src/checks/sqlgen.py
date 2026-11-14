"""Turn a check definition into SQL, using SQLAlchemy Core.

For every check we build up to three queries. All of them run INSIDE the
database, so only small answers travel back to Python:

    total   how many rows were examined
    failed  how many of them break the rule
    sample  a few of the failing rows (a limited list, never the whole table)

SQLAlchemy writes the final SQL for the database it talks to (TOP for SQL
Server, LIMIT for PostgreSQL, FETCH FIRST for Oracle), so this file does not
contain any database-specific SQL.
"""
from __future__ import annotations

import operator
import re
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import (Date, and_, case, cast, column, exists, func,
                        literal, literal_column, not_, or_, select, table, text)
from sqlalchemy.sql import Select

from src.checks.definition import CheckDef

OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt,
       ">=": operator.ge, "=": operator.eq, "!=": operator.ne}

FORBIDDEN_WORDS = ("insert", "update", "delete", "drop", "alter", "create",
                   "truncate", "merge", "exec", "execute", "grant", "revoke")


@dataclass
class CheckQueries:
    total: Select | None
    failed: Select
    sample: Select | None
    sample_columns: list[str]


def split_name(full_name: str) -> tuple[str, str]:
    schema, name = full_name.split(".", 1)
    return schema, name


def _bound(value):
    """Turn a value from the YAML file into something SQL can compare with."""
    if value == "now":
        return func.current_timestamp()
    if value == "today":
        return cast(func.current_timestamp(), Date)
    if isinstance(value, str):                    # an ISO date written as text
        parsed = datetime.fromisoformat(value)
        return literal(parsed.date() if len(value) == 10 else parsed)
    if isinstance(value, (date, datetime)):
        return literal(value)
    return literal(value)


def clean_select(sql: str) -> str:
    """Accept only one plain SELECT. (The read-only database login is the real guard.)"""
    sql = sql.strip().rstrip(";").strip()
    if ";" in sql:
        raise ValueError("custom sql must be a single statement")
    if not re.match(r"(?is)^(select|with)\b", sql):
        raise ValueError("custom sql must start with SELECT or WITH")
    words = set(re.findall(r"[a-z_]+", sql.lower()))
    bad = sorted(words & set(FORBIDDEN_WORDS))
    if bad:
        raise ValueError(f"custom sql may not contain: {', '.join(bad)}")
    return sql


def build_queries(check: CheckDef, key_columns: list[str] | tuple[str, ...] = (),
                  sample_limit: int = 20) -> CheckQueries | None:
    """Build the queries for one check. Returns None for checks that need no SQL."""
    if check.type == "column_type":
        return None                               # answered from the scan, not from the data

    if check.type == "custom_sql":
        sql = clean_select(check.params["sql"])
        source = text(f"({sql}) c")
        total = None
        if check.table:
            schema, name = split_name(check.table)
            total = select(func.count()).select_from(table(name, schema=schema))
        return CheckQueries(
            total=total,
            failed=select(func.count()).select_from(source),
            sample=select(literal_column("*")).select_from(source).limit(sample_limit),
            sample_columns=[],
        )

    schema, name = split_name(check.table)
    sample_cols = list(dict.fromkeys([*key_columns, *check.columns]))
    t = table(name, *[column(c) for c in sample_cols], schema=schema)
    cols = [t.c[c] for c in check.columns]
    total = select(func.count()).select_from(t)

    def counted(condition) -> Select:
        return select(func.count()).select_from(t).where(condition)

    def listed(condition) -> Select:
        query = select(*[t.c[c] for c in sample_cols]).where(condition)
        if key_columns:                           # same order every time, easy to compare
            query = query.order_by(*[t.c[k] for k in key_columns])
        return query.limit(sample_limit)          # limit(None) means "no limit"

    kind, p = check.type, check.params

    if kind == "not_null":
        failing = or_(*[c.is_(None) for c in cols])

    elif kind == "unique":
        keys = cols
        has_values = and_(*[k.is_not(None) for k in keys])
        rows = select(func.count()).select_from(t).where(has_values).scalar_subquery()
        groups = select(*keys).where(has_values).group_by(*keys).subquery()
        distinct = select(func.count()).select_from(groups).scalar_subquery()
        # a failing row is one beyond the first of its group
        failed = select(rows - distinct)
        dup = (select(*keys).where(has_values).group_by(*keys)
               .having(func.count() > 1).subquery("d"))
        on = and_(*[t.c[c] == dup.c[c] for c in check.columns])
        sample = (select(*[t.c[c] for c in sample_cols])
                  .select_from(t.join(dup, on)).order_by(*keys).limit(sample_limit))
        return CheckQueries(total, failed, sample, sample_cols)

    elif kind == "pattern":
        c = cols[0]
        failing = and_(c.is_not(None), not_(c.like(p["like"])))

    elif kind == "allowed_values":
        c = cols[0]
        failing = and_(c.is_not(None), c.not_in(p["values"]))

    elif kind == "forbidden_values":
        failing = cols[0].in_(p["values"])

    elif kind == "range":
        c = cols[0]
        parts = []
        if "min" in p:
            parts.append(c < _bound(p["min"]))
        if "max" in p:
            parts.append(c > _bound(p["max"]))
        failing = and_(c.is_not(None), or_(*parts))

    elif kind == "referential":
        c = cols[0]
        ref_schema, ref_name = split_name(p["ref_table"])
        parent = table(ref_name, column(p["ref_column"]), schema=ref_schema)
        found = exists(select(literal_column("1")).select_from(parent)
                       .where(parent.c[p["ref_column"]] == c))
        failing = and_(c.is_not(None), not_(found))

    elif kind == "column_compare":
        left, right = cols
        failing = and_(left.is_not(None), right.is_not(None),
                       not_(OPS[p["op"]](left, right)))

    elif kind == "row_count":
        count = select(func.count()).select_from(t).scalar_subquery()
        outside = []
        if "min" in p:
            outside.append(count < p["min"])
        if "max" in p:
            outside.append(count > p["max"])
        failed = select(case((or_(*outside), count), else_=0))
        return CheckQueries(total, failed, None, [])

    else:
        raise ValueError(f"no SQL generator for check type '{kind}'")

    return CheckQueries(total, counted(failing), listed(failing), sample_cols)


def failing_rows_query(check: CheckDef, key_columns: list[str] | tuple[str, ...] = (),
                       limit: int | None = None) -> Select | None:
    """The failing rows themselves: key columns first, then the checked columns.

    limit=None returns every failing row.
    """
    queries = build_queries(check, key_columns=key_columns, sample_limit=limit)
    return None if queries is None else queries.sample
