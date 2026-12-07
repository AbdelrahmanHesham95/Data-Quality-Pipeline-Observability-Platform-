"""CHECKPOINT 11: stage, check, then move, proved on all three source databases.

 1. SQL Server, PostgreSQL and Oracle can be reached, and so can the local warehouse (a table can be written)
 2. staging and the page pass their self-tests (scripts/check_staging.py and scripts/check_ui_stage.py)
 3. every source is copied into staging as it is: the same rows in every table (count and sum of keys), the bad rows too
 4. the checks run on the staging copy answer exactly as the checks on the source (same status, same failing rows)
 5. the dry run of the move rejects the rows of the answer key: 85 customers, 24 accounts, 467 transactions, 46 loans
 6. scope "clean": the clean rows move, every count adds up, and the same checks run on the target find 0 failing rows
 7. scope "all": every row moves and exactly the bad rows are marked
 8. the three databases give the same result: the same clean rows, the same marked rows
 9. with the example transformations: the changes are made, and the three databases give the same changed rows
10. the earlier proof still passes: checkpoint10 (which includes checkpoints 9, 8 and 7)

Every source uses schemas of its own in the local warehouse (cp11_<database>_stg, _curated, _reject and _log). They
are dropped at the end, so the warehouse is left as it was. The sources are only read.

Usage: python -m scripts.checkpoint11
"""
import re
import subprocess
import sys

from sqlalchemy import text

from scripts.check_databases import PACK, engines_from_environment
from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.inspector.scan import scan
from src.staging.mover import FLAG, MoveOptions, move_tables, plan_move, verify_move
from src.staging.stage import StageOptions, plan_stage, prepare_stage, run_staging_checks, stage_tables, staged_tables
from src.staging.transform import load_transforms
from src.warehouse import targets

NAMES = {"mssql": "SQL Server", "postgresql": "PostgreSQL", "oracle": "Oracle"}
TABLES = ["core.account", "core.customer", "core.loan", "core.transaction", "ref.currency"]
KEYS = {"core.customer": "customer_id", "core.account": "account_id", "core.transaction": "transaction_id",
        "core.loan": "loan_id", "ref.currency": "currency_code"}
NUMERIC = {"core.customer", "core.account", "core.transaction", "core.loan"}
REJECTED = {"core.customer": 85, "core.account": 24, "core.transaction": 467, "core.loan": 46, "ref.currency": 0}
ROWS = {"core.customer": 2000, "core.account": 3000, "core.transaction": 20000, "core.loan": 800, "ref.currency": 4}
EXAMPLE = "src/staging/packs/bankdemo_transforms.yml"


def last_line(module: str, wanted: str | None = None) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", f"scripts.{module}"], capture_output=True, text=True)
    lines = [l for l in (done.stdout + done.stderr).splitlines() if l.strip()]
    if wanted:
        return done.returncode, next((l for l in lines if wanted in l), lines[-1] if lines else "(no output)")
    return done.returncode, (lines[-1] if lines else "(no output)")


def passed(line: str, count: int | None = None) -> bool:
    found = re.fullmatch(r"(\d+) of (\d+) passed", line.strip())
    return bool(found) and found.group(1) == found.group(2) and (count is None or int(found.group(1)) == count)


def short(exc) -> str:
    return " ".join(str(getattr(exc, "orig", exc)).split())[:150]


def names_for(kind: str) -> dict:
    return {"stage": f"cp11_{kind}_stg", "curated": f"cp11_{kind}_curated", "reject": f"cp11_{kind}_reject",
            "log": f"cp11_{kind}_log"}


def move_options(kind: str, scope: str) -> MoveOptions:
    n = names_for(kind)
    return MoveOptions(scope=scope, clean_schema=n["curated"], reject_schema=n["reject"], log_schema=n["log"])


def drop_schemas(engine, kind: str) -> None:
    """Remove the schemas this checkpoint made, with the tables in them (the local warehouse is PostgreSQL)."""
    for schema in names_for(kind).values():
        try:
            with engine.begin() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        except Exception:
            pass


