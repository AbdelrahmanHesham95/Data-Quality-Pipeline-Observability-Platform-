"""Run checks against a database and return one result per check.

Every check is answered INSIDE the database: the engine asks for a count of
rows examined, a count of rows that fail, and (only when something fails) a
short list of the failing rows. Python never holds the table.

One broken check never stops the others: it gets status "error" and the
message, and the run carries on.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.engine import Engine

from src.checks.definition import CheckDef
from src.checks.rows import primary_key
from src.checks.sqlgen import build_queries
from src.inspector.model import DatabaseMeta

STATUSES = ("pass", "fail", "error", "skipped")


@dataclass
class CheckResult:
    check_id: str
    check_type: str
    table: str
    columns: list[str]
    severity: str
    description: str
    status: str                          # pass, fail, error or skipped
    total_rows: int | None = None        # rows examined (None if unknown)
    failed_rows: int = 0
    failed_pct: float | None = None      # failed / total * 100
    threshold_pct: float = 0.0           # failures up to this share still pass
    sample_columns: list[str] = field(default_factory=list)
    sample_rows: list[list] = field(default_factory=list)
    duration_ms: int = 0
    error: str = ""

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["sample_rows"] = [[_plain(v) for v in row] for row in self.sample_rows]
        return d


def _plain(value):
    """Turn a database value into something JSON can hold."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "<binary>"
    return str(value)


def _pct(failed: int, total: int | None) -> float | None:
    if total is None:
        return None
    return round(failed * 100.0 / total, 2) if total else 0.0


def _status(failed: int, total: int | None, threshold: float) -> str:
    if failed == 0:
        return "pass"
    pct = _pct(failed, total)
    if pct is None:                       # unknown total: any failure counts
        return "fail"
    return "pass" if pct <= threshold else "fail"


def _column_type_check(check: CheckDef, meta: DatabaseMeta | None) -> tuple[int, int, list[str], list[list]]:
    """Compare the generic type of each column with the expected one (no SQL)."""
    if meta is None:
        raise ValueError("column_type checks need the scan result (pass meta=...)")
    table = meta.table(check.table)
    if table is None:
        raise ValueError(f"table {check.table} is not in the scan")
    expected = check.params["expected"]
    allowed = {e.lower() for e in ([expected] if isinstance(expected, str) else expected)}
    by_name = {c.name.lower(): c for c in table.columns}
    bad = []
    for name in check.columns:
        col = by_name.get(name.lower())
        if col is None:
            raise ValueError(f"column {check.table}.{name} is not in the scan")
        if col.generic_type.lower() not in allowed:
            bad.append([col.name, col.native_type, col.generic_type])
    return len(check.columns), len(bad), ["column", "native_type", "generic_type"], bad


def run_check(engine: Engine, check: CheckDef, meta: DatabaseMeta | None = None,
              sample_limit: int | None = 20,
              _pk_cache: dict | None = None) -> CheckResult:
    """Run one check. Never raises: problems become status 'error'."""
    result = CheckResult(check.id, check.type, check.table, list(check.columns),
                         check.severity, check.description, "skipped",
                         threshold_pct=check.threshold_pct)
    if not check.enabled:
        return result
    started = time.perf_counter()
    try:
        if check.type == "column_type":
            total, failed, cols, rows = _column_type_check(check, meta)
            result.sample_columns, result.sample_rows = cols, rows[:sample_limit]
        else:
            cache = _pk_cache if _pk_cache is not None else {}
            keys = []
            if check.table:
                if check.table not in cache:
                    cache[check.table] = primary_key(engine, check.table)
                keys = cache[check.table]
            queries = build_queries(check, key_columns=keys, sample_limit=sample_limit)
            with engine.connect() as conn:
                total = conn.execute(queries.total).scalar() if queries.total is not None else None
                failed = int(conn.execute(queries.failed).scalar() or 0)
                if failed and queries.sample is not None:
                    res = conn.execute(queries.sample)
                    result.sample_columns = list(res.keys())
                    result.sample_rows = [list(r) for r in res.fetchall()]
        result.total_rows = None if total is None else int(total)
        result.failed_rows = failed
        result.failed_pct = _pct(failed, result.total_rows)
        result.status = _status(failed, result.total_rows, check.threshold_pct)
    except Exception as exc:                       # one bad check must not stop the run
        result.status = "error"
        result.error = " ".join(str(getattr(exc, "orig", exc)).split())[:500]
    result.duration_ms = int((time.perf_counter() - started) * 1000)
    return result


def run_checks(engine: Engine, checks: list[CheckDef], meta: DatabaseMeta | None = None,
               sample_limit: int | None = 20, progress=None) -> list[CheckResult]:
    """Run many checks in order. progress(done, total, result) is called after each."""
    cache: dict = {}
    results = []
    for number, check in enumerate(checks, start=1):
        result = run_check(engine, check, meta, sample_limit, cache)
        results.append(result)
        if progress:
            progress(number, len(checks), result)
    return results


def summarize(results: list[CheckResult]) -> dict:
    """Counts for the whole run."""
    counts = {s: sum(r.status == s for r in results) for s in STATUSES}
    counts["checks"] = len(results)
    counts["failed_rows"] = sum(r.failed_rows for r in results)
    return counts
