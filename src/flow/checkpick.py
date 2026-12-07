"""Choosing checks the easy way: per table, per column, one click.

The checks of Phase 4 are suggested from the structure and the data of a table. In the guided flow the data is
already in the staging copy, so the suggestions are made from THAT copy and only for what was picked:

    profile_staged(...)       look at the staging copy (not the source again) and fill in the profile of each column
    suggestions_for(...)      suggested checks for the picked tables and columns; a hidden column only gets the
                              checks that are still true when its values are hidden
    column_rows(...)          one line per column of a table: "check this column", and what is suggested for it
    apply_column_rows(...)    take the ticks of those lines back into the list of ticked checks
    set_ticks(...)            tick or untick many suggestions at once (a whole table, a kind of check)
    only_columns(...)         keep only the checks that are about the columns you name

The checks keep the names of the SOURCE tables; src/staging/stage.py points them at the staging copy when they run.
"""
from __future__ import annotations

import copy

from src.checks.definition import CheckDef
from src.checks.sqlgen import split_name
from src.checks.suggest import Suggestion, suggest_checks
from src.flow.selection import Selection
from src.inspector.model import DatabaseMeta
from src.inspector.profile import profile_table
from src.ui.logic import CHECK_LABELS

WHOLE_TABLE = "(the whole table)"
# What is still true about a column whose values are hidden: a missing value stays missing, and a fingerprint of
# a value is as unique as the value. A shape or [REDACTED] keeps neither the values nor their uniqueness.
STILL_TRUE = {"hash": {"not_null", "unique"}, "shape": {"not_null"}, "redact": {"not_null"}}


def profile_staged(staging, small: DatabaseMeta, staged: dict[str, str]) -> list[str]:
    """Fill in Column.profile of the picked tables from the staging copy. Returns the tables that could not be profiled."""
    failed = []
    mapped = copy.deepcopy(small)
    for source_table, copy_table in zip(small.tables, mapped.tables):
        name = staged.get(source_table.full_name)
        if not name or source_table.kind != "table":
            continue
        copy_table.schema, copy_table.name = split_name(name)
        try:
            profile_table(staging, copy_table)
        except Exception:
            failed.append(source_table.full_name)
            continue
        for column, profiled in zip(source_table.columns, copy_table.columns):
            column.profile = profiled.profile
        first = next((c.profile for c in copy_table.columns if c.profile), None)
        if first:
            source_table.row_count = first.rows
    return failed


def suggestions_for(small: DatabaseMeta, selection: Selection) -> list[Suggestion]:
    """Suggested checks for the picked tables and columns, without checks that hidden values could not satisfy."""
    keep = []
    for suggestion in suggest_checks(small):
        check = suggestion.check
        hidden = selection.picks[check.table].hide if check.table in selection.picks else {}
        modes = {hidden[c] for c in check.columns if c in hidden}
        if modes and not all(check.type in STILL_TRUE[m] for m in modes):
            continue
        if check.type == "referential" and check.params.get("ref_table") not in selection.picks:
            continue
        keep.append(suggestion)
    return keep


def _first_column(check: CheckDef) -> str:
    return check.columns[0] if check.columns else WHOLE_TABLE


def column_rows(table, suggestions: list[Suggestion], ticked: dict[str, bool]) -> list[dict]:
    """One line per column of the table (and one for the whole table): is it checked, and what is suggested."""
    mine = [s for s in suggestions if s.check.table == table.full_name]
    rows = []
    for name in [WHOLE_TABLE] + [c.name for c in table.columns]:
        found = [s for s in mine if _first_column(s.check) == name]
        if name == WHOLE_TABLE and not found:
            continue
        kind = next((c.generic_type for c in table.columns if c.name == name), "")
        rows.append({"check": bool(found) and all(ticked.get(s.check.id, True) for s in found), "column": name,
                     "kind": kind, "suggested": ", ".join(_describe(s.check) for s in found) or "nothing suggested",
                     "n": len(found)})
    return rows


def _describe(check: CheckDef) -> str:
    label = CHECK_LABELS.get(check.type, check.type)
    return label + (" (" + ", ".join(check.columns) + ")" if len(check.columns) > 1 else "")


def apply_column_rows(table_name: str, rows: list[dict], suggestions: list[Suggestion], ticked: dict[str, bool]) -> None:
    """Take the ticks of column_rows() back: every suggestion on a ticked column is used, on an unticked one it is not."""
    wanted = {r["column"]: bool(r["check"]) for r in rows}
    for s in suggestions:
        if s.check.table == table_name and _first_column(s.check) in wanted:
            ticked[s.check.id] = wanted[_first_column(s.check)]


def set_ticks(ticked: dict[str, bool], suggestions: list[Suggestion], value: bool, tables: list[str] | None = None,
              kinds: list[str] | None = None) -> int:
    """Tick (or untick) the suggestions of the given tables and kinds of check. Returns how many were changed."""
    changed = 0
    for s in suggestions:
        if (tables and s.check.table not in tables) or (kinds and s.check.type not in kinds):
            continue
        if ticked.get(s.check.id, True) != value:
            changed += 1
        ticked[s.check.id] = value
    return changed


def only_columns(suggestions: list[Suggestion], ticked: dict[str, bool], columns: dict[str, list[str]]) -> int:
    """"Check only these columns". columns = {table: [column, ...]}; a table that is not named keeps all its checks.

    A check stays ticked when every column it is about is in the list (a check on the whole table stays). Returns how
    many suggestions were unticked."""
    unticked = 0
    for s in suggestions:
        wanted = columns.get(s.check.table)
        if wanted is None or not s.check.columns:
            continue
        if not set(s.check.columns) <= set(wanted):
            if ticked.get(s.check.id, True):
                unticked += 1
            ticked[s.check.id] = False
    return unticked
