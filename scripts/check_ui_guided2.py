"""Self-test of steps 4 and 5 of the new guided page: the list of checks (names you can change) and the fixes. The page runs
the way a browser would run it, against the SQLite copy of BankDemo and an empty SQLite database for staging, so it needs
no database server and no browser.

Usage: python -m scripts.check_ui_guided2
"""
import logging
import os
import tempfile
import warnings

logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event, text
from streamlit.testing.v1 import AppTest

from src.checks.sample_db import make_minibank
from types import SimpleNamespace

from src.flow.guided import grid_key
from src.flow.guided_checks import apply_check_rows, check_rows, suggested_fix
from src.ui.logic import selected_checks
from src.ui import page_guided
from src.warehouse import targets

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)
for name in ("MSSQL_READER_USER", "PG_READER_USER", "ORACLE_READER_USER"):
    os.environ[name] = ""
results = []
FILES = tempfile.TemporaryDirectory()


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


SOURCE = make_minibank()
STAGING = shared("stg_bankdemo")
ENGINES = {"src": SOURCE, "stg": STAGING}
page_guided.connect = lambda c: (ENGINES[c.host], "") if c.host in ENGINES else (None, "Cannot reach the server.")


def drive():
    from src.ui import page_guided as page
    page.render()


def count(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


def texts(at):
    parts = [e.value for e in at.markdown] + [e.value for e in at.error] + [e.value for e in at.success] \
        + [e.value for e in at.info] + [e.value for e in at.warning] + [e.value for e in at.caption] \
        + [e.value for e in at.title] + [e.value for e in at.subheader]
    return " | ".join(str(p) for p in parts)


def press(at, key):
    found = [b for b in at.button if b.key == key]
    assert found, f"no button '{key}' (found: {[b.key for b in at.button]})"
    return found[0].click().run()


def widget(items, key):
    found = [w for w in items if w.key == key]
    assert found, f"no widget '{key}' (found: {[w.key for w in items]})"
    return found[0]


def tick(at, key, edits):
    """Edit a grid the way a person does: {row number: {column: value}}."""
    at.session_state[key] = {"edited_rows": edits, "added_rows": [], "deleted_rows": []}
    return at.run()


def box(at, start):
    found = [c for c in at.checkbox if c.label.startswith(start)]
    assert found, f"no checkbox '{start}' (found: {[c.label for c in at.checkbox]})"
    return found[0]


def flow_of(at):
    return at.session_state["fl"]


def add_check(at, kind, table, column, params):
    widget(at.selectbox, "fl_add_kind").select(kind)
    at.run()
    widget(at.selectbox, "fl_add_table").select(table)
    at.run()
    widget(at.selectbox, f"fl_add_column_{table}").select(column)
    at.run()
    for key, value in params.items():
        widget(at.text_input, key).set_value(value)
        at.run()
    return press(at, "fl_add_check")


# ---- the rules, on their own -------------------------------------------------------------------------------------
fix = lambda key, risk, statement="update x", needs=False: SimpleNamespace(key=key, risk=risk, statement=statement, needs_value=needs)  # noqa: E731
check("the suggested fix is the gentlest one that needs no value",
      suggested_fix(SimpleNamespace(options=[fix("delete", "high"), fix("set_value", "low", needs=True), fix("clamp", "medium"),
                                             fix("set_null", "low")])) == "set_null")
check("no fix is suggested when none can run by itself",
      suggested_fix(SimpleNamespace(options=[fix("review", "low", ""), fix("set_value", "low", needs=True)])) == "")

# ---- the way in: steps 1 to 3 ------------------------------------------------------------------------------------
at = AppTest.from_function(drive, default_timeout=240).run()
for key, value in (("host", "src"), ("db", "BankDemo"), ("user", "reader"), ("password", "secret-1")):
    widget(at.text_input, f"fl_src_{key}_postgresql").set_value(value)
at.run()
at = press(at, "gd_scan")
at = press(at, "gd_continue_1")
for key, value in (("host", "stg"), ("db", "dwh"), ("user", "loader"), ("password", "secret-2")):
    widget(at.text_input, f"fl_stg_{key}_postgresql").set_value(value)
at.run()
at = press(at, "gd_stg")
at = press(at, "gd_continue_2")
at.multiselect[0].set_value(["core"])
at.run()
box(at, "Select all 4").set_value(True)
at.run()
at = press(at, "gd_copy")
check("the way in works: four tables are in staging", len(flow_of(at)["staged"]) == 4, texts(at))
at.session_state["gd_step"] = "4 Checks"
at.run()

# ---- 4. checks ---------------------------------------------------------------------------------------------------
flow = flow_of(at)
check("step 4 suggests checks by itself, from the copy, without a button", not at.exception and flow["suggestions"]
      and "Which checks should run" in texts(at) and not [b for b in at.button if b.key == "fl_suggest"], texts(at))
total = len(check_rows(flow["suggestions"], flow["ticked"], flow["manual"]))
check("every suggested check is in one list and the tick above it says so", box(at, "Run all").label == f"Run all {total} shown checks"
      and box(at, "Run all").value, [c.label for c in at.checkbox])
check("the only buttons are the ones of this step", sorted(b.key for b in at.button if b.key and not b.key.startswith("fl_add")
                                                         and not b.key.startswith("gd_stg")) == ["gd_run"], [b.key for b in at.button])
rows = check_rows(flow["suggestions"], flow["ticked"], flow["manual"])
first, second = rows[0], rows[1]
key = grid_key("gd_checks", flow["version"], [r["id"] for r in rows])
at = tick(at, key, {0: {"name": "Our own name for the first check", "severity": "error", "allowed %": 2.5}, 1: {"on": False}})
flow = flow_of(at)
checks = {c.id: c for c in selected_checks(flow["suggestions"], flow["ticked"], flow["manual"])}
named = next(s.check for s in flow["suggestions"] if s.check.id == first["id"])
check("a name is changed in the list, and kept in the check", named.description == "Our own name for the first check"
      and named.severity == "error" and named.threshold_pct == 2.5, str(named))
check("a check is turned off in the list, and is not run", second["id"] not in checks and first["id"] in checks)
check("a name that is emptied does not erase the old one",
      not apply_check_rows(flow["suggestions"], flow["ticked"], flow["manual"], [{"id": first["id"], "on": True, "name": "  ",
                                                                                 "severity": "error", "allowed %": 2.5}])
      and named.description == "Our own name for the first check")
check("a severity or a number that makes no sense is ignored",
      not apply_check_rows(flow["suggestions"], flow["ticked"], flow["manual"],
                           [{"id": first["id"], "on": True, "name": "Our own name for the first check", "severity": "dreadful",
                             "allowed %": 400}])
      and named.severity == "error" and named.threshold_pct == 2.5)
box(at, "Run all").set_value(True)
at.run()
check("the tick above the list turns every shown check on again", second["id"] in {c.id for c in selected_checks(
    flow_of(at)["suggestions"], flow_of(at)["ticked"], flow_of(at)["manual"])})
at = add_check(at, "range", "core.account", "balance", {"fl_add_range_min": "0"})
at = add_check(at, "allowed_values", "core.account", "status", {"fl_add_allowed_values_values": "ACTIVE, DORMANT"})
at = add_check(at, "pattern", "core.customer", "email", {"fl_add_pattern_like": "%@%.%"})
manual = flow_of(at)["manual"]
range_id, status_id, email_id = manual[0].id, manual[1].id, manual[2].id
check("checks you add appear in the same list", {range_id, status_id, email_id} <=
      {r["id"] for r in check_rows(flow_of(at)["suggestions"], flow_of(at)["ticked"], flow_of(at)["manual"])})
at = press(at, "gd_run")
run = flow_of(at)["check_run"]
check("the checks run on the copy, and the answer uses the names", run and "failed" in texts(at)
      and any(r.status == "fail" for r in run["results"]) and "Our own name for the first check" in
      " ".join(str(v) for v in at.dataframe[-1].value["check"]), texts(at))
check("the Continue button is there", [b for b in at.button if b.key == "gd_continue_4"])
at = press(at, "gd_continue_4")
check("Continue opens step 5", at.radio[0].value == "5 Fixes" and "Fix what failed" in texts(at), texts(at))

# ---- 5. fixes ----------------------------------------------------------------------------------------------------
failing = [r.check_id for r in flow_of(at)["check_run"]["results"] if r.status == "fail"]
picked = {i: widget(at.selectbox, f"gd_fix_{i}").value for i in (range_id, status_id, email_id) if f"gd_fix_{i}" in [s.key for s in at.selectbox]}
check("every failing check that has a fix shows it, and the gentlest one is already chosen",
      set(failing) >= {range_id, status_id, email_id} and picked and any(picked.values()), str(picked) + " " + str(failing))
check("how many rows each fix would change is shown without pressing anything", "Would change" in " ".join(
    e.value for e in at.caption), [e.value for e in at.caption])
check("the one button says how many fixes it makes", any(b.key == "gd_fix_apply" and "fixes and check again" in b.label for b in at.button))
bad = count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE balance < 0")
widget(at.selectbox, f"gd_fix_{range_id}").select("clamp")
for other in [s for s in at.selectbox if s.key and s.key.startswith("gd_fix_") and s.key != f"gd_fix_{range_id}"]:
    other.select("")
at.run()
check("choosing 'Leave as is' takes a check out of the fixes", "Make 1 fix and check again" in [b.label for b in at.button], [b.label for b in at.button])
at = press(at, "gd_fix_apply")
flow = flow_of(at)
outcome = at.dataframe[0].value if at.dataframe else None
check("the fix is made on the copy and the checks run again", bad > 0
      and count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE balance < 0") == 0, texts(at))
check("the page shows, for each failed check, the rows before and after, and what became of it",
      outcome is not None and set(outcome.columns) >= {"failed rows before", "failed rows now", "result"}
      and "fixed" in set(outcome["result"]) and "still fails" in set(outcome["result"]), str(outcome))
check("the fix that was made is kept for the job file", [f.check for f in flow["fixes"]] == [range_id], str(flow["fixes"]))
check("the source is untouched", count(SOURCE, "SELECT COUNT(*) FROM core.account WHERE balance < 0") == bad)
at = press(at, "gd_continue_5")
check("Continue opens step 6, the move", at.radio[0].value == "6 Move" and "Move the data into the warehouse" in texts(at), texts(at))

failed = [label for label, ok in results if not ok]
for label, ok in results:
    print(("ok   " if ok else "FAIL ") + label)
print(f"\n{len(results) - len(failed)} of {len(results)} checks passed")
raise SystemExit(1 if failed else 0)
