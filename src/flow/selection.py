"""What to copy: the tables, the columns of each table, an optional row filter, and how to treat sensitive columns.

A Selection is plain data. It can be narrowed from the scan (narrow), checked against the scan (problems), and saved
in a job file (to_dict / from_dict). It never holds a password.

    TablePick.columns   None means every column. Primary key columns are always copied: they identify the rows.
    TablePick.hide      {column: "hash" | "shape" | "redact"}: the column is copied, but its values are hidden
    TablePick.where     a filter, for example  status = 'ACTIVE'  (only the rows that match are copied)
    TablePick.filters   the same filter as clicked together on the page: [{"column", "op", "value", "value2"}, ...]
    TablePick.row_limit 0 means every row; otherwise the first N rows (in key order, so the same rows every time)
"""
from __future__ import annotations

import copy
import re
from dataclasses import asdict, dataclass, field

from src.flow.filters import filter_problems, new_filter
from src.inspector.model import DatabaseMeta, Table
from src.results.masking import MODES, mode_from_name

FORBIDDEN = ("insert", "update", "delete", "drop", "alter", "create", "truncate", "merge", "exec", "execute",
             "grant", "revoke", "select", "union", "into", "call")


def validate_where(where: str) -> list[str]:
    """Why a row filter is refused, in plain words. Empty when it is fine. (The read-only login is the real guard.)"""
    text_ = where.strip()
    if not text_:
        return []
    found = []
    if ";" in text_:
        found.append("a filter must be one condition, without a semicolon")
    if "--" in text_ or "/*" in text_:
        found.append("a filter may not contain comments")
    words = set(re.findall(r"[a-z_]+", re.sub(r"'[^']*'", "''", text_.lower())))
    bad = sorted(words & set(FORBIDDEN))
    if bad:
        found.append("a filter may not use the word(s): " + ", ".join(bad))
    if text_.count("(") != text_.count(")"):
        found.append("the brackets in the filter do not match")
    return found


@dataclass
class TablePick:
    table: str
    columns: list[str] | None = None
    hide: dict[str, str] = field(default_factory=dict)
    where: str = ""
    row_limit: int = 0
    filters: list = field(default_factory=list)   # the row filter as clicked together (src/flow/filters.py); where is built from it

    def chosen(self, table: Table) -> list[str]:
        """The columns that are copied, in the table's own order, with the key columns always included."""
        every = [c.name for c in table.columns]
        if self.columns is None:
            return every
        wanted = set(self.columns) | set(table.primary_key)
        return [name for name in every if name in wanted]


