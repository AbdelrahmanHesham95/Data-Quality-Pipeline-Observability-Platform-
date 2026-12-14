"""The small rules behind step 6 of the second guided page (src/ui/guided_move.py), kept out of the page so they can be tested.

    naming_rows(small, staged, table_names, transforms, tables)   one grid: a line for each table, then one for each column
    apply_naming(rows, small, staged, table_names, transforms)    what the person typed, written back; returns the problems
    effective_names(staged, table_names)                          {source table: the name it will have in the warehouse}
    plan_rows(plan, options)                                      the dry-run table, with the name each table will get

A table line holds the name of the table in the warehouse (it starts as core_account for core.account). A column line holds
the name of the column in the warehouse and a tick "move": an unticked column is left out. A key column is always moved
(it can be renamed): it is how a row is recognised. The names of the tables go to MoveOptions.table_names (and into the
job file, under move: tables:), the names and the left-out columns of the columns go to the rename and drop parts of the
TableTransform of the table, which also holds the changes of values made on the older page.
"""
from __future__ import annotations

import re

from src.inspector.model import DatabaseMeta
from src.staging.mover import MovePlan, MoveOptions, move_plan_rows, moved_name
from src.staging.transform import TableTransform
from src.warehouse.loader import target_name

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}$")
WHOLE = "(the table)"


def effective_names(staged: dict[str, str] | list[str], table_names: dict[str, str]) -> dict[str, str]:
    return {t: (table_names.get(t) or target_name(t)) for t in staged}


def naming_rows(small: DatabaseMeta, staged: dict[str, str], table_names: dict[str, str],
                transforms: dict[str, TableTransform], tables: list[str] | None = None) -> list[dict]:
    rows = []
    names = effective_names(staged, table_names)
    for name in sorted(staged):
        if tables and name not in tables:
            continue
        table = small.table(name)
        tt = transforms.get(name)
        rows.append({"id": f"{name}|", "table": name, "column": WHOLE, "new name": names[name], "move": True})
        for column in table.columns:
            rows.append({"id": f"{name}|{column.name}", "table": name, "column": column.name,
                         "new name": (tt.rename.get(column.name, column.name) if tt else column.name),
                         "move": not (tt and column.name in tt.drop)})
    return rows


def _valid(name: str) -> bool:
    return bool(NAME.match(name))


def apply_naming(rows: list[dict], small: DatabaseMeta, staged: dict[str, str], table_names: dict[str, str],
                 transforms: dict[str, TableTransform]) -> list[str]:
    """Write the edited grid back. A table whose names are wrong is left as it was, and the problem is returned in words."""
    problems: list[str] = []
    by_table: dict[str, list[dict]] = {}
    for row in rows:
        by_table.setdefault(row["table"], []).append(row)
    wanted = dict(effective_names(staged, table_names))
    for name, lines in by_table.items():
        head = next((r for r in lines if r["column"] == WHOLE), None)
        if head is None:
            continue
        new = str(head.get("new name") or "").strip() or target_name(name)
        if not _valid(new):
            problems.append(f"{name}: the name '{new}' must start with a letter and use only letters, digits and _")
            continue
        wanted[name] = new
    seen: dict[str, str] = {}
    for name, new in wanted.items():
        other = seen.setdefault(new.lower(), name)
        if other != name:
            problems.append(f"{name} and {other} would both be called {new}: give one of them another name")
    clash = {t for t in wanted if sum(1 for n in wanted.values() if n.lower() == wanted[t].lower()) > 1}
    for name in by_table:
        if name in clash:
            continue
        table = small.table(name)
        keys = set(table.primary_key)
        rename, drop, final, bad = {}, [], [], []
        for row in by_table[name]:
            column = row["column"]
            if column == WHOLE:
                continue
            new = str(row.get("new name") or "").strip() or column
            if not _valid(new):
                bad.append(f"{name}.{column}: the name '{new}' must start with a letter and use only letters, digits and _")
                continue
            if not row.get("move") and column not in keys:
                drop.append(column)                       # a column that is left out keeps no new name
                continue
            if new != column:
                rename[column] = new
            final.append(new)
        repeated = sorted({n for n in final if [m.lower() for m in final].count(n.lower()) > 1})
        bad += [f"{name}: two columns would be called {n}" for n in repeated]
        if bad:
            problems += bad
            continue
        table_names_set(table_names, name, wanted[name])
        tt = transforms.get(name)
        if tt is None and (rename or drop):
            tt = transforms.setdefault(name, TableTransform(name))
        if tt is not None:
            tt.rename, tt.drop = rename, drop
    return problems


def table_names_set(table_names: dict[str, str], table: str, new: str) -> None:
    """Keep only the names that differ from the usual one, so the job file stays short."""
    if new == target_name(table):
        table_names.pop(table, None)
    else:
        table_names[table] = new


def plan_rows(plan: MovePlan, options: MoveOptions) -> list[dict]:
    """The dry run of the move, with "goes to" (schema.table in the warehouse) after the table."""
    rows = []
    for row in move_plan_rows(plan):
        rest = {k: v for k, v in row.items() if k != "table"}
        rows.append({"table": row["table"], "goes to": f"{options.clean_schema}.{moved_name(options, row['table'])}", **rest})
    return rows