def fingerprint(engine, schema: str, tables: dict[str, str]) -> dict:
    """{source table: (rows, sum of the key)} of tables in a schema of the warehouse (a text key gives sum 0)."""
    found = {}
    for table, name in tables.items():
        total = f"SUM({KEYS[table]})" if table in NUMERIC else "0"
        with engine.connect() as conn:
            found[table] = tuple(int(v) for v in conn.execute(text(f'SELECT COUNT(*), {total} FROM "{schema}"."{name}"')).one())
    return found


def counts(engine, schema: str, table: str, where: str = "") -> int:
    with engine.connect() as conn:
        return int(conn.execute(text(f'SELECT COUNT(*) FROM "{schema}"."{table}" {where}')).scalar_one())


def run() -> bool:
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    checks = load_checks(PACK)

    # ---- 1. the databases and the warehouse
    readers, _, skipped = engines_from_environment()
    for line in skipped:
        print(f"       {line}")
    check("all three source databases can be reached (SQL Server, PostgreSQL, Oracle)", set(readers) == set(NAMES),
          "missing: " + ", ".join(NAMES[k] for k in NAMES if k not in readers))
    local, why = None, ""
    try:
        local = targets.open_target("local")
        why = prepare_stage(local.engine, StageOptions(stage_schema="cp11_probe_stg"))
        drop_schemas(local.engine, "probe")
    except targets.TargetError as exc:
        why = str(exc)
    check("the local warehouse can be reached and written to (run scripts.create_warehouse if not)",
          local is not None and not why, why)

    # ---- 2. the self-tests
    code, line = last_line("check_staging")
    check(f"staging and the move: {line}", code == 0 and passed(line))
    code, line = last_line("check_ui_stage")
    check(f"the staging page: {line}", code == 0 and passed(line))

    kinds = [k for k in NAMES if k in readers]
    staged, on_source, failures = {}, {}, []
    # ---- 3. the copy
    copy_ok, same_rows, prints = [], True, {}
    if local is not None:
        for kind in kinds:
            options = StageOptions(stage_schema=names_for(kind)["stage"])
            try:
                plans = plan_stage(readers[kind], TABLES, options)
                results = stage_tables(readers[kind], local.engine, plans, options, f"{kind}:checkpoint11")
                bad = [(r.table, r.status, r.message) for r in results if r.status != "staged" or not r.verified]
                copy_ok.append(not bad and {r.table: r.staged_rows for r in results} == ROWS)
                if bad:
                    failures.append(f"{NAMES[kind]}: {bad}")
                staged[kind] = staged_tables(local.engine, options)
                prints[kind] = fingerprint(local.engine, options.stage_schema,
                                           {t: s.split(".", 1)[1] for t, s in staged[kind].items()})
            except Exception as exc:
                copy_ok.append(False)
                failures.append(f"{NAMES[kind]}: {short(exc)}")
    check("every source is copied into staging, every table verified, with the rows of the source "
          "(2000 customers, 3000 accounts, 20000 transactions, 800 loans, 4 currencies)",
          local is not None and len(copy_ok) == len(kinds) == 3 and all(copy_ok), "; ".join(failures))
    names_ok = list(prints)
    for table in TABLES:
        if len({prints[k][table] for k in names_ok}) != 1:
            same_rows = False
    check("the three staging copies hold the same rows: the same count and the same sum of keys in every table",
          len(names_ok) == 3 and same_rows, str(prints))

    # ---- 4. the checks on staging equal the checks on the source
    differences = []
    for kind in kinds:
        if kind not in staged:
            continue
        try:
            meta = scan(readers[kind], "bankdemo")
            on_source[kind] = {r.check_id: (r.status, r.failed_rows) for r in run_checks(readers[kind], checks, meta)}
            ran, left_out, _ = run_staging_checks(local.engine, checks, staged[kind])
            on_staging = {r.check_id: (r.status, r.failed_rows) for r in ran}
            if on_staging != on_source[kind] or left_out:
                differences.append(f"{NAMES[kind]}: " + str({k: (on_source[kind].get(k), on_staging.get(k)) for k in on_staging
                                                             if on_source[kind].get(k) != on_staging.get(k)}) + str(left_out))
        except Exception as exc:
            differences.append(f"{NAMES[kind]}: {short(exc)}")
    check("the checks run on the staging copy answer exactly as on the source: every check, status and failing rows (15 fail)",
          len(on_source) == len(kinds) == 3 and not differences and all(
              sum(s == "fail" for s, _ in v.values()) == 15 for v in on_source.values()), "; ".join(differences))

    # ---- 5. the dry run
    plans_by, problems = {}, []
    for kind in kinds:
        if kind not in staged:
            continue
        try:
            plans_by[kind] = plan_move(local.engine, checks, staged[kind], move_options(kind, "clean"))
            got = {plans_by[kind].original[p.table]: p.rejected for p in plans_by[kind].plans}
            if got != REJECTED:
                problems.append(f"{NAMES[kind]}: {got}")
        except Exception as exc:
            problems.append(f"{NAMES[kind]}: {short(exc)}")
    check("the dry run on staging rejects the rows of the answer key: 85 customers, 24 accounts, 467 transactions, 46 loans",
          len(plans_by) == len(kinds) == 3 and not problems, "; ".join(problems))

    # ---- 6. scope clean, and 7. scope all, 8. compared
    clean_prints, all_prints, marked = {}, {}, {}
    outcome_clean, outcome_all = [], []
    for kind in kinds:
        if kind not in plans_by:
            continue
        n = names_for(kind)
        try:
            options = move_options(kind, "clean")
            results, made = move_tables(local.engine, local.engine, plans_by[kind], options, None, f"{kind}:checkpoint11")
            proof = verify_move(local.engine, plans_by[kind], results, options, made)
            bad = [r.table for r in results if r.status != "loaded" or not r.verified]
            wrong = [p["check"] for p in proof if p["failing rows"] or p["status"] != "pass"]
            outcome_clean.append("" if not bad and not wrong and len(proof) == 15 else
                                 f"{NAMES[kind]}: not loaded or not verified {bad}; failing on the target {wrong}; {len(proof)} proofs")
            clean_prints[kind] = fingerprint(local.engine, n["curated"], {t: t.replace(".", "_") for t in TABLES})
            rejected_rows = {t: counts(local.engine, n["reject"], t.replace(".", "_")) for t in TABLES}
            if rejected_rows != REJECTED:
                outcome_clean.append(f"{NAMES[kind]}: reject tables hold {rejected_rows}")
        except Exception as exc:
            outcome_clean.append(f"{NAMES[kind]}: {short(exc)}")
        try:
            options = move_options(kind, "all")
            results, made = move_tables(local.engine, local.engine, plans_by[kind], options, None, f"{kind}:checkpoint11")
            proof = verify_move(local.engine, plans_by[kind], results, options, made)
            bad = [r.table for r in results if r.status != "loaded" or not r.verified]
            wrong = [p["table"] for p in proof if p["status"] != "pass"]
            outcome_all.append("" if not bad and not wrong and len(proof) == 5 else
                               f"{NAMES[kind]}: not loaded or not verified {bad}; look-ups failing {wrong}")
            all_prints[kind] = fingerprint(local.engine, n["curated"], {t: t.replace(".", "_") for t in TABLES})
            marked[kind] = {t: counts(local.engine, n["curated"], t.replace(".", "_"), f"WHERE {FLAG} IS NOT NULL") for t in TABLES}
        except Exception as exc:
            outcome_all.append(f"{NAMES[kind]}: {short(exc)}")
    want_clean = {t: (ROWS[t] - REJECTED[t], None) for t in TABLES}
    check("scope clean: every table moves, every count adds up, the reject tables hold the rejected rows, and the same "
          "15 checks run on the target find 0 failing rows",
          len(clean_prints) == len(kinds) == 3 and not any(outcome_clean)
          and all({t: p[t][0] for t in TABLES} == {t: v[0] for t, v in want_clean.items()} for p in clean_prints.values()),
          "; ".join(o for o in outcome_clean if o) + str(clean_prints))
    check("scope all: every row moves (2000 customers, 3000 accounts, 20000 transactions, 800 loans) and exactly the bad "
          "rows are marked (85, 24, 467, 46)",
          len(all_prints) == len(kinds) == 3 and not any(outcome_all)
          and all({t: p[t][0] for t in TABLES} == ROWS for p in all_prints.values())
          and all(m == REJECTED for m in marked.values()), "; ".join(o for o in outcome_all if o) + str(marked))
    cleans, alls = list(clean_prints.values()), list(all_prints.values())
    check("the three databases give the same result: the same clean rows (count and sum of keys) and the same rows in 'all'",
          len(cleans) == 3 and all(c == cleans[0] for c in cleans[1:]) and len(alls) == 3
          and all(a == alls[0] for a in alls[1:]), str(clean_prints))

    # ---- 9. the transformations
    changed, outcome_tx = {}, []
    try:
        transforms = load_transforms(EXAMPLE)
    except Exception as exc:
        transforms = {}
        outcome_tx.append(short(exc))
    for kind in kinds:
        if kind not in plans_by or not transforms:
            continue
        n = names_for(kind)
        try:
            options = move_options(kind, "clean")
            results, made = move_tables(local.engine, local.engine, plans_by[kind], options, transforms, f"{kind}:checkpoint11")
            proof = verify_move(local.engine, plans_by[kind], results, options, made)
            bad = [(r.table, r.message) for r in results if r.status != "loaded" or not r.verified]
            wrong = [p["check"] for p in proof if p["failing rows"] or p["status"] not in ("pass", "skipped")]
            outcome_tx.append("" if not bad and not wrong else f"{NAMES[kind]}: {bad}; {wrong}")
            with local.engine.connect() as conn:
                changed[kind] = tuple(conn.execute(text(
                    f'SELECT COUNT(*), SUM(LENGTH(customer_name)), '
                    f"SUM(CASE WHEN source_system = 'BANKDEMO' THEN 1 ELSE 0 END), "
                    f'SUM(CASE WHEN moved_at IS NOT NULL THEN 1 ELSE 0 END) FROM "{n["curated"]}"."core_customer"')).one())
                states = conn.execute(text(f'SELECT status, COUNT(*) FROM "{n["curated"]}"."core_account" GROUP BY status '
                                           f"ORDER BY status")).all()
                changed[kind] += (tuple((s, int(c)) for s, c in states),)
        except Exception as exc:
            outcome_tx.append(f"{NAMES[kind]}: {short(exc)}")
    check("with the example transformations every table moves, and the three databases give the same changed rows "
          "(1915 customers marked BANKDEMO, the same names, the same account statuses in capitals)",
          len(changed) == len(kinds) == 3 and not any(outcome_tx) and len({str(v) for v in changed.values()}) == 1
          and all(v[0] == 1915 and v[2] == 1915 and v[3] == 1915 for v in changed.values()),
          "; ".join(o for o in outcome_tx if o) + str(changed))

    # ---- the clean-up
    if local is not None:
        for kind in kinds:
            drop_schemas(local.engine, kind)

    # ---- 10. the earlier proof
    code, line = last_line("checkpoint10", "CHECKPOINT 10")
    check("the earlier proof still passes: checkpoint10 (which includes checkpoints 9, 8 and 7)",
          code == 0 and line.strip() == "CHECKPOINT 10 PASSED", line)

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 11 PASSED" if ok else "CHECKPOINT 11 FAILED")
    if ok:
        print("\nTry it in the web page: docker compose exec app bash scripts/run_ui.sh, run the checks on page 3, "
              "then open 10. Stage and move.")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
