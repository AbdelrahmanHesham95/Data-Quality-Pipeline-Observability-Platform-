"""A quality score for every table, worked out from the results of ONE run.

The rule is deliberately simple, so you can explain it to anyone:

    score = the weight of the checks that passed  /  the weight of all checks that ran  x 100

Each check weighs what its severity says: info 1, warning 2, error 3. So one
failed "error" check hurts a table's score three times as much as a failed
"info" check. A check that could not run (status error) or was switched off
(skipped) is NOT counted either way: it is shown separately, because a broken
check says nothing about the data.

    95 or more   Good      80 up to 95   Watch      below 80   Poor

A table nobody checked has no score ("No checks"). Custom SQL checks that name
no table are grouped under one line of their own.

Everything here works on plain dictionaries, in the shape that saved results
have (ResultStore.get_results), so the same code scores a run that was just
made on page 3 and a run that was saved days ago.
"""
from __future__ import annotations

SEVERITY_WEIGHT = {"info": 1, "warning": 2, "error": 3}
NO_TABLE = "(no table: custom SQL)"
GOOD_FROM, WATCH_FROM = 95.0, 80.0
RATINGS = ("Good", "Watch", "Poor", "No checks")


def from_check_results(results) -> list[dict]:
    """CheckResult objects (a run that was just made) in the shape saved results have."""
    return [{"check_id": r.check_id, "check_type": r.check_type, "table_name": r.table,
             "column_names": ", ".join(r.columns), "severity": r.severity, "status": r.status,
             "total_rows": r.total_rows, "failed_rows": r.failed_rows, "failed_pct": r.failed_pct,
             "error_message": r.error} for r in results]


def rating(score: float | None) -> str:
    if score is None:
        return "No checks"
    if score >= GOOD_FROM:
        return "Good"
    return "Watch" if score >= WATCH_FROM else "Poor"


def _weight(row: dict) -> int:
    return SEVERITY_WEIGHT.get(str(row.get("severity")), 2)


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def score_of(rows: list[dict]) -> float | None:
    """The score of a group of results, or None when none of them could be judged."""
    judged = [r for r in rows if r["status"] in ("pass", "fail")]
    total = sum(_weight(r) for r in judged)
    if not total:
        return None
    passed = sum(_weight(r) for r in judged if r["status"] == "pass")
    return round(passed * 100.0 / total, 1)


def table_name(row: dict) -> str:
    return (row.get("table_name") or "").strip() or NO_TABLE


def _summary(rows: list[dict]) -> dict:
    judged = [r for r in rows if r["status"] in ("pass", "fail")]
    failing = [r for r in rows if r["status"] == "fail"]
    worst = max(failing, key=lambda r: (int(_number(r["failed_rows"])), r["check_id"]), default=None)
    score = score_of(rows)
    return {"score": score, "rating": rating(score), "checks": len(judged),
            "passed": len(judged) - len(failing), "failed": len(failing),
            "could not run": sum(r["status"] == "error" for r in rows),
            "failing rows": int(sum(_number(r["failed_rows"]) for r in rows)),
            "worst failed %": max((_number(r["failed_pct"]) for r in failing if r["failed_pct"] is not None), default=None),
            "biggest problem": worst["check_id"] if worst else ""}


def table_scores(rows: list[dict]) -> list[dict]:
    """One line per table, the table with the lowest score first."""
    by_table: dict[str, list[dict]] = {}
    for row in rows:
        by_table.setdefault(table_name(row), []).append(row)
    lines = [{"table": name, **_summary(group)} for name, group in by_table.items()]
    lines.sort(key=lambda l: (l["score"] is None, l["score"] if l["score"] is not None else 0,
                              -l["failing rows"], l["table"]))
    return lines


def overall(rows: list[dict]) -> dict:
    """The same numbers for the whole run, plus how many tables are in each rating."""
    lines = table_scores(rows)
    out = _summary(rows)
    out["tables"] = len(lines)
    out["by rating"] = {name: sum(l["rating"] == name for l in lines) for name in RATINGS}
    return out


def checks_of_table(rows: list[dict], table: str) -> list[dict]:
    """The checks behind one table's score, failures first, biggest first."""
    order = {"fail": 0, "error": 1, "pass": 2, "skipped": 3}
    mine = [r for r in rows if table_name(r) == table]
    mine.sort(key=lambda r: (order.get(r["status"], 9), -int(_number(r["failed_rows"])), r["check_id"]))
    return [{"status": r["status"].upper(), "check": r["check_id"], "columns": r.get("column_names") or "",
             "severity": r["severity"], "weight": _weight(r), "failed rows": int(_number(r["failed_rows"])),
             "failed %": r["failed_pct"], "rows checked": r["total_rows"],
             "problem": r.get("error_message") or ""} for r in mine]
