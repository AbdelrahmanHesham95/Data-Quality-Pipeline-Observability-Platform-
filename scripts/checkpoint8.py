"""CHECKPOINT 8: the dashboard, proved on all three databases.

 1. SQL Server, PostgreSQL and Oracle can all be reached with the demo logins
 2. the dashboard numbers pass their self-test (scripts/check_history.py)
 3. the dashboard page passes its self-test (scripts/check_ui_dashboard.py)
 4. the demo history can be saved in each database: eight runs, the newest one real (15 failed checks,
    444 failing rows), the older ones with more failing rows
 5. the trend is the same on all three databases
 6. the dashboard page, opened on each database, shows the newest run: 444 failing rows, 15 failed checks, 8 runs
 7. the earlier proofs still pass: Phase 6 (analytics and jobs pages) and Phase 7 (three databases)

This saves the demo history in each database (job name bankdemo_demo_history); it touches no other run.

Usage: python -m scripts.checkpoint8
"""
import logging
import re
import subprocess
import sys

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
from streamlit.testing.v1 import AppTest

from scripts.check_databases import engines_from_environment
from scripts.seed_demo_history import DEMO_JOB, seed
from src.analytics.history import load_history, run_trend
from src.inspector.scan import scan
from src.results.store import ResultStore

NAMES = {"mssql": "SQL Server", "postgresql": "PostgreSQL", "oracle": "Oracle"}


def last_line(module: str, wanted: str | None = None) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", f"scripts.{module}"], capture_output=True, text=True)
    lines = [l for l in (done.stdout + done.stderr).splitlines() if l.strip()]
    if wanted:
        return done.returncode, next((l for l in lines if wanted in l), lines[-1] if lines else "(no output)")
    return done.returncode, (lines[-1] if lines else "(no output)")


def passed(line: str, count: int | None = None) -> bool:
    found = re.fullmatch(r"(\d+) of (\d+) passed", line.strip())
    return bool(found) and found.group(1) == found.group(2) and (count is None or int(found.group(1)) == count)


def drive():
    import streamlit as st
    from src.ui.pages import PAGES
    PAGES["dashboard"][1]()


def run() -> bool:
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    # ---- 1. the three databases
    readers, writers, skipped = engines_from_environment()
    for line in skipped:
        print(f"       {line}")
    check("all three databases can be reached (SQL Server, PostgreSQL, Oracle)", set(readers) == set(NAMES),
          "missing: " + ", ".join(NAMES[k] for k in NAMES if k not in readers))

    # ---- 2 and 3. the self-tests
    code, line = last_line("check_history")
    check(f"the dashboard numbers: {line}", code == 0 and passed(line, 35))
    code, line = last_line("check_ui_dashboard")
    check(f"the dashboard page: {line}", code == 0 and passed(line, 21))

    # ---- 4. the demo history, saved in each database and read back
    histories, problems = {}, []
    for kind, reader in readers.items():
        try:
            if writers.get(kind) is None:
                raise RuntimeError("no writer login in the settings")
            seed(reader, writers[kind], say=lambda *_: None)
            history = load_history(ResultStore(reader, schema="dq"), DEMO_JOB, 20)
            trend = run_trend(history)
            rows = [t["failing rows"] for t in trend]
            good = (len(history) == 8 and (trend[-1]["checks failed"], trend[-1]["failing rows"]) == (15, 444)
                    and all(rows[i] >= rows[i + 1] for i in range(7)) and rows[0] > rows[-1])
            if not good:
                problems.append(f"{NAMES[kind]}: {len(history)} runs, failing rows {rows}")
            histories[kind] = trend
        except Exception as exc:
            problems.append(f"{NAMES[kind]}: {' '.join(str(getattr(exc, 'orig', exc)).split())[:120]}")
    check(f"the demo history is saved and read back on {', '.join(NAMES[k] for k in histories) or 'no database'}: "
          "8 runs, the newest has 15 failed checks and 444 failing rows",
          histories and not problems and len(histories) == len(readers), "; ".join(problems))

    # ---- 5. the same trend everywhere
    shape = {k: [(t["score"], t["failing rows"], t["checks failed"], t["checks passed"]) for t in v] for k, v in histories.items()}
    kinds = list(shape)
    check("the trend (score, failing rows, failed and passed checks of each run) is the same on every database",
          len(kinds) == 3 and all(shape[k] == shape[kinds[0]] for k in kinds[1:]),
          "; ".join(f"{NAMES[k]}: {shape[k][:2]}..." for k in kinds))

    # ---- 6. the page on each database
    seen = []
    for kind in histories:
        try:
            at = AppTest.from_function(drive, default_timeout=300)
            at.session_state["engine"] = readers[kind]
            at.session_state["meta"] = scan(readers[kind], "BankDemo")
            at.run()
            [box] = [s for s in at.selectbox if s.label == "Job"]
            at = box.select(DEMO_JOB).run()
            tile = {m.label: m.value for m in at.metric}
            ok = (not at.exception and tile.get("Failing rows") == "444" and tile.get("Failed checks") == "15"
                  and tile.get("Runs shown") == "8" and len(at.get("vega_lite_chart")) == 5)
            seen.append("" if ok else f"{NAMES[kind]}: {tile if not at.exception else at.exception[0].value}")
        except Exception as exc:
            seen.append(f"{NAMES[kind]}: {' '.join(str(exc).split())[:120]}")
    check("the dashboard page, opened on each database, shows 444 failing rows, 15 failed checks, 8 runs and 5 charts",
          len(histories) == 3 and not any(seen), "; ".join(s for s in seen if s))

    # ---- 7. the earlier proofs
    earlier = []
    code, line = last_line("check_analytics")
    earlier.append(code == 0 and passed(line))
    code, line = last_line("check_ui_phase6")
    earlier.append(code == 0 and passed(line))
    code, line = last_line("checkpoint7", "CHECKPOINT 7")
    earlier.append(code == 0 and line.strip() == "CHECKPOINT 7 PASSED")
    check("the earlier proofs still pass: check_analytics, check_ui_phase6 and checkpoint7", all(earlier),
          f"results in this order: {earlier}")

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 8 PASSED" if ok else "CHECKPOINT 8 FAILED")
    if ok:
        print("\nStart the web page with:  docker compose exec app bash scripts/run_ui.sh   then open http://localhost:8501")
        print(f"Open 7. Dashboard and choose the job {DEMO_JOB}.")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
