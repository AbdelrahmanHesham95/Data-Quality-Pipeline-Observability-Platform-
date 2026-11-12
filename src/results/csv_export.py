"""Bad rows as CSV: for one check, or a ZIP with one CSV per failing check.

A CSV opens in Excel, Google Sheets or any tool, so people can sort, filter and
send the rows to whoever owns the data. Rules this file follows:
  - sensitive columns are hidden by the masking policy unless policy=None
  - the file is UTF-8 with a byte-order mark, so Excel shows Arabic correctly
  - text that Excel would run as a formula (= @ ...) gets a leading ' so it stays text
  - at most `limit` rows are loaded, and the result says when it was cut
  - for a "unique" check every row of each duplicated group is listed, so there are
    more rows than the failed count (which counts only the extra copies)
"""
from __future__ import annotations

import csv
import io
import re
import zipfile

from sqlalchemy.engine import Engine

from src.checks.definition import CheckDef
from src.checks.rows import fetch_bad_rows
from src.checks.runner import CheckResult, _plain
from src.results.masking import MaskPolicy

PLAIN_NUMBER = re.compile(r"^[+-]?[\d.,]+$")
MAX_ROWS = 50_000


def load_bad_rows(engine: Engine, check: CheckDef, result: CheckResult, limit: int = 1000) -> dict:
    """Read the rows that break a check (real values). Returns
    {"columns", "rows", "cut", "failed_rows"}; cut is True when more rows exist than were loaded."""
    limit = max(1, min(int(limit), MAX_ROWS))
    if check.type == "column_type":                       # answered from the scan, not from the data
        columns, rows = list(result.sample_columns), [list(r) for r in result.sample_rows]
    else:
        columns, fetched = fetch_bad_rows(engine, check, limit=limit + 1)
        rows = [list(r) for r in fetched]
    cut = len(rows) > limit
    return {"columns": columns, "rows": rows[:limit], "cut": cut, "failed_rows": result.failed_rows}


def hide(table: str, columns: list[str], rows: list[list], policy: MaskPolicy | None):
    """Apply the masking policy. Returns (columns, rows, {hidden column: mode})."""
    if policy is None or not rows:
        return list(columns), [list(r) for r in rows], {}
    modes = {c: policy.mode_for(table, c, [r[i] for r in rows if i < len(r)]) for i, c in enumerate(columns)}
    columns, rows = policy.apply(table, columns, rows)
    return columns, rows, {c: m for c, m in modes.items() if m}


def safe_cell(value):
    """One CSV cell. Text that a spreadsheet could run as a formula gets a leading '."""
    value = _plain(value)
    if value is None:
        return ""
    if isinstance(value, str):
        value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)
        if value[:1] in ("=", "@", "\t", "\r") or (value[:1] in ("+", "-") and not PLAIN_NUMBER.match(value)):
            return "'" + value
    return value


def rows_to_csv(columns: list[str], rows: list[list]) -> bytes:
    """UTF-8 with a byte-order mark, so Excel reads Arabic and other text correctly."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([safe_cell(c) for c in columns])
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    return out.getvalue().encode("utf-8-sig")


def csv_name(check_id: str, used: set[str] | None = None) -> str:
    """A safe file name for a check, unique inside `used`."""
    base = re.sub(r"[^A-Za-z0-9_.-]+", "_", check_id).strip("._")[:80] or "check"
    name, n = f"{base}.csv", 2
    while used is not None and name.lower() in used:
        name, n = f"{base}_{n}.csv", n + 1
    if used is not None:
        used.add(name.lower())
    return name


def zip_of_csvs(engine: Engine, checks: list[CheckDef], results: list[CheckResult],
                policy: MaskPolicy | None, limit: int = MAX_ROWS) -> dict:
    """One CSV per failing check plus _summary.csv, as one ZIP.
    Returns {"bytes", "files": {file name: rows}, "cut": [check ids]}."""
    by_id = {c.id: c for c in checks}
    used, files, cut, summary = {"_summary.csv"}, {}, [], []
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for result in results:
            check = by_id.get(result.check_id)
            if check is None or result.status != "fail" or not result.failed_rows:
                continue
            loaded = load_bad_rows(engine, check, result, limit)
            columns, rows, hidden = hide(result.table, loaded["columns"], loaded["rows"], policy)
            if not rows:
                continue
            name = csv_name(result.check_id, used)
            z.writestr(name, rows_to_csv(columns, rows))
            files[name] = len(rows)
            if loaded["cut"]:
                cut.append(result.check_id)
            summary.append([name, result.check_id, result.table, ", ".join(result.columns), result.failed_rows,
                            len(rows), "yes" if loaded["cut"] else "no",
                            ", ".join(f"{c} ({m})" for c, m in hidden.items()), result.description])
        z.writestr("_summary.csv", rows_to_csv(
            ["file", "check", "table", "columns", "failed_rows", "rows_in_file", "cut_at_limit",
             "hidden_columns", "description"], summary))
    return {"bytes": archive.getvalue(), "files": files, "cut": cut}
