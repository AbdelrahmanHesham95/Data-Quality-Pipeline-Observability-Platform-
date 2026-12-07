"""CHECKPOINT 10: fix suggestions, proved by running every fix on SQL Server, PostgreSQL and Oracle - and undoing it.

 1. SQL Server, PostgreSQL and Oracle can be reached, and so can an administrator login for each (it may change data)
 2. the fix suggestions pass their self-test (scripts/check_fixes.py) and the page passes its own (scripts/check_ui_fixes.py)
 3. every database gets the same failing checks and the same fixes offered
 4. EVERY fix is run for real, inside a transaction: it changes exactly the rows the check reports, the same check then
    finds 0 failing rows, and after the ROLLBACK the data is exactly as it was (the check finds the same rows again).
    A delete that the database refuses because a foreign key still points at the row is not a fault: the database
    is doing its job, and the tool warned about it. It is counted and listed, not failed.
 5. the script of a fix is run the way a person would run it, statement by statement: the preview, the change, the
    row count, and the final ROLLBACK, which leaves the data unchanged
 6. the earlier proof still passes: checkpoint9

Nothing is ever committed. The administrator logins are used only for this test: the tool itself still uses its read-only login.

Usage: python -m scripts.checkpoint10
"""
import os
import re
import subprocess
import sys
import time

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from scripts.check_databases import PACK, engines_from_environment
from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.checks.sqlgen import build_queries
from src.fixes.suggest import make_script, primary_keys_of, suggest_fixes
from src.inspector.scan import scan

NAMES = {"mssql": "SQL Server", "postgresql": "PostgreSQL", "oracle": "Oracle"}
VALUES = {"null_birth_date": {"set_value": "1900-01-01"}}          # a date has no default: the person must choose
FOREIGN_KEY = ("foreign key", "reference constraint", "ORA-02292", "child record")


def last_line(module: str, wanted: str | None = None) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", f"scripts.{module}"], capture_output=True, text=True)
    lines = [l for l in (done.stdout + done.stderr).splitlines() if l.strip()]
    if wanted:
        return done.returncode, next((l for l in lines if wanted in l), lines[-1] if lines else "(no output)")
    return done.returncode, (lines[-1] if lines else "(no output)")


def passed(line: str, count: int | None = None) -> bool:
    found = re.fullmatch(r"(\d+) of (\d+) passed", line.strip())
    return bool(found) and found.group(1) == found.group(2) and (count is None or int(found.group(1)) == count)


def admin_engine(kind: str):
    """An engine for the administrator of the test database (only this checkpoint uses it)."""
    if kind == "mssql":
        from src.connectors.mssql import make_engine
        return make_engine(user="sa", password=os.environ["MSSQL_SA_PASSWORD"])
    if kind == "postgresql":
        return create_engine(make_url(os.environ["OPS_DSN"]).set(database=os.environ.get("PG_DB", "bankdemo")))
    from src.connectors.oracle import make_engine
    return make_engine(user="system", password=os.environ["ORACLE_ADMIN_PASSWORD"])


def short(exc) -> str:
    return " ".join(str(getattr(exc, "orig", exc)).split())[:160]


def statements(script: str) -> list[str]:
    """The statements of a script: comment lines dropped, split at each ';'."""
    body = "\n".join(l for l in script.splitlines() if not l.strip().startswith("--"))
    return [s.strip() for s in body.split(";") if s.strip()]


def run_script(raw, script: str) -> int:
    """Run a script as a person would, one statement at a time. Returns the rows the change touched."""
    changed, cursor = -1, raw.cursor()
    for sql in statements(script):
        word = sql.split()[0].upper()
        if word == "BEGIN":
            continue                                       # the driver has already begun a transaction
        if word == "ROLLBACK":
            raw.rollback()
            continue
        if word == "COMMIT":
            raise RuntimeError("the script contains an active COMMIT")
        cursor.execute(sql)
        if word in ("UPDATE", "DELETE"):
            changed = cursor.rowcount
        elif cursor.description:
            cursor.fetchall()
    return changed


def failing(conn, check, keys) -> int:
    return int(conn.execute(build_queries(check, key_columns=keys).failed).scalar())


