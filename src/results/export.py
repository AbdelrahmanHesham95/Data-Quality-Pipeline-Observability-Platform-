"""Export the rows that break each check to one Excel file.

One sheet per failing check, holding EVERY bad row (not just the sample), with
the table's key columns first so each row can be found and fixed. A Summary
sheet comes first. Sensitive columns are hidden by the masking policy unless
you pass policy=None, which writes real values: only do that for your own use.

Notes:
  - for a "unique" check, all rows of each duplicated group are listed, so the
    sheet has more rows than the failed count (which counts only the extras)
  - a sheet holds at most max_rows rows; the Summary says when it was cut
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from sqlalchemy.engine import Engine

from src.checks.definition import CheckDef
from src.checks.rows import fetch_bad_rows
from src.checks.runner import CheckResult
from src.results.masking import MaskPolicy
from src.results.store import RunInfo

CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
SUMMARY_COLUMNS = ["check_id", "type", "table", "columns", "severity", "status", "total_rows",
                   "failed_rows", "failed_pct", "rows_listed", "hidden_columns", "note", "description"]


def _sheet_name(check_id: str, used: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\]", "_", check_id)[:31] or "check"
    name, n = base, 2
    while name.lower() in used:
        suffix = f"_{n}"
        name, n = base[: 31 - len(suffix)] + suffix, n + 1
    used.add(name.lower())
    return name


def _put(sheet, row: int, column: int, value):
    """Write one cell. Text is never allowed to turn into a formula."""
    if isinstance(value, str):
        value = CONTROL_CHARS.sub("", value)
    elif value is not None and not isinstance(value, (int, float, bool, Decimal, date, datetime)):
        value = str(value)
    cell = sheet.cell(row=row, column=column, value=value)
    if isinstance(value, str) and value.startswith("="):
        cell.data_type = "s"
    return cell


def _widths(sheet):
    for column in sheet.columns:
        longest = max((len(str(c.value)) for c in list(column)[:200] if c.value is not None), default=8)
        sheet.column_dimensions[get_column_letter(column[0].column)].width = min(max(longest + 2, 10), 60)


def export_bad_rows(engine: Engine, checks: list[CheckDef], results: list[CheckResult], path: str,
                    policy: MaskPolicy | None, run: RunInfo | None = None,
                    max_rows: int = 50_000) -> dict:
    """Write the workbook. Returns {"path", "listed": {check_id: rows}, "cut": [check_id]}."""
    by_id = {c.id: c for c in checks}
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    used = {"summary"}
    listed: dict[str, int] = {}
    cut: list[str] = []

    title = "Bad rows per check" + (" (sensitive columns hidden)" if policy else " (REAL VALUES, handle with care)")
    summary.cell(row=1, column=1, value=title).font = Font(bold=True, size=13)
    if run:
        summary.cell(row=2, column=1, value=f"run {run.run_id} - database {run.database_name} - pack {run.pack_name or '-'}")
    header_row = 4
    for i, name in enumerate(SUMMARY_COLUMNS, start=1):
        summary.cell(row=header_row, column=i, value=name).font = Font(bold=True)

    line = header_row
    for result in results:
        check = by_id.get(result.check_id)
        columns, rows, note = [], [], ""
        if check is not None and result.status == "fail" and result.failed_rows:
            if check.type == "column_type":
                columns, rows = result.sample_columns, [list(r) for r in result.sample_rows]
            else:
                columns, fetched = fetch_bad_rows(engine, check, limit=max_rows + 1)
                rows = [list(r) for r in fetched]
            if len(rows) > max_rows:
                rows, note = rows[:max_rows], f"only the first {max_rows} rows are listed"
                cut.append(result.check_id)
            if check.type == "unique" and rows:
                note = (note + "; " if note else "") + "every row of each duplicated group is listed"
        hidden = {}
        if columns and rows:
            if policy:
                hidden = {c: policy.mode_for(result.table, c, [r[i] for r in rows if i < len(r)])
                          for i, c in enumerate(columns)}
                hidden = {c: m for c, m in hidden.items() if m}
                columns, rows = policy.apply(result.table, columns, rows)
            sheet = wb.create_sheet(_sheet_name(result.check_id, used))
            for i, name in enumerate(columns, start=1):
                sheet.cell(row=1, column=i, value=name).font = Font(bold=True)
            for r, row in enumerate(rows, start=2):
                for c, value in enumerate(row, start=1):
                    _put(sheet, r, c, value)
            sheet.freeze_panes = "A2"
            _widths(sheet)
            listed[result.check_id] = len(rows)
        elif result.status == "fail" and not note:
            note = "no rows to list for this kind of check"
        if result.status == "error":
            note = result.error

        line += 1
        values = [result.check_id, result.check_type, result.table, ", ".join(result.columns), result.severity,
                  result.status, result.total_rows, result.failed_rows, result.failed_pct,
                  listed.get(result.check_id, 0),
                  ", ".join(f"{c} ({m})" for c, m in hidden.items()), note, result.description]
        for i, value in enumerate(values, start=1):
            _put(summary, line, i, value)
    summary.freeze_panes = f"A{header_row + 1}"
    _widths(summary)
    wb.save(path)
    return {"path": path, "listed": listed, "cut": cut}
