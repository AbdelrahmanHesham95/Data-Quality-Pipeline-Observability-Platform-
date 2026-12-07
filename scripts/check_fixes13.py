"""Self-test of Phase 13.2: fixing what the checks found, inside the guided flow.

It needs no database server and no browser. The source is the SQLite copy of BankDemo, staging is an empty SQLite
database. It proves: the fix suggestions for the staging copy, the preview that changes nothing, the fixes and the
second run of the checks, the job file with "fixes", a job run that makes the fixes before it moves, and the page.

Usage: python -m scripts.check_fixes13
"""
import logging
import os
import re
import tempfile
import warnings
from types import SimpleNamespace

logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event, text
from streamlit.testing.v1 import AppTest

from src.checks.definition import CheckDef
from src.checks.sample_db import make_minibank
from src.flow import fixes as fixes_module
from src.flow import runner
from src.flow.catalog import scan_catalog
from src.flow.check_forms import run_flow_checks
from src.flow.copy import copy_tables, plan_copy
from src.flow.fixes import (FixChoice, apply_fixes, fix_and_recheck, fix_suggestions, preview_fix, staged_meta)
from src.flow.job import Job, JobError
from src.flow.runner import run_job
from src.flow.selection import Selection
from src.staging.stage import StageOptions, staged_tables
from src.ui import page_flow
from src.warehouse import targets

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)
for name in ("MSSQL_READER_USER", "PG_READER_USER", "ORACLE_READER_USER"):
    os.environ[name] = ""
results = []
FILES = tempfile.TemporaryDirectory()
SECRET = "p@ss/w0rd!"


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    if not ok and detail:
        print("       " + str(detail)[:600])


def shared(*schemas):
    engine = create_engine(f"sqlite:///{FILES.name}/db{len(os.listdir(FILES.name))}.db")

    @event.listens_for(engine, "connect")
    def attach(dbapi_connection, _):
        for schema in schemas:
            dbapi_connection.execute(f"ATTACH DATABASE '{FILES.name}/{id(engine)}_{schema}.db' AS {schema}")

    return engine