@dataclass
class Selection:
    picks: dict[str, TablePick] = field(default_factory=dict)

    # ---- changing it ---------------------------------------------------------------------------------

    def add(self, table: str) -> TablePick:
        return self.picks.setdefault(table, TablePick(table))

    def remove(self, table: str) -> None:
        self.picks.pop(table, None)

    def tables(self) -> list[str]:
        return list(self.picks)

    def set_columns(self, table: str, columns: list[str] | None) -> None:
        self.add(table).columns = None if columns is None else list(columns)

    # ---- looking at it -------------------------------------------------------------------------------

    def problems(self, meta: DatabaseMeta) -> list[str]:
        found = []
        for name, pick in self.picks.items():
            table = meta.table(name)
            if table is None:
                found.append(f"{name} is not in the scan")
                continue
            known = {c.name for c in table.columns}
            missing = sorted(set(pick.columns or []) - known)
            if missing:
                found.append(f"{name}: unknown column(s) {', '.join(missing)}")
            chosen = set(pick.chosen(table))
            for column, mode in pick.hide.items():
                if column not in known:
                    found.append(f"{name}: unknown column {column} in the hidden columns")
                elif column not in chosen:
                    found.append(f"{name}: {column} is hidden but not copied")
                elif mode not in MODES:
                    found.append(f"{name}: '{mode}' is not a way to hide {column} (use {', '.join(MODES)})")
                elif column in table.primary_key:
                    found.append(f"{name}: {column} is a key column and cannot be hidden")
            found += [f"{name}: {why}" for why in filter_problems(table, pick.filters)]
            found += [f"{name}: {why}" for why in validate_where(pick.where)]
            if pick.row_limit < 0:
                found.append(f"{name}: the row limit cannot be negative")
        if not self.picks:
            found.append("no table is selected")
        return found

    def summary(self, meta: DatabaseMeta) -> list[dict]:
        rows = []
        for name, pick in self.picks.items():
            table = meta.table(name)
            if table is None:
                continue
            chosen = pick.chosen(table)
            rows.append({"table": name, "columns": f"{len(chosen)} of {len(table.columns)}",
                         "hidden": ", ".join(sorted(pick.hide)) or "-", "filter": pick.where or "-",
                         "first N rows": pick.row_limit or "all", "rows in source": table.row_count})
        return rows

    # ---- narrowing the scan to the selection ---------------------------------------------------------

    def narrow(self, meta: DatabaseMeta) -> DatabaseMeta:
        """A copy of the scan that holds only the picked tables and columns, so the suggested checks fit what is copied."""
        small = copy.deepcopy(meta)
        small.tables = [t for t in small.tables if t.full_name in self.picks]
        picked = {t.full_name for t in small.tables}
        for table in small.tables:
            keep = set(self.picks[table.full_name].chosen(table))
            table.columns = [c for c in table.columns if c.name in keep]
            table.unique_constraints = [u for u in table.unique_constraints if set(u) <= keep]
            table.indexes = [i for i in table.indexes if set(i.columns) <= keep]
            table.foreign_keys = [f for f in table.foreign_keys
                                  if set(f.columns) <= keep and f"{f.ref_schema}.{f.ref_table}" in picked]
        small.relationships = [r for r in small.relationships
                               if r.from_table in picked and r.to_table in picked
                               and set(r.from_columns) <= {c.name for c in small.table(r.from_table).columns}]
        small.schemas = sorted({t.schema for t in small.tables}, key=str.lower)
        return small

    # ---- saving it -----------------------------------------------------------------------------------

    def to_dict(self) -> dict:
        tables = [asdict(p) for p in self.picks.values()]
        for item in tables:
            if not item["filters"]:
                del item["filters"]                  # a job file that uses no filter builder looks as it always did
        return {"tables": tables}

    @staticmethod
    def from_dict(data: dict) -> "Selection":
        selection = Selection()
        for item in data.get("tables", []):
            pick = TablePick(table=str(item["table"]),
                             columns=None if item.get("columns") is None else [str(c) for c in item["columns"]],
                             hide={str(k): str(v) for k, v in (item.get("hide") or {}).items()},
                             where=str(item.get("where") or ""), row_limit=int(item.get("row_limit") or 0),
                             filters=[new_filter(f.get("column", ""), f.get("op", ""), f.get("value", ""), f.get("value2", ""))
                                      for f in (item.get("filters") or [])])
            selection.picks[pick.table] = pick
        return selection


# ---- helpers for the picker page ----------------------------------------------------------------------

def sensitive_columns(table: Table) -> dict[str, str]:
    """{column: suggested way to hide it} for the columns whose names look sensitive (key columns are left out)."""
    found = {}
    for column in table.columns:
        mode = mode_from_name(column.name)
        if mode and column.name not in table.primary_key:
            found[column.name] = mode
    return found


def find_tables(meta: DatabaseMeta, text_: str = "", schemas: list[str] | None = None, kinds: list[str] | None = None,
                column: str = "") -> list[Table]:
    """The tables that match a search: words in the table name, a schema list, tables or views, a column name."""
    words = [w for w in text_.lower().split() if w]
    column = column.lower().strip()
    found = []
    for table in meta.tables:
        if schemas and table.schema not in schemas:
            continue
        if kinds and table.kind not in kinds:
            continue
        if any(w not in table.full_name.lower() for w in words):
            continue
        if column and not any(column in c.name.lower() for c in table.columns):
            continue
        found.append(table)
    return found
