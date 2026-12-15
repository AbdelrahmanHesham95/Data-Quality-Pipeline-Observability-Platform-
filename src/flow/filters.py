"""The row filter of one table, built from clicks instead of typed SQL (Step 3 of the guided page).

A filter is one small dictionary:  {"column": "status", "op": "equals", "value": "ACTIVE", "value2": ""}.
Several filters are joined with AND. build_where() turns them into the plain condition that the copy already uses
(TablePick.where), so the copy, the job file and the checks need to know nothing new.

    kind_of(generic_type)                    text, number, date, flag or other
    operators_for(generic_type)              the conditions that make sense for a column of this type
    values_needed(op)                        how many values a condition takes: 0, 1, 2, or "many" (a list)
    describe(filter)                         the filter in words, for the list on the page
    condition_sql(filter, type, quote, dialect)   one filter as SQL; ValueError says what is wrong in plain words
    build_where(filters, table, quote, dialect)   all filters joined with AND
    filter_problems(table, filters)          what is wrong with the filters of a table, in plain words

Every value is turned into a literal here (text in quotes with the quote doubled, a number only if it is a number, a
date only if it is a date), so a value can never add SQL of its own.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Callable

from src.inspector.model import Table

TEXT_OPS = ["equals", "does not equal", "contains", "starts with", "ends with", "is one of", "is empty", "is not empty"]
NUMBER_OPS = ["equals", "does not equal", "is more than", "is at least", "is less than", "is at most", "is between",
              "is one of", "is empty", "is not empty"]
DATE_OPS = ["is on", "is before", "is after", "is on or before", "is on or after", "is between", "is empty", "is not empty"]
FLAG_OPS = ["is true", "is false", "is empty", "is not empty"]
OTHER_OPS = ["is empty", "is not empty"]
OPS = {"text": TEXT_OPS, "number": NUMBER_OPS, "date": DATE_OPS, "flag": FLAG_OPS, "other": OTHER_OPS}

MAX_LIST = 200                       # values in one "is one of" (Oracle refuses more than 1000)
ESCAPE = "!"                         # the escape character of LIKE, so that % and _ typed by a person mean themselves

_COMPARE = {"equals": "=", "does not equal": "<>", "is more than": ">", "is at least": ">=", "is less than": "<",
            "is at most": "<="}


def kind_of(generic_type: str) -> str:
    return {"string": "text", "integer": "number", "decimal": "number", "date": "date", "timestamp": "date",
            "boolean": "flag"}.get(generic_type or "", "other")


def operators_for(generic_type: str) -> list[str]:
    return list(OPS[kind_of(generic_type)])


def values_needed(op: str):
    if op in ("is empty", "is not empty", "is true", "is false"):
        return 0
    if op == "is between":
        return 2
    if op == "is one of":
        return "many"
    return 1


def new_filter(column: str, op: str, value: str = "", value2: str = "") -> dict:
    return {"column": str(column), "op": str(op), "value": str(value or ""), "value2": str(value2 or "")}


def describe(f: dict) -> str:
    need = values_needed(f["op"])
    if need == 0:
        return f"{f['column']} {f['op']}"
    if need == 2:
        return f"{f['column']} {f['op']} {f['value']} and {f['value2']}"
    return f"{f['column']} {f['op']} {f['value']}"


# ---- literals ---------------------------------------------------------------------------------------------

def _text(value: str) -> str:
    """A text literal. The colon is escaped because SQLAlchemy reads :name inside text() as a parameter."""
    return "'" + value.replace("'", "''").replace(":", "\\:") + "'"


def _number(value: str) -> str:
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        raise ValueError(f"'{value}' is not a number") from None
    if not number.is_finite():
        raise ValueError(f"'{value}' is not a number")
    return format(number, "f")


def _day(value: str) -> date:
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        raise ValueError(f"'{value}' is not a date (use year-month-day, for example 2024-03-31)") from None


def _date_literal(day: date, generic_type: str, dialect: str) -> str:
    iso = day.isoformat()
    if dialect == "mssql":
        return f"'{iso.replace('-', '')}'"
    if dialect == "oracle":
        return f"DATE '{iso}'"
    if dialect.startswith("teradata"):
        return f"TIMESTAMP '{iso} 00:00:00'" if generic_type == "timestamp" else f"DATE '{iso}'"
    return f"'{iso} 00:00:00'" if generic_type == "timestamp" else f"'{iso}'"


def _like(value: str, before: str, after: str) -> str:
    safe = value
    for char in (ESCAPE, "%", "_", "["):
        safe = safe.replace(char, ESCAPE + char)
    return _text(before + safe + after) + f" ESCAPE '{ESCAPE}'"


# ---- one filter -------------------------------------------------------------------------------------------

def condition_sql(f: dict, generic_type: str, quote: Callable[[str], str] = str, dialect: str = "") -> str:
    op, kind, name = f["op"], kind_of(generic_type), quote(f["column"])
    if op not in OPS[kind]:
        raise ValueError(f"'{op}' cannot be used on the column {f['column']} ({generic_type or 'unknown type'})")
    value, value2, need = f.get("value", ""), f.get("value2", ""), values_needed(op)
    if need and not str(value).strip():
        raise ValueError(f"type a value for {f['column']} {op}")
    if need == 2 and not str(value2).strip():
        raise ValueError(f"type the second value for {f['column']} {op}")

    if op == "is empty":
        return f"({name} IS NULL OR {name} = '')" if kind == "text" else f"{name} IS NULL"
    if op == "is not empty":
        return f"({name} IS NOT NULL AND {name} <> '')" if kind == "text" else f"{name} IS NOT NULL"
    if kind == "flag":
        true, false = ("TRUE", "FALSE") if dialect == "postgresql" else ("1", "0")
        return f"{name} = {true if op == 'is true' else false}"

    if kind == "text":
        if op in ("equals", "does not equal"):
            return f"{name} {_COMPARE[op]} {_text(value)}"
        if op == "is one of":
            items = [v.strip() for v in value.split(",") if v.strip()]
            return _in_list(name, [_text(v) for v in items])
        before, after = {"contains": ("%", "%"), "starts with": ("", "%"), "ends with": ("%", "")}[op]
        return f"{name} LIKE {_like(value, before, after)}"

    if kind == "number":
        if op == "is between":
            return f"{name} BETWEEN {_number(value)} AND {_number(value2)}"
        if op == "is one of":
            items = [v.strip() for v in value.split(",") if v.strip()]
            return _in_list(name, [_number(v) for v in items])
        return f"{name} {_COMPARE[op]} {_number(value)}"

    return _date_sql(f, generic_type, name, dialect)      # kind == "date"


def _in_list(name: str, items: list[str]) -> str:
    if not items:
        raise ValueError(f"type at least one value for {name}, separated by commas")
    if len(items) > MAX_LIST:
        raise ValueError(f"a list may hold {MAX_LIST} values at most (this one has {len(items)})")
    return f"{name} IN ({', '.join(items)})"


def _date_sql(f: dict, generic_type: str, name: str, dialect: str) -> str:
    """A date column compares whole days. A timestamp column holds a time too, so 'on 5 May' means from 5 May 00:00 up to 6 May 00:00."""
    op = f["op"]
    first = _day(f["value"])
    lit = lambda day: _date_literal(day, generic_type, dialect)
    stamp = generic_type == "timestamp"
    nxt = lambda day: day + timedelta(days=1)
    if op == "is between":
        last = _day(f["value2"])
        if last < first:
            raise ValueError("the second date is before the first")
        return f"{name} >= {lit(first)} AND {name} < {lit(nxt(last))}" if stamp \
            else f"{name} BETWEEN {lit(first)} AND {lit(last)}"
    if op == "is on":
        return f"{name} >= {lit(first)} AND {name} < {lit(nxt(first))}" if stamp else f"{name} = {lit(first)}"
    if op == "is before":
        return f"{name} < {lit(first)}"
    if op == "is on or after":
        return f"{name} >= {lit(first)}"
    if op == "is after":
        return f"{name} >= {lit(nxt(first))}" if stamp else f"{name} > {lit(first)}"
    return f"{name} < {lit(nxt(first))}" if stamp else f"{name} <= {lit(first)}"       # is on or before


# ---- all the filters of a table ---------------------------------------------------------------------------

def build_where(filters: list[dict], table: Table, quote: Callable[[str], str] = str, dialect: str = "") -> str:
    types = {c.name: c.generic_type for c in table.columns}
    parts = []
    for n, f in enumerate(filters, 1):
        if f["column"] not in types:
            raise ValueError(f"filter {n}: the column {f['column']} is not in the table")
        try:
            sql = condition_sql(f, types[f["column"]], quote, dialect)
        except ValueError as why:
            raise ValueError(f"filter {n}: {why}") from None
        parts.append(f"({sql})" if re.search(r"\b(AND|OR)\b", sql) and len(filters) > 1 else sql)
    return " AND ".join(parts)


def filter_problems(table: Table, filters: list[dict]) -> list[str]:
    """Why the filters cannot be used, in plain words (a column that is gone, a value that is not a number, ...)."""
    try:
        build_where(filters, table)
    except ValueError as why:
        return [str(why)]
    return []