def count(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


def texts(at):
    parts = [e.value for e in at.markdown] + [e.value for e in at.error] + [e.value for e in at.success] \
        + [e.value for e in at.info] + [e.value for e in at.warning] + [e.value for e in at.caption]
    return " | ".join(str(p) for p in parts)


def press(at, key):
    found = [b for b in at.button if b.key == key]
    assert found, f"no button '{key}' (found: {[b.key for b in at.button]})"
    return found[0].click().run()


def widget(at, key):
    for kind in (at.selectbox, at.multiselect, at.text_input, at.text_area, at.number_input):
        for w in kind:
            if w.key == key:
                return w
    raise AssertionError(f"no widget '{key}' (found: {[w.key for w in at.selectbox]})")


SOURCE = make_minibank()
BAD_BALANCES = count(SOURCE, "SELECT COUNT(*) FROM core.account WHERE balance < 0")

# ---- 1. the engine: suggest, preview, fix, check again --------------------------------------------------------
STAGING = shared("stg_bankdemo")
meta = scan_catalog(SOURCE, "minibank")
selection = Selection()
for table in ("core.customer", "core.account", "core.loan"):
    selection.add(table)
options = StageOptions(stage_schema="stg_bankdemo")
copy_tables(SOURCE, STAGING, plan_copy(SOURCE, selection, meta, options), selection, options, "minibank", None, "loader")
staged = {k: v for k, v in staged_tables(STAGING, options).items() if k in selection.picks}
small = selection.narrow(meta)
checks = [
    CheckDef(id="c_email", type="pattern", table="core.customer", columns=["email"], params={"like": "%@%.%"}, severity="error"),
    CheckDef(id="c_status", type="allowed_values", table="core.account", columns=["status"],
             params={"values": ["ACTIVE", "DORMANT"]}, severity="error"),
    CheckDef(id="c_range", type="range", table="core.account", columns=["balance"], params={"min": 0}, severity="error"),
    CheckDef(id="c_cmp", type="column_compare", table="core.loan", columns=["end_date", "start_date"],
             params={"op": ">="}, severity="error"),
    CheckDef(id="c_ok", type="not_null", table="core.account", columns=["account_id"], severity="error"),
    CheckDef(id="c_rows", type="row_count", table="core.customer", params={"min": 1}, severity="error"),
]
first = run_flow_checks(STAGING, checks, staged)
failing = {r.check_id: r.failed_rows for r in first[0] if r.status == "fail"}
check("the checks find the problems the fixes will be aimed at", set(failing) == {"c_email", "c_status", "c_range", "c_cmp"}
      and failing["c_range"] == BAD_BALANCES, str(failing))

mapped = staged_meta(small, staged)
check("the scan is renamed to the staging names, and the original scan is not changed",
      mapped.table("stg_bankdemo.core_account") is not None and small.table("core.account") is not None
      and staged_meta(None, staged) is None)
suggestions = fix_suggestions(STAGING, first[2], first[0], small, staged)
by_check = {s.check_id: s for s in suggestions}
check("a suggestion is made for each failing check, none for a check that passes, the biggest problem first",
      set(by_check) == set(failing) and [s.failed_rows for s in suggestions] == sorted(failing.values(), reverse=True),
      str([(s.check_id, s.failed_rows) for s in suggestions]))
check("the statements are aimed at the staging copy, not at the source",
      all("stg_bankdemo" in o.statement and "core.account" not in o.statement.replace("stg_bankdemo.core_account", "")
          for s in suggestions for o in s.options if o.statement), str([o.statement for o in by_check["c_range"].options]))
check("the options are the ones of Phase 10: clamp or flip a range, swap two dates, clear or set a value",
      {"clamp", "flip_sign", "set_null", "delete"} <= {o.key for o in by_check["c_range"].options}
      and "swap" in {o.key for o in by_check["c_cmp"].options}
      and by_check["c_status"].option("set_value").choices == ["ACTIVE", "DORMANT"])
check("a database with no fix statements (Teradata) gets no suggestions, and no error",
      fix_suggestions(SimpleNamespace(dialect=SimpleNamespace(name="teradata")), first[2], first[0], small, staged) == [])

balance_before = count(STAGING, "SELECT SUM(balance) FROM stg_bankdemo.core_account")
changes, why = preview_fix(STAGING, first[2], first[0], FixChoice("c_range", "clamp"), small, staged)
check("the preview says how many rows a fix would change", changes == BAD_BALANCES and why == "", str((changes, why)))
check("the preview changes nothing", count(STAGING, "SELECT SUM(balance) FROM stg_bankdemo.core_account") == balance_before)
check("a preview that cannot be made says why: a check that does not fail, an option that does not exist, a missing value",
      preview_fix(STAGING, first[2], first[0], FixChoice("c_ok", "delete"), small, staged)[0] is None
      and preview_fix(STAGING, first[2], first[0], FixChoice("c_range", "nope"), small, staged)[0] is None
      and preview_fix(STAGING, first[2], first[0], FixChoice("zzz", "delete"), small, staged)[0] is None)
with_value = {s.check_id: s for s in fix_suggestions(STAGING, first[2], first[0], small, staged,
                                                      [FixChoice("c_status", "set_value", "DORMANT")])}
check("a value the person chose is written into the statement, and the preview counts the rows it would set",
      "DORMANT" in with_value["c_status"].option("set_value").statement
      and preview_fix(STAGING, first[2], first[0], FixChoice("c_status", "set_value", "DORMANT"), small, staged)[0] == 10)

choices = [FixChoice("c_email", "set_null"), FixChoice("c_status", "set_value", "DORMANT"), FixChoice("c_range", "clamp"),
           FixChoice("c_cmp", "swap"), FixChoice("c_ok", "delete"), FixChoice("c_range", "nope")]
again, left_out, ran, fix_rows = fix_and_recheck(STAGING, checks, staged, first, choices, small)
status = {(r["check"], r["status"]) for r in fix_rows}
check("every fix is tried and says what happened; one for a check that passes, or for an option that does not exist, is skipped",
      len(fix_rows) == 6 and ("c_ok", "skipped") in status and ("c_range", "skipped") in status
      and {r["check"] for r in fix_rows if r["status"] == "fixed"} == {"c_email", "c_status", "c_range", "c_cmp"}, str(fix_rows))
check("each fix reports the rows it changed, as many as the check found",
      {r["check"]: r["rows changed"] for r in fix_rows if r["status"] == "fixed"} == failing, str(fix_rows))
check("the checks run again, and the fixed checks now pass",
      all(r.status == "pass" for r in again), str([(r.check_id, r.status, r.failed_rows) for r in again]))
check("the staging copy was fixed: no negative balance, only allowed statuses",
      count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE balance < 0") == 0
      and count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE status NOT IN ('ACTIVE','DORMANT')") == 0)
check("the source was not changed", count(SOURCE, "SELECT COUNT(*) FROM core.account WHERE balance < 0") == BAD_BALANCES
      and count(SOURCE, "SELECT COUNT(*) FROM core.account WHERE status NOT IN ('ACTIVE','DORMANT')") == 10)

# a fix that fails on the database is reported and rolled back, and the next fix still runs
broken = shared("stg_bankdemo")
copy_tables(SOURCE, broken, plan_copy(SOURCE, selection, meta, options), selection, options, "minibank", None, "loader")
first2 = run_flow_checks(broken, checks, staged)
suggestions2 = fix_suggestions(broken, first2[2], first2[0], small, staged)
real = fixes_module.run_option


def flaky(engine, statement, commit):
    if "balance" in statement:
        raise RuntimeError("the database refused it")
    return real(engine, statement, commit)


fixes_module.run_option = flaky
try:
    rows = apply_fixes(broken, suggestions2, [FixChoice("c_range", "clamp"), FixChoice("c_cmp", "swap")])
finally:
    fixes_module.run_option = real
check("a fix the database refuses is reported as failed with the reason, and the next fix still runs",
      rows[0]["status"] == "failed" and "refused" in rows[0]["note"] and rows[1]["status"] == "fixed", str(rows))
check("nothing of the refused fix was kept",
      count(broken, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE balance < 0") == BAD_BALANCES)

# a colon inside a value is written as it is (it is not taken for a parameter of the statement)
colon = shared("stg_bankdemo")
copy_tables(SOURCE, colon, plan_copy(SOURCE, selection, meta, options), selection, options, "minibank", None, "loader")
first3 = run_flow_checks(colon, checks, staged)
rows = apply_fixes(colon, fix_suggestions(colon, first3[2], first3[0], small, staged, [FixChoice("c_status", "set_value", "N:A")]),
                   [FixChoice("c_status", "set_value", "N:A")])
check("a value with a colon in it can be set", rows[0]["status"] == "fixed"
      and count(colon, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE status = 'N:A'") == 10, str(rows))

# ---- 2. the choices in the job file --------------------------------------------------------------------------
bad_choice = FixChoice("c_range", "clamp")
check("a fix choice writes itself as a small block and reads itself back",
      FixChoice.from_dict(FixChoice("c_status", "set_value", "DORMANT").to_dict()) == FixChoice("c_status", "set_value", "DORMANT")
      and bad_choice.to_dict() == {"check": "c_range", "option": "clamp"})
for label, data in (("a text", "x"), ("no option", {"check": "a"}), ("an unknown part", {"check": "a", "option": "b", "rows": 3})):
    try:
        FixChoice.from_dict(data)
        check(f"a fix choice with {label} is refused", False)
    except ValueError:
        check(f"a fix choice with {label} is refused", True)


def make_job(**changes):
    job = Job(name="fixes_job",
              source={"kind": "mssql", "host": "src", "port": 1433, "database": "BankDemo", "user": "reader",
                      "password_env": "DQ_SRC"},
              staging={"kind": "postgresql", "host": "stg", "port": 5432, "database": "dwh", "user": "loader",
                       "password_env": "DQ_STG"})
    for name in ("core.customer", "core.account", "core.loan"):
        job.selection.add(name)
    job.checks = [c for c in checks if c.id in ("c_email", "c_range", "c_status", "c_cmp")]
    job.fixes = [FixChoice("c_email", "set_null"), FixChoice("c_range", "clamp"), FixChoice("c_status", "set_value", "DORMANT"),
                 FixChoice("c_cmp", "swap")]
    for key, value in changes.items():
        setattr(job, key, value)
    return job


job = make_job()
text_job = job.to_yaml()
check("a job with fixes has no problems, and its file has a 'fixes' part and no password",
      job.problems() == [] and "fixes:" in text_job and SECRET not in text_job, str(job.problems()))
back = Job.from_yaml(text_job)
check("the fixes come back from the file the same", back.fixes == job.fixes and back.checks == job.checks)
check("a job without fixes writes no 'fixes' part, and an old job file (no 'fixes') still opens",
      "fixes:" not in make_job(fixes=[]).to_yaml() and Job.from_yaml(make_job(fixes=[]).to_yaml()).fixes == [])
check("a fix for a check that is not in the job is a problem",
      any("not one of the checks" in p for p in make_job(fixes=[FixChoice("ghost", "delete")]).problems()))
check("two fixes for one check is a problem, and 'set_value' without a value is a problem",
      any("more than one fix" in p for p in make_job(fixes=[FixChoice("c_range", "clamp"), FixChoice("c_range", "delete")]).problems())
      and any("needs a value" in p for p in make_job(fixes=[FixChoice("c_status", "set_value")]).problems()))
try:
    Job.from_yaml(text_job.replace("option: clamp}", "option: clamp, rows: 3}"))
    check("a mistake in the fixes of a job file is explained", False)
except JobError as exc:
    check("a mistake in the fixes of a job file is explained", "fixes:" in str(exc), str(exc))

# ---- 3. a job run fixes the staging copy and then moves ---------------------------------------------------------
ENV = {"DQ_SRC": SECRET, "DQ_STG": "other" + SECRET}


def run(job):
    log = []
    stg = shared("stg", "curated", "curated_reject", "dq_load")
    engines = {"src": SOURCE, "stg": stg}
    real_connect = runner.connect
    runner.connect = lambda c: (engines[c.host], "") if c.host in engines else (None, "Cannot reach the server.")
    try:
        return run_job(job, ENV, False, say=log.append), log, stg
    finally:
        runner.connect = real_connect


plain, plain_log, plain_stg = run(make_job(fixes=[]))
fixed, fixed_log, fixed_stg = run(make_job())
check("without fixes the job moves clean rows only, so rows are rejected",
      plain.ok and sum(r["rejected rows"] for r in plain.tables["moved"]) > 0 and "fixes" not in plain.tables,
      "\n".join(plain_log[-12:]))
check("with fixes the job makes them on the staging copy, checks again, and says so",
      fixed.ok and len(fixed.tables["fixes"]) == 4 and all(r["status"] == "fixed" for r in fixed.tables["fixes"])
      and any("fix for c_range" in line for step in fixed.steps for line in step.lines)
      and len(fixed.steps) == 8, "\n".join(fixed_log[-14:]))
check("after the fixes every check passes, so nothing is rejected and more rows reach the warehouse",
      all(c["status"] == "pass" for c in fixed.tables["checks"]) and sum(r["rejected rows"] for r in fixed.tables["moved"]) == 0
      and sum(r["clean"] for r in fixed.tables["move plan"]) > sum(r["clean"] for r in plain.tables["move plan"]),
      str(fixed.tables["moved"]))
check("the warehouse holds the fixed values, and the source still holds the original ones",
      count(fixed_stg, "SELECT COUNT(*) FROM curated.core_account WHERE balance < 0") == 0
      and count(SOURCE, "SELECT COUNT(*) FROM core.account WHERE balance < 0") == BAD_BALANCES)
broken_job = make_job(fixes=[FixChoice("c_range", "clamp")])
fixes_module.run_option = flaky
try:
    failed, failed_log, _ = run(broken_job)
finally:
    fixes_module.run_option = real
check("a fix that fails is reported in the step, and the job says it is not fully done",
      not failed.ok and any(r["status"] == "failed" for r in failed.tables["fixes"])
      and any("failed" in line and "c_range" in line for line in failed.steps[4].lines), "\n".join(failed_log[-12:]))

# ---- 4. the page ----------------------------------------------------------------------------------------------
STAGING_PAGE = shared("stg_bankdemo", "curated", "curated_reject", "dq_load")
ENGINES = {"src": SOURCE, "stg": STAGING_PAGE}
page_flow.connect = lambda c: (ENGINES[c.host], "") if c.host in ENGINES else (None, "Cannot reach the server.")


def drive():
    from src.ui import page_flow as page
    page.render()


at = AppTest.from_function(drive, default_timeout=240).run()
widget(at, "fl_src_kind").select("PostgreSQL")
at.run()
for key, value in (("host", "src"), ("db", "BankDemo"), ("user", "reader"), ("password", "secret-1")):
    widget(at, f"fl_src_{key}_postgresql").set_value(value)
at.run()
at = press(at, "fl_src_connect")
at = press(at, "fl_scan")
at.session_state["fl_step"] = "3 Pick"
at.run()
widget(at, f"fl_pick_tables_{at.session_state['fl']['version']}").set_value(["core.customer", "core.account", "core.loan"])
at.run()
at.session_state["fl_step"] = "4 Stage"
at.run()
for key, value in (("host", "stg"), ("db", "dwh"), ("user", "loader"), ("password", "secret-2")):
    widget(at, f"fl_stg_{key}_postgresql").set_value(value)
at.run()
at = press(at, "fl_stg_connect")
at = press(at, "fl_preview")
at = press(at, "fl_copy")
at.session_state["fl_step"] = "5 Check"
at.run()
at = press(at, "fl_suggest")
at = press(at, "fl_untick_all")


def add_check(at, kind, table, column, params):
    widget(at, "fl_add_kind").select(kind)
    at.run()
    widget(at, "fl_add_table").select(table)
    at.run()
    widget(at, f"fl_add_column_{table}").select(column)
    at.run()
    for key, value in params.items():
        widget(at, key).set_value(value)
        at.run()
    return press(at, "fl_add_check")


at = add_check(at, "range", "core.account", "balance", {"fl_add_range_min": "0"})
at = add_check(at, "allowed_values", "core.account", "status", {"fl_add_allowed_values_values": "ACTIVE, DORMANT"})
at = add_check(at, "pattern", "core.customer", "email", {"fl_add_pattern_like": "%@%.%"})
manual = at.session_state["fl"]["manual"]
range_id, status_id, email_id = manual[0].id, manual[1].id, manual[2].id
check("before the checks run, the page offers no fixes", "Fix what failed" not in " ".join(e.label for e in at.expander))
at = press(at, "fl_run_checks")
labels = " | ".join(e.label for e in at.expander)
check("when checks fail, the page shows 'Fix what failed' under the results", "Fix what failed: 3 checks found problems" in labels, labels)
check("each failing check offers its fixes, and starts on 'Leave them as they are'",
      all(widget(at, f"fl_fix_{i}").value == "" for i in (range_id, status_id, email_id))
      and widget(at, f"fl_fix_{range_id}").options[0] == "Leave them as they are"
      and any("nearest limit" in o for o in widget(at, f"fl_fix_{range_id}").options)
      and any("Delete the failing rows" in o for o in widget(at, f"fl_fix_{email_id}").options))
check("the apply and the preview buttons wait until a fix is chosen",
      [b for b in at.button if b.key == "fl_fix_apply"][0].disabled and [b for b in at.button if b.key == "fl_fix_preview"][0].disabled)

widget(at, f"fl_fix_{range_id}").select("clamp")
widget(at, f"fl_fix_{status_id}").select("set_value")
widget(at, f"fl_fix_{email_id}").select("set_null")
at.run()
check("a fix that needs a value asks for it, starting from the best guess",
      widget(at, f"fl_fixvalue_{status_id}_set_value").value in ("ACTIVE", "DORMANT"), texts(at))
widget(at, f"fl_fixvalue_{status_id}_set_value").select("DORMANT")
at.run()
at = press(at, "fl_fix_preview")
check("the preview shows how many rows each fix would change, and nothing is changed",
      "Nothing was changed" in texts(at) and sorted(at.dataframe[-1].value["rows it would change"]) == sorted([BAD_BALANCES, 10, 20])
      and count(STAGING_PAGE, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE balance < 0") == BAD_BALANCES,
      str(at.dataframe[-1].value) if at.dataframe else texts(at))
at = press(at, "fl_fix_apply")
flow = at.session_state["fl"]
run_now = flow["check_run"]
check("making the fixes changes the staging copy, and the checks run again",
      count(STAGING_PAGE, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE balance < 0") == 0
      and all(r.status == "pass" for r in run_now["results"]) and int(
          [m for m in at.metric if m.label == "Fail"][0].value) == 0, texts(at))
check("the page lists what each fix did, and the fix panel is gone because nothing fails",
      [r["status"] for r in flow["fix_run"]] == ["fixed"] * 3 and "Fix what failed" not in " ".join(e.label for e in at.expander))
check("the choices are kept: one per check, with the value that was typed",
      {(f.check, f.option, f.value) for f in flow["fixes"]}
      == {(range_id, "clamp", None), (status_id, "set_value", "DORMANT"), (email_id, "set_null", None)}, str(flow["fixes"]))
check("the source was not changed by the page", count(SOURCE, "SELECT COUNT(*) FROM core.account WHERE balance < 0") == BAD_BALANCES)

built = page_flow._build_job(flow, {"name": "page_job", "same": True, "schemas": {"clean": "curated", "reject": "curated_reject",
                                                                                   "log": "dq_load"},
                                    "move": Job().move})
yaml_text = built.to_yaml()
check("the job built from the page holds the fixes and the checks they belong to, and no password",
      len(built.fixes) == 3 and {f.check for f in built.fixes} <= {c.id for c in built.checks}
      and "fixes:" in yaml_text and "secret-1" not in yaml_text and "secret-2" not in yaml_text
      and not [p for p in built.problems() if p.startswith("fixes")], str(built.problems()))

# going back to an earlier step: a new copy forgets the fix report, but keeps the choices
page_flow._forget_from(flow, "copy")
check("a new copy forgets the report of the fixes but keeps the choices; a new selection forgets both",
      flow["fix_run"] is None and len(flow["fixes"]) == 3 and (page_flow._forget_from(flow, "selection") or True)
      and flow["fixes"] == [])

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
passed = sum(ok for _, ok in results)
print(f"\n{passed} of {len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