def run() -> bool:
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    checks = {c.id: c for c in load_checks(PACK)}
    pack = list(checks.values())

    # ---- 1. the databases and the administrators
    readers, _, skipped = engines_from_environment()
    for line in skipped:
        print(f"       {line}")
    check("all three databases can be reached with the read-only login", set(readers) == set(NAMES),
          "missing: " + ", ".join(NAMES[k] for k in NAMES if k not in readers))
    admins = {}
    for kind in readers:
        try:
            admins[kind] = admin_engine(kind)
            with admins[kind].connect() as conn:
                conn.execute(text("SELECT 1 FROM dual" if kind == "oracle" else "SELECT 1"))
        except Exception as exc:
            admins.pop(kind, None)
            print(f"       {NAMES[kind]} administrator: {short(exc)}")
    check("an administrator login works for every database (used only here, and only inside transactions that are undone)",
          set(admins) == set(NAMES), "missing: " + ", ".join(NAMES[k] for k in NAMES if k not in admins))

    # ---- 2. the self-tests
    code, line = last_line("check_fixes")
    check(f"the fix suggestions: {line}", code == 0 and passed(line))
    code, line = last_line("check_ui_fixes")
    check(f"the fixes page: {line}", code == 0 and passed(line))

    # ---- 3. the same suggestions everywhere
    made, metas, keys = {}, {}, {}
    for kind, reader in readers.items():
        try:
            metas[kind] = scan(reader, "bankdemo", profile=False)
            results = run_checks(reader, pack, metas[kind])
            keys[kind] = primary_keys_of(reader, pack)
            made[kind] = suggest_fixes(pack, results, kind, keys[kind], metas[kind], VALUES)
        except Exception as exc:
            print(f"       {NAMES[kind]}: {short(exc)}")
    shape = {k: [(s.check_id, s.failed_rows, [o.key for o in s.options]) for s in v] for k, v in made.items()}
    kinds = list(shape)
    check("every database gets the same failing checks, the same row counts and the same fixes (15 checks)",
          len(kinds) == 3 and all(shape[k] == shape[kinds[0]] for k in kinds[1:]) and len(shape[kinds[0]]) == 15,
          str({k: len(v) for k, v in shape.items()}))

    # ---- 4. every fix, for real, inside a transaction
    for kind in kinds:
        reader, admin = readers[kind], admins.get(kind)
        problems, tried, refused = [], 0, []
        if admin is None:
            check(f"{NAMES[kind]}: every fix runs, changes exactly the failing rows, fixes the check, and is undone",
                  False, "no administrator login")
            continue
        for s in made[kind]:
            c, k = checks[s.check_id], keys[kind][checks[s.check_id].table]
            for option in s.options:
                if not option.statement:
                    continue
                tried += 1
                conn = admin.connect()
                trans = conn.begin()
                try:
                    changed = conn.execute(text(option.statement)).rowcount
                    if "now" in (c.params.get("min"), c.params.get("max")):
                        time.sleep(1.1)           # a value clamped to "now" is rounded to the column (whole seconds on
                                                  # SQL Server) and may land up to half a second ahead of the clock
                    left = failing(conn, c, k)
                    if changed != s.failed_rows or left != 0:
                        problems.append(f"{s.check_id}/{option.key}: changed {changed} (expected {s.failed_rows}), "
                                        f"{left} still fail")
                except Exception as exc:
                    why = short(exc)
                    if option.key in ("delete", "keep_first_delete") and any(w.lower() in why.lower() for w in FOREIGN_KEY):
                        refused.append(f"{s.check_id}/{option.key}")
                    else:
                        problems.append(f"{s.check_id}/{option.key}: {why}")
                finally:
                    trans.rollback()
                    conn.close()
            with reader.connect() as rc:
                again = failing(rc, c, k)
            if again != s.failed_rows:
                problems.append(f"{s.check_id}: after the rollback {again} rows fail (was {s.failed_rows})")
        if refused:
            print(f"       {NAMES[kind]}: the database refused {len(refused)} deletes because of a foreign key: "
                  + ", ".join(refused))
        check(f"{NAMES[kind]}: all {tried} fixes run (a foreign key may refuse a delete), change exactly the failing "
              f"rows, fix their check, and are undone",
              tried >= 25 and not problems,
              "; ".join(problems[:4]) + (f" ... ({len(problems)} problems)" if len(problems) > 4 else ""))

    # ---- 5. the script, run statement by statement
    for kind in kinds:
        admin = admins.get(kind)
        if admin is None:
            continue
        problems = []
        pick = {"negative_amount": "clamp", "duplicate_national_id": "keep_first_clear", "end_before_start": "swap",
                "orphan_account_id": "delete", "invalid_email_format": "set_null"}
        for check_id, key in pick.items():
            s = next(x for x in made[kind] if x.check_id == check_id)
            script = make_script(s, s.option(key), kind)
            raw = admin.raw_connection()
            try:
                changed = run_script(raw, script)
                if changed != s.failed_rows:
                    problems.append(f"{check_id}: the script changed {changed} rows (expected {s.failed_rows})")
            except Exception as exc:
                problems.append(f"{check_id}: {short(exc)}")
            finally:
                raw.rollback()
                raw.close()
            with readers[kind].connect() as rc:
                again = failing(rc, checks[check_id], keys[kind][checks[check_id].table])
            if again != s.failed_rows:
                problems.append(f"{check_id}: after the script {again} rows fail (was {s.failed_rows})")
        check(f"{NAMES[kind]}: five scripts run as written (preview, change, row count, ROLLBACK) and leave the data unchanged",
              not problems, "; ".join(problems))

    # ---- 6. the earlier proof
    code, line = last_line("checkpoint9", "CHECKPOINT 9")
    check("the earlier proof still passes: checkpoint9 (which includes checkpoint8 and checkpoint7)",
          code == 0 and line.strip() == "CHECKPOINT 9 PASSED", line)

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 10 PASSED" if ok else "CHECKPOINT 10 FAILED")
    if ok:
        print("\nSee the fixes in the web page: docker compose exec app bash scripts/run_ui.sh, run the checks on page 3, "
              "then open 9. Fix suggestions.")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
