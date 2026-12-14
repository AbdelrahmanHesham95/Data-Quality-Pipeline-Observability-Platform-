"""The small rules behind the second guided page (src/ui/page_guided.py), kept out of the page so they can be tested.

    column_grid(table, pick)              the rows of the grid of one table: copy yes or no, hide mode, what looks sensitive
    apply_grid(table, pick, rows)         what the person edited in that grid, written back into the pick
    hide_suggested(table, pick, on)       hide (or stop hiding) the columns whose names look sensitive
    all_suggested_hidden(table, pick)     True when every column that looks sensitive is hidden
    set_picked(selection, names)          make the picked tables exactly these; True when something changed
    copy_signature(selection, schema, label)   what a copy was made from; a different signature means the copy is old
    grid_key(prefix, version, names)      the widget key of a grid: it changes when the rows shown change
"""
from __future__ import annotations

import zlib

from src.flow.selection import Selection, TablePick, sensitive_columns
from src.inspector.model import Table
from src.results.masking import MODES

NOT_HIDDEN = "no"
HIDE_CHOICES = [NOT_HIDDEN] + list(MODES)


def column_grid(table: Table, pick: TablePick) -> list[dict]:
    keys = set(table.primary_key)
    chosen = set(pick.chosen(table))
    suggested = sensitive_columns(table)
    return [{"copy": c.name in chosen, "column": c.name, "type": c.generic_type or "", "key": "key" if c.name in keys else "",
             "hide": pick.hide.get(c.name, NOT_HIDDEN), "looks sensitive": suggested.get(c.name, "")}
            for c in table.columns]


def apply_grid(table: Table, pick: TablePick, rows: list[dict]) -> None:
    """A key column is always copied and never hidden: it is how a row is recognised."""
    keys = set(table.primary_key)
    names = [c.name for c in table.columns]
    copied = {r["column"] for r in rows if r.get("copy")} | keys
    pick.columns = None if copied >= set(names) else [n for n in names if n in copied]
    hide = {}
    for r in rows:
        mode = r.get("hide") or NOT_HIDDEN
        if r["column"] in copied and r["column"] not in keys and mode in MODES:
            hide[r["column"]] = mode
    pick.hide = hide


def hide_suggested(table: Table, pick: TablePick, on: bool) -> None:
    keys = set(table.primary_key)
    chosen = set(pick.chosen(table))
    for column, mode in sensitive_columns(table).items():
        if column in keys or column not in chosen:
            continue
        if on:
            pick.hide.setdefault(column, mode)
        else:
            pick.hide.pop(column, None)


def all_suggested_hidden(table: Table, pick: TablePick) -> bool:
    keys = set(table.primary_key)
    chosen = set(pick.chosen(table))
    wanted = [c for c in sensitive_columns(table) if c in chosen and c not in keys]
    return bool(wanted) and all(c in pick.hide for c in wanted)


def set_picked(selection: Selection, names: list[str]) -> bool:
    changed = False
    for name in list(selection.picks):
        if name not in names:
            selection.remove(name)
            changed = True
    for name in names:
        if name not in selection.picks:
            selection.add(name)
            changed = True
    return changed


def copy_signature(selection: Selection, schema: str, label: str) -> tuple:
    return (schema, str(selection.to_dict()), label)


def grid_key(prefix: str, version: int, names: list[str]) -> str:
    """A grid that shows other rows must not inherit the edits made to the rows it showed before."""
    return f"{prefix}_{version}_{zlib.crc32('|'.join(names).encode()):08x}"
