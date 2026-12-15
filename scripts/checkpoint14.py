"""CHECKPOINT 14: the guided flow in seven steps, with names you choose in the warehouse, as the only page.

 1. the self-tests of Phase 14 pass: steps 1 to 3 (14.1), the checks and the fixes (14.2), the move with names (14.3),
    the results (14.4) and the row filter builder (14.9)
 2. the self-tests of what was there before still pass: the flow and its page, the jobs, the runner, the staging, the
    fixes and the pages that are no longer shown
 3. the web page opens on the seven-step flow, shows no list of pages, and no error
 4. a job file keeps the names chosen for the tables, holds no password, and an old job file without names still reads
 5. the earlier proof still passes: checkpoint13 (which includes checkpoints 12, 11, 10, 9, 8 and 7), on the real databases

Usage: python -m scripts.checkpoint14
"""
import os
import re
import sys
import warnings

from streamlit.testing.v1 import AppTest

from scripts.checkpoint12 import last_line
from src.flow.job import Job

PHASE14 = [("check_ui_guided", 43), ("check_ui_guided2", 24), ("check_ui_guided3", 38), ("check_ui_guided4", 22),
           ("check_filters", 44)]
BEFORE = ["check_ui_flow", "check_ui_pages", "check_flow", "check_jobs", "check_runner", "check_staging", "check_fixes13",
          "check_samedb13", "check_staged13"]


def counted(line: str, wanted: int | None = None) -> bool:
    found = re.fullmatch(r"(\d+) of (\d+)( checks)? passed", line.strip())
    return bool(found) and found.group(1) == found.group(2) and (wanted is None or int(found.group(2)) == wanted)


def run() -> bool:
    warnings.filterwarnings("ignore")
    done: list[bool] = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        done.append(bool(ok))
        print(("ok   " if ok else "FAIL ") + label)
        if not ok and detail:
            print("       " + detail[:300])

    # ---- 1 and 2. the self-tests
    for module, wanted in PHASE14:
        code, line = last_line(module)
        check(f"{module}: {wanted} checks pass", code == 0 and counted(line, wanted), line)
    for module in BEFORE:
        code, line = last_line(module)
        check(f"{module} still passes", code == 0 and counted(line), line)

    # ---- 3. the page
    at = AppTest.from_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "ui", "app.py"), default_timeout=120).run()
    check("the page opens on the seven-step flow, without an error", not at.exception and [t.value for t in at.title] == ["Guided flow"]
          and [r.options[0] for r in at.radio][:1] == ["1 Scan"] and len(at.radio[0].options) == 7,
          str(list(at.exception))[:200])
    check("the sidebar has no list of pages: a title and where the flow is connected", [h.value for h in at.sidebar.header] ==
          ["Data Quality Tool"] and not at.sidebar.radio and not at.sidebar.selectbox)

    # ---- 4. the job file
    job = Job()
    job.move = {**job.move, "tables": {"core.account": "customer_accounts"}}
    text_ = job.to_yaml()
    check("a job file keeps the name chosen for a table and reads it back", "customer_accounts" in text_
          and Job.from_yaml(text_).move_options().table_names == {"core.account": "customer_accounts"})
    check("a job file without names reads as before, and holds no password", Job.from_yaml(Job().to_yaml()).move_options().table_names == {}
          and not re.search(r"password\s*:\s*\S", "\n".join(l for l in text_.splitlines() if not l.startswith("#")).replace("password_env", "")))

    # ---- 5. the earlier proof
    code, line = last_line("checkpoint13", "CHECKPOINT 13")
    check("the earlier proof still passes: checkpoint13 (which includes checkpoints 12, 11, 10, 9, 8 and 7)",
          code == 0 and line.strip() == "CHECKPOINT 13 PASSED", line)

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 14 PASSED" if ok else "CHECKPOINT 14 FAILED")
    if ok:
        print("\nTry it in the web page: docker compose exec app bash scripts/run_ui.sh, then follow the seven steps.")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
