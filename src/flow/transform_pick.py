"""Transformations by clicking: choose a column, choose a change, see five rows before and after.

The transformations themselves live in src/staging/transform.py (a table, its columns and a list of changes). This
file is what the page needs around them:

    changes_for(kind)         the changes that make sense for a column of this kind, in words
    parse_argument(op, text)  what a person typed ("a -> b", "M=Male, F=Female", "2") as the argument of a change
    parse_constant(text)      the value of an added column: a number, true/false, $now or text
    add_change / remove_change    edit a TableTransform
    transforms_yaml(...)      the transformations as the YAML file that src/staging/transform.py reads
    preview(...)              the first rows of a staged table, as they are and as they would move
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import yaml
from sqlalchemy import select
from sqlalchemy.engine import Engine

from src.checks.rows import primary_key
from src.staging.transform import NO_ARGUMENT, NOW, TableTransform, kind_of, now_utc, prepare
from src.warehouse.loader import _generic, read_source

CHANGES = {
    "trim": "remove spaces at the start and the end",
    "upper": "UPPER CASE",
    "lower": "lower case",
    "title": "Title Case",
    "empty_to_null": "an empty text becomes a missing value",
    "digits_only": "keep only the digits",
    "replace": "replace a text with another one",
    "default": "give a missing value this value",
    "map": "change listed values (for example M=Male)",
    "round": "round to a number of decimals",
    "abs": "remove the minus sign",
}
FOR_KIND = {
    "text": ["trim", "upper", "lower", "title", "empty_to_null", "digits_only", "replace", "default", "map"],
    "int": ["default", "map", "abs"],
    "decimal": ["default", "round", "abs"],
    "date": ["default"],
    "datetime": ["default"],
    "bool": [],
    "other": [],
}
HINT = {"replace": "find -> with   (for example: N/A -> )", "map": "old=new, old=new   (for example: M=Male, F=Female)",
        "round": "a number of decimals from 0 to 10", "default": "the value to use, for example UNKNOWN or 0"}


def changes_for(kind: str) -> list[tuple[str, str]]:
    return [(op, CHANGES[op]) for op in FOR_KIND.get(kind, [])]


def needs_argument(op: str) -> bool:
    return op not in NO_ARGUMENT


def parse_argument(op: str, text: str):
    """The argument of a change from what was typed. Raises ValueError (plain words) when it cannot be understood."""
    if op in NO_ARGUMENT:
        return None
    if op == "replace":
        if "->" not in text:
            raise ValueError("write it as: find -> with")
        find, new = text.split("->", 1)
        find, new = find.strip(), new.strip()
        if not find:
            raise ValueError("the text to find is empty")
        return [find, new]
    if op == "map":
        pairs = {}
        for part in text.split(","):
            if not part.strip():
                continue
            if "=" not in part:
                raise ValueError("write the pairs as: old=new, old=new")
            old, new = part.split("=", 1)
            pairs[old.strip()] = new.strip()
        if not pairs:
            raise ValueError("give at least one pair, old=new")
        return pairs
    if op == "round":
        try:
            number = int(text.strip())
        except ValueError:
            raise ValueError("give a whole number from 0 to 10") from None
        if not 0 <= number <= 10:
            raise ValueError("give a whole number from 0 to 10")
        return number
    if op == "default":
        if text == "":
            raise ValueError("give the value to use")
        return text
    raise ValueError(f"unknown change {op}")


def parse_constant(text: str):
    """The value of an added column: $now, true/false, a whole number, a decimal number, or text."""
    value = text.strip()
    if value == NOW:
        return NOW
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    try:
        return int(value)
    except ValueError:
        pass
    try:
        float(value)
        return float(value)
    except ValueError:
        return text


def add_change(tt: TableTransform, column: str, op: str, argument=None) -> None:
    tt.columns.setdefault(str(column), []).append((op, argument))


def remove_change(tt: TableTransform, column: str, position: int) -> None:
    changes = tt.columns.get(column, [])
    if 0 <= position < len(changes):
        del changes[position]
    if not changes:
        tt.columns.pop(column, None)


def change_text(op: str, argument) -> str:
    return op if argument is None else f"{op} {argument}"


def transforms_yaml(transforms: dict[str, TableTransform], header: str = "") -> str:
    """The transformations as a YAML file (empty tables are left out). src/staging/transform.py reads it back."""
    tables = {}
    for name, tt in transforms.items():
        if tt.empty:
            continue
        spec = {}
        if tt.columns:
            spec["columns"] = {str(c): [op if arg is None else {op: arg} for op, arg in changes]
                               for c, changes in tt.columns.items()}
        if tt.rename:
            spec["rename"] = {str(a): str(b) for a, b in tt.rename.items()}
        if tt.drop:
            spec["drop"] = [str(c) for c in tt.drop]
        if tt.add:
            spec["add"] = dict(tt.add)
        tables[name] = spec
    body = yaml.safe_dump({"tables": tables}, sort_keys=False, default_flow_style=None, width=10000)
    return (header.rstrip() + "\n" if header else "") + body


def _show(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    return value


def preview(staging: Engine, staged_name: str, tt: TableTransform | None, keys: list[str] | None = None,
            n: int = 5) -> dict:
    """The first n rows of a staged table, as they are and as they would move.

    Returns {"before": [dict], "after": [dict], "problems": [str], "lines": [str]}. When the changes do not fit
    the table, "problems" says why and "after" is empty."""
    src = read_source(staging, staged_name)
    keys = primary_key(staging, staged_name) if keys is None else keys
    columns = [(c.name, _generic(c.type)[0]) for c in src.columns]
    prepared = prepare(tt, columns, keys, staged_name)
    order = [src.c[k] for k in keys if k in src.c] or [src.c[columns[0][0]]]
    with staging.connect() as conn:
        raw = conn.execute(select(src).order_by(*order).limit(n)).all()
    before = [{str(name): _show(value) for (name, _), value in zip(columns, row)} for row in raw]
    after = []
    if not prepared.problems:
        now = now_utc()
        after = [{k: _show(v) for k, v in prepared.apply(list(row), now).items()} for row in raw]
    return {"before": before, "after": after, "problems": list(prepared.problems), "lines": list(prepared.lines)}


def kinds_of_staged(staging: Engine, staged_name: str) -> dict[str, str]:
    """{column: kind} for a staged table, where kind is text, int, decimal, date, datetime, bool or other."""
    return {str(c.name): kind_of(_generic(c.type)[0]) for c in read_source(staging, staged_name).columns}
