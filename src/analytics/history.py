"""The history of saved runs, as numbers for the dashboard.

A run is saved by page 4, by a job, or by a script (ResultStore.save). Here those saved runs
are read back and turned into the few numbers a dashboard shows:

    load_history(store, job, limit)   the latest runs of ONE job, oldest first, with their results
    run_trend(history)                one line per run: score, failing rows, failed checks
    change(trend, "score")            the latest value minus the one before it
    latest_table_scores(history)      the score of every table in the newest run
    table_trend(history, tables)      the score of each table, run after run
    failing_by_table(rows)            failing rows per table, split by severity
    severity_totals(rows)             failed checks and failing rows per severity
    keep_failing(history)             every check that failed at least once, and how it is moving

Everything except load_history works on plain dictionaries in the shape of ResultStore.get_results,
so it needs no database and is easy to test. The score is the one of src/analytics/scores.py.
"""
from __future__ import annotations

from sqlalchemy import select

from src.analytics.scores import SEVERITY_WEIGHT, overall, table_name, table_scores
from src.results.store import ResultStore

SEVERITIES = tuple(sorted(SEVERITY_WEIGHT, key=SEVERITY_WEIGHT.get, reverse=True))      # error, warning, info
# the columns of the result table that the dashboard needs: the samples of bad rows are NOT read
RESULT_COLUMNS = ("run_id", "check_id", "check_type", "table_name", "column_names", "severity", "status",
                  "total_rows", "failed_rows", "failed_pct", "error_message")
NO_NAME = "(no name)"


def job_of(run: dict) -> str:
    return run.get("pack_name") or NO_NAME


def jobs_with_runs(store: ResultStore, look_at: int = 500) -> list[str]:
    """The jobs that have saved runs, the one with the newest run first."""
    names: list[str] = []
    for run in store.list_runs(look_at):                      # newest first
        if job_of(run) not in names:
            names.append(job_of(run))
    return names


def load_history(store: ResultStore, job: str | None = None, limit: int = 20) -> list[dict]:
    """The latest `limit` runs of one job (or of all jobs), OLDEST first: [{"run": {...}, "rows": [...]}].

    The results of all those runs are read with one query, and without the samples of bad rows."""
    runs = [r for r in store.list_runs(500) if job in (None, "") or job_of(r) == job][:max(1, limit)]
    runs.sort(key=lambda r: (str(r["started_at"]), r["run_id"]))
    ids = [r["run_id"] for r in runs]
    if not ids:
        return []
    table = store.results
    query = select(*[table.c[name] for name in RESULT_COLUMNS]).where(table.c.run_id.in_(ids))
    by_run: dict[str, list[dict]] = {i: [] for i in ids}
    with store.engine.connect() as conn:
        for record in conn.execute(query):
            row = {k: (float(v) if hasattr(v, "as_tuple") else v) for k, v in record._mapping.items()}
            by_run[row.pop("run_id")].append(row)
    return [{"run": r, "rows": by_run[r["run_id"]]} for r in runs]


def run_trend(history: list[dict]) -> list[dict]:
    """One line per run, oldest first. A run without a judged check has score None."""
    lines = []
    for item in history:
        top = overall(item["rows"])
        lines.append({"started_at": item["run"]["started_at"], "run_id": item["run"]["run_id"],
                      "score": top["score"], "failing rows": top["failing rows"],
                      "checks failed": top["failed"], "checks passed": top["passed"],
                      "could not run": top["could not run"], "tables": top["tables"],
                      "tables Poor": top["by rating"]["Poor"]})
    return lines


def change(trend: list[dict], key: str = "score") -> float | None:
    """The latest value minus the one before it. None when there are fewer than two runs or a value is missing."""
    if len(trend) < 2 or trend[-1][key] is None or trend[-2][key] is None:
        return None
    return round(trend[-1][key] - trend[-2][key], 1)


def latest_table_scores(history: list[dict]) -> list[dict]:
    """The scores of the newest run, one line per table, the lowest score first."""
    return table_scores(history[-1]["rows"]) if history else []


def table_trend(history: list[dict], tables: list[str] | None = None) -> list[dict]:
    """The score of each table in each run: [{"started_at", "table", "score"}]. A table with no judged check is left out."""
    points = []
    for item in history:
        for line in table_scores(item["rows"]):
            if line["score"] is not None and (tables is None or line["table"] in tables):
                points.append({"started_at": item["run"]["started_at"], "table": line["table"], "score": line["score"]})
    return points


def _severity(row: dict) -> str:
    return row["severity"] if row.get("severity") in SEVERITY_WEIGHT else "warning"      # unknown counts like a warning


def _rows(row: dict) -> int:
    try:
        return int(float(row.get("failed_rows") or 0))
    except (TypeError, ValueError):
        return 0


def failing_by_table(rows: list[dict]) -> list[dict]:
    """Failing rows per table and severity, the table with the most failing rows first:
    [{"table", "error", "warning", "info", "total"}]. Only checks that failed are counted."""
    by_table: dict[str, dict] = {}
    for row in rows:
        if row["status"] != "fail":
            continue
        line = by_table.setdefault(table_name(row), {"table": table_name(row), **{s: 0 for s in SEVERITIES}})
        line[_severity(row)] += _rows(row)
    out = [dict(line, total=sum(line[s] for s in SEVERITIES)) for line in by_table.values()]
    out.sort(key=lambda l: (-l["total"], l["table"]))
    return out


def severity_totals(rows: list[dict]) -> list[dict]:
    """[{"severity", "failed checks", "failing rows"}] for error, warning and info, in that order."""
    out = {s: {"severity": s, "failed checks": 0, "failing rows": 0} for s in SEVERITIES}
    for row in rows:
        if row["status"] == "fail":
            out[_severity(row)]["failed checks"] += 1
            out[_severity(row)]["failing rows"] += _rows(row)
    return list(out.values())


def keep_failing(history: list[dict]) -> list[dict]:
    """Every check that failed in at least one of the runs shown, with how it is moving.

    Each line: check, table, severity, failed (in how many runs), ran (in how many runs it was judged),
    latest rows, previous rows, and `moving`: new, more rows, fewer rows, same, fixed or not in the latest run.
    The checks that fail now come first, the biggest first; the fixed ones come last."""
    seen: dict[str, dict] = {}
    for position, item in enumerate(history):
        for row in item["rows"]:
            line = seen.setdefault(row["check_id"], {"check": row["check_id"], "table": table_name(row),
                                                     "severity": _severity(row), "failed": 0, "ran": 0, "by_run": {}})
            if row["status"] in ("pass", "fail"):
                line["ran"] += 1
                line["failed"] += row["status"] == "fail"
                line["by_run"][position] = (row["status"], _rows(row))
    last = len(history) - 1
    out = []
    for line in seen.values():
        if not line["failed"]:
            continue
        by_run = line.pop("by_run")
        status, latest = by_run.get(last, (None, 0))
        previous = by_run.get(last - 1, (None, 0))[1]
        failed_before = any(s == "fail" for p, (s, _) in by_run.items() if p < last)
        if status is None:
            moving = "not in the latest run"
        elif status == "pass":
            moving = "fixed"
        elif not failed_before:
            moving = "new"
        else:
            moving = "more rows" if latest > previous else "fewer rows" if latest < previous else "same"
        out.append(dict(line, **{"latest rows": latest if status == "fail" else 0, "previous rows": previous, "moving": moving}))
    order = {"fixed": 1, "not in the latest run": 2}
    out.sort(key=lambda l: (order.get(l["moving"], 0), -l["latest rows"], l["check"]))
    return out
