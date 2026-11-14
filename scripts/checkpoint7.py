"""CHECKPOINT 7: the same tool on three databases, proved against the answer key.

 1. SQL Server, PostgreSQL and Oracle can all be reached with the demo logins
 2. every check gives the same result on all three: the same tables, columns and types, keys and
    relationships, the same status, rows examined and failing rows for each of the 17 checks, and
    the exact planted counts (scripts/check_databases.py does the comparing)
 3. the web page connects to each database and scans it (scripts/check_ui_databases.py)
 4. the self-tests that need no server still pass: check_lab, check_dialects, check_ui_logic, check_ui_pages

The README and the docs are checked on your computer, without Docker, by:
    python3 scripts/check_project_docs.py

Usage: python -m scripts.checkpoint7
"""
import contextlib
import io
import re
import subprocess
import sys

from scripts.check_databases import engines_from_environment, run as compare

NAMES = {"mssql": "SQL Server", "postgresql": "PostgreSQL", "oracle": "Oracle"}
SELF_TESTS = ["check_lab", "check_dialects", "check_ui_logic", "check_ui_pages"]


def last_line(module: str) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", f"scripts.{module}"], capture_output=True, text=True)
    lines = [l for l in (done.stdout + done.stderr).splitlines() if l.strip()]
    return done.returncode, (lines[-1] if lines else "(no output)")


def passed(line: str) -> bool:
    found = re.fullmatch(r"(\d+) of (\d+) passed", line.strip())
    return bool(found) and found.group(1) == found.group(2)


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

    # ---- 2. the same answers
    if readers:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            agreed = compare(readers, writers)
        lines = buffer.getvalue().splitlines()
        failures = [l for l in lines if l.startswith(("FAIL", "       "))]
        summary = next((l for l in reversed(lines) if " of " in l and l.endswith("passed")), "")
        check(f"every check gives the same result on {', '.join(NAMES[k] for k in readers)} ({summary})",
              agreed and len(readers) == 3, "\n".join(failures[:12]))

    # ---- 3. the web page on each database
    code, line = last_line("check_ui_databases")
    check(f"the web page connects to and scans each database ({line})", code == 0 and passed(line)
          and line.split()[0] == str(5 * len(NAMES)))

    # ---- 4. the self-tests that need no server
    for module in SELF_TESTS:
        code, line = last_line(module)
        check(f"{module}: {line}", code == 0 and passed(line))

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 7 PASSED" if ok else "CHECKPOINT 7 FAILED")
    if ok:
        print("\nNow check the README and the docs, on your computer:  python3 scripts/check_project_docs.py")
        print("Start the web page with:  docker compose exec app bash scripts/run_ui.sh   then open http://localhost:8501")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
