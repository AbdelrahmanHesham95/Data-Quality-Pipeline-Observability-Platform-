"""Fill the dashboard with a demo history: eight weekly runs of the BankDemo checks.

Usage: python -m scripts.seed_demo_history              (SQL Server, the default)
       python -m scripts.seed_demo_history postgresql
       python -m scripts.seed_demo_history oracle

A new tool has no history, so the dashboard has no trend to show. This script makes a history you
can look at. It runs the BankDemo checks ONCE for real, then saves eight runs in the dq schema of
that database, one for each of the last eight weeks, under the job name "bankdemo_demo_history":

  - the newest run is the real one, exactly as the checks found it;
  - the older runs are COPIES of it with more failing rows (as if the data had slowly been cleaned),
    and the oldest three runs also have the check that passes today failing.

The older runs are made up. That is why they carry a name of their own, and why the dashboard shows
the job name above every chart. The script can be run again at any time: it first removes the runs
it made before, and never touches any other run.
"""
from __future__ import annotations

import sys
from dataclasses import replace
from datetime import datetime, timedelta
from math import ceil

from sqlalchemy import delete, select

from src.checks.definition import load_checks
from src.checks.runner import CheckResult, _pct, _status, run_checks
from src.inspector.scan import scan
from src.results.masking import default_policy, mask_sample
from src.results.store import ResultStore, RunInfo, _now

PACK = "src/checks/packs/bankdemo.yml"
DEMO_JOB = "bankdemo_demo_history"
FACTORS = [2.6, 2.2, 1.9, 1.6, 1.3, 1.15, 1.05, 1.0]      # oldest run first; the last one is the real run
EARLY_RUNS = 3                                            # the oldest runs also have today's passing checks failing


def _changed(result: CheckResult, failed: int) -> CheckResult:
    """The same result with another number of failing rows (status and percentage follow)."""
    total = result.total_rows
    if total is not None:
        failed = min(failed, total)
    return replace(result, failed_rows=failed, failed_pct=_pct(failed, total),
                   status=_status(failed, total, result.threshold_pct),
                   sample_rows=result.sample_rows if failed else [], sample_columns=result.sample_columns if failed else [])


def build_demo_runs(results: list[CheckResult], now: datetime | None = None,
                    database_name: str = "BankDemo", dialect: str = "") -> list[tuple[RunInfo, list[CheckResult]]]:
    """Eight (run, results) pairs, one a week, the oldest first. The last pair holds the real results."""
    now = (now or _now()).replace(microsecond=0)
    runs = []
    for position, factor in enumerate(FACTORS):
        copy = []
        for result in results:
            if result.check_type == "column_type" or result.status not in ("pass", "fail"):
                copy.append(result)
            elif result.status == "fail":
                copy.append(result if factor == 1.0 else _changed(result, max(1, round(result.failed_rows * factor))))
            elif position < EARLY_RUNS and result.total_rows:
                copy.append(_changed(result, max(1, ceil(result.total_rows * (result.threshold_pct + 1.0) / 100))))
            else:
                copy.append(result)
        started = now - timedelta(days=7 * (len(FACTORS) - 1 - position))
        runs.append((RunInfo(database_name=database_name, dialect=dialect, pack_name=DEMO_JOB,
                             started_at=started, finished_at=started + timedelta(seconds=40)), copy))
    return runs


def remove_old_demo_runs(store: ResultStore) -> int:
    """Delete the runs this script made before (only those). Returns how many."""
    with store.engine.begin() as conn:
        ids = [r[0] for r in conn.execute(select(store.runs.c.run_id).where(store.runs.c.pack_name == DEMO_JOB))]
        for run_id in ids:
            conn.execute(delete(store.results).where(store.results.c.run_id == run_id))
            conn.execute(delete(store.runs).where(store.runs.c.run_id == run_id))
    return len(ids)


def seed(reader, writer, say=print) -> int:
    """Run the BankDemo checks once on `reader`, save the eight demo runs with `writer`. Returns how many were saved."""
    meta = scan(reader, "BankDemo")
    results = run_checks(reader, load_checks(PACK), meta)
    store = ResultStore(writer, schema="dq", sample_filter=mask_sample(default_policy()))
    store.create()
    removed = remove_old_demo_runs(store)
    if removed:
        say(f"removed {removed} runs of an earlier demo history")
    saved = 0
    for run, copy in build_demo_runs(results, database_name="BankDemo", dialect=reader.dialect.name):
        store.save(run, copy)
        saved += 1
        failed = sum(r.status == "fail" for r in copy)
        say(f"saved {run.started_at:%Y-%m-%d}  {failed:>2} failed checks  {sum(r.failed_rows for r in copy):>5} failing rows")
    return saved


def main() -> int:
    from scripts.check_databases import engines_from_environment          # builds the engines from the .env settings
    kind = sys.argv[1] if len(sys.argv) > 1 else "mssql"
    if kind not in ("mssql", "postgresql", "oracle"):
        print("Choose mssql, postgresql or oracle.")
        return 2
    readers, writers, skipped = engines_from_environment([kind])
    if kind not in readers:
        print("\n".join(skipped) or f"{kind} is not available")
        return 2
    if writers.get(kind) is None:
        print(f"{kind}: there is no writer login in the settings, so nothing can be saved")
        return 2
    seed(readers[kind], writers[kind])
    print(f"\ndemo history saved in the dq schema of {kind}, under the job name {DEMO_JOB}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
