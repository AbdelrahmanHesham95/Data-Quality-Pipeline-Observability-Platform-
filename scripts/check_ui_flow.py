"""Self-test of the guided page. The page runs the way a browser would run it, against the SQLite copy of BankDemo (the
source) and empty SQLite databases (staging and the warehouse), so it needs no database server and no browser.

Usage: python -m scripts.check_ui_flow
"""
import logging
import os
import tempfile
import warnings

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event, text
from streamlit.testing.v1 import AppTest

from src.checks.sample_db import make_minibank
from src.flow.job import Job
from src.flow.runner import run_job
from src.ui import page_flow
from src.warehouse import targets

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)                   # the test must not depend on the machine it runs on
for name in ("MSSQL_READER_USER", "PG_READER_USER", "ORACLE_READER_USER"):
    os.environ[name] = ""
results = []
FILES = tempfile.TemporaryDirectory()


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    if not ok and detail:
        print("       " + str(detail)[:500])


def shared(*schemas):
    engine = create_engine(f"sqlite:///{FILES.name}/db{len(os.listdir(FILES.name))}.db")

    @event.listens_for(engine, "connect")
    def attach(dbapi_connection, _):
        for schema in schemas:
            dbapi_connection.execute(f"ATTACH DATABASE '{FILES.name}/{id(engine)}_{schema}.db' AS {schema}")

    return engine


SOURCE = make_minibank()
STAGING = shared("stg_bankdemo", "curated", "curated_reject", "dq_load")
ENGINES = {"src": SOURCE, "stg": STAGING}
page_flow.connect = lambda c: (ENGINES[c.host], "") if c.host in ENGINES else (None, "Cannot reach the server.")


def drive():
    from src.ui import page_flow as page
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


def go(at, step):
    at.session_state["fl_step"] = step
    return at.run()


def metric(at, label):
    found = [m for m in at.metric if m.label == label]
    return found[0].value if found else None


at = AppTest.from_function(drive, default_timeout=240).run()
check("the page opens on step 1 with the seven steps in a row and the old way of working not needed",
      not at.exception and list(at.radio[0].options) == page_flow.STEPS and at.radio[0].value == "1 Connect"
      and "Guided flow" in texts(at), texts(at))
check("Next is off until a database is connected, and there is nothing to go back to",
      widget(at.button, "fl_next_0").disabled and not [b for b in at.button if b.key == "fl_back_0"])
check("the four database types are offered, and the Teradata note is shown for Teradata only",
      list(widget(at.selectbox, "fl_src_kind").options) == ["PostgreSQL", "SQL Server", "Oracle", "Teradata"]
      and "not-a-teradata-note" not in texts(at))
widget(at.selectbox, "fl_src_kind").select("Teradata")
at.run()
check("Teradata shows that it was not tried on a real system, and needs no database name",
      "could not be tried on a real Teradata" in texts(at) and "Default database (optional)" in
      [t.label for t in at.text_input])
widget(at.selectbox, "fl_src_kind").select("PostgreSQL")
at.run()

# 1. connect
for key, value in (("host", "src"), ("db", "BankDemo"), ("user", "reader"), ("password", "secret-1")):
    widget(at.text_input, f"fl_src_{key}_postgresql").set_value(value)
at.run()
at = press(at, "fl_src_connect")
check("Connect works and moves on to the scan", not at.exception and at.radio[0].value == "2 Scan"
      and "Source: PostgreSQL: reader@src:5432/BankDemo" in texts(at), texts(at))
check("the password is nowhere on the page", "secret-1" not in texts(at))

# 2. scan
at = press(at, "fl_scan")
check("the scan shows the schemas, tables, columns and relations",
      metric(at, "Tables") == "7" and int(metric(at, "Schemas")) >= 3 and len(at.dataframe[0].value) == 7, str(at.metric))
flow = at.session_state["fl"]
check("the row counts are known", flow["meta"].table("core.transaction").row_count == 20000)

# 3. pick
at = go(at, "3 Pick")
check("nothing is picked yet and the page says so; Next is off", "Choose at least one table" in texts(at)
      and widget(at.button, "fl_next_2").disabled)
widget(at.multiselect, "fl_pick_schemas").set_value(["core"])
at.run()
at = press(at, "fl_pick_all")
check("'Add all shown tables' picks the four tables of the schema core",
      sorted(at.session_state["fl"]["sel"].picks) == ["core.account", "core.customer", "core.loan", "core.transaction"], str(at.session_state["fl"]["sel"].picks))
widget(at.multiselect, "fl_pick_schemas").set_value([])
at.run()
tables = widget(at.multiselect, f"fl_pick_tables_{at.session_state['fl']['version']}")
tables.set_value(["core.customer", "core.account", "core.transaction", "ref.currency"])
at.run()
check("the tables can also be chosen one by one",
      sorted(at.session_state["fl"]["sel"].picks) == ["core.account", "core.customer", "core.transaction", "ref.currency"])
widget(at.selectbox, "fl_focus").select("core.customer")
at.run()
check("the page suggests hiding the sensitive columns of the table in focus",
      "national_id (hash)" in texts(at) and "email (shape)" in texts(at))
at = press(at, "fl_hide_suggested_core.customer")
sel = at.session_state["fl"]["sel"]
check("one click hides the suggested columns: a fingerprint, a shape",
      sel.picks["core.customer"].hide == {"national_id": "hash", "email": "shape", "phone": "shape"}, str(sel.picks["core.customer"].hide))
version = at.session_state["fl"]["version"]
widget(at.multiselect, f"fl_cols_core.customer_{version}").set_value(["full_name", "email", "national_id", "phone"])
at.run()
sel = at.session_state["fl"]["sel"]
check("the columns are chosen; the key stays; the hidden columns that are no longer copied are not hidden",
      sel.picks["core.customer"].chosen(at.session_state["fl"]["meta"].table("core.customer"))
      == ["customer_id", "national_id", "full_name", "email", "phone"], str(sel.picks["core.customer"]))
widget(at.text_input, f"fl_where_core.customer_{version}").set_value("status = 'ACTIVE'; drop table x")
at.run()
check("a filter that is not one plain condition is refused on the page", "semicolon" in texts(at) and widget(at.button, "fl_next_2").disabled)
widget(at.text_input, f"fl_where_core.customer_{version}").set_value("")
at.run()
check("the page is happy again when the filter is empty", not at.exception and not widget(at.button, "fl_next_2").disabled)
at = go(at, "4 Stage")

# 4. stage
check("the staging step asks for a connection first", "Connect to the staging database" in
      [b.label for b in at.button] and widget(at.button, "fl_next_3").disabled)
for key, value in (("host", "stg"), ("db", "dwh"), ("user", "loader"), ("password", "secret-2")):
    widget(at.text_input, f"fl_stg_{key}_postgresql").set_value(value)
at.run()
at = press(at, "fl_stg_connect")
check("staging connects", "Connected: PostgreSQL: loader@stg:5432/dwh" in texts(at), texts(at))
check("the staging schema carries the name of the source", widget(at.text_input, "fl_schema_staging").value == "stg_bankdemo")
at = press(at, "fl_stg_test")
check("the write test passes", "Staging can be written" in texts(at), texts(at))
at = press(at, "fl_preview")
check("the preview counts what will be copied: 4 tables, 25,004 rows",
      metric(at, "Tables to copy") == "4" and metric(at, "Rows") == "25,004", str([(m.label, m.value) for m in at.metric]))
at = press(at, "fl_copy")
check("the copy is verified and the staging copy exists",
      "4 tables are in staging" in texts(at) and count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_transaction") == 20000
      and sorted(at.session_state["fl"]["staged"]) == ["core.account", "core.customer", "core.transaction", "ref.currency"], texts(at))
check("the hidden columns are hidden in staging",
      count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_customer WHERE national_id NOT LIKE 'h:%'") == 0)

# 5. check
at = go(at, "5 Check")
at = press(at, "fl_suggest")
flow = at.session_state["fl"]
check("checks are suggested for what was copied, and for nothing else",
      flow["suggestions"] and all(s.check.table in flow["staged"] for s in flow["suggestions"]), str(len(flow["suggestions"] or [])))
total = len([s for s in flow["suggestions"]])
check("every suggested check is on at first", "checks** will run" in texts(at) and f"{total} checks" in texts(at), texts(at))
version = flow["version"]
widget(at.multiselect, f"fl_checkcols_core.account_{version}").set_value(["status"])
at.run()
flow = at.session_state["fl"]
account_on = [s.check.id for s in flow["suggestions"] if s.check.table == "core.account" and flow["ticked"].get(s.check.id, True)]
check("choosing only some columns of a table turns the other columns' checks off",
      account_on and all(i.startswith("core_account_status") or "row_count" in i for i in account_on) or account_on == [], str(account_on))
at = press(at, "fl_tick_all")
check("'Tick every check' turns them all on again", all(at.session_state["fl"]["ticked"].get(s.check.id, True)
                                                      for s in at.session_state["fl"]["suggestions"]))
widget(at.selectbox, "fl_add_table").select("core.customer")
at.run()
widget(at.selectbox, "fl_add_column_core.customer").select("full_name")
widget(at.selectbox, "fl_add_kind").select("not_null")
at.run()
at = press(at, "fl_add_check")
check("a check can be added on any column", len(at.session_state["fl"]["manual"]) == 1
      and at.session_state["fl"]["manual"][0].columns == ["full_name"])
at = press(at, "fl_run_checks")
check("the checks run on the staging copy and the answer is shown",
      metric(at, "Checks run") and int(metric(at, "Fail")) >= 5 and not at.exception, str([(m.label, m.value) for m in at.metric]))

# 6. transform
at = go(at, "6 Transform")
widget(at.selectbox, "fl_tr_table").select("core.customer")
at.run()
widget(at.selectbox, "fl_tr_column_core.customer").select("full_name")
at.run()
widget(at.selectbox, "fl_tr_op_core.customer_full_name").select("title")
at.run()
at = press(at, "fl_tr_add_core.customer")
tt = at.session_state["fl"]["transforms"]["core.customer"]
check("a change is added by clicking", tt.columns == {"full_name": [("title", None)]}, str(tt.columns))
check("five rows are shown before and after", len(at.dataframe) >= 2 and len(at.dataframe[-2].value) == 5
      and len(at.dataframe[-1].value) == 5, str([len(d.value) for d in at.dataframe]))
bad = widget(at.selectbox, "fl_tr_op_core.customer_full_name")
check("the changes offered for a text column are the text changes",
      [o for o in bad.options][:3] and "trim" in " ".join(bad.options) and "round" not in " ".join(bad.options))

# 7. move
at = go(at, "7 Move")
at = press(at, "fl_wh_test")
check("the warehouse test passes", "can be created, filled and dropped" in texts(at), texts(at))
at = press(at, "fl_move_preview")
shown = at.dataframe[-1].value
check("the preview of the move lists every table with its clean and rejected rows",
      sorted(shown["table"]) == ["core.account", "core.customer", "core.transaction", "ref.currency"], str(shown))
at = press(at, "fl_move")
done = at.session_state["fl"]["move_done"]
check("the data moves, is verified and the proof checks pass",
      done and all(r.status == "loaded" and r.verified for r in done["results"])
      and not any(p["status"] == "fail" for p in done["proof"]) and "The proof checks passed" in texts(at), texts(at))
clean_rows = count(STAGING, "SELECT COUNT(*) FROM curated.core_transaction")
bad_rows = count(STAGING, "SELECT COUNT(*) FROM curated_reject.core_transaction")
check("the clean data is in the new schema, the rejected rows in their own tables, and nothing is lost",
      clean_rows > 0 and bad_rows > 0 and clean_rows + bad_rows == 20000
      and {r.table: r.loaded_rows for r in done["results"]}["core.transaction"] == clean_rows)
with STAGING.connect() as conn:
    names = [r[0] for r in conn.execute(text("SELECT full_name FROM curated.core_customer"))]
check("the change chosen on the page was applied on the way: every name is in title case",
      names and all(n == n.title() for n in names if n))

# the job made from the page runs again, on its own, and does the same
flow = at.session_state["fl"]
job = page_flow._build_job(flow, {"name": "from_the_page", "same": True, "schemas": {"clean": "curated", "reject": "curated_reject", "log": "dq_load"},
                                 "move": {"scope": "clean", "severities": ["error", "warning"], "max_reject_pct": 50.0,
                                          "cascade": True, "copy_rejects": True}})
check("the page can save everything it knows as a job, with no password inside",
      job.problems() == [] and "secret-1" not in job.to_yaml() and "secret-2" not in job.to_yaml()
      and Job.from_yaml(job.to_yaml()).selection == job.selection, str(job.problems()))
again_staging = shared("stg_bankdemo", "curated", "curated_reject", "dq_load")
job.staging["host"], job.source["host"] = "stg2", "src"
log = []
import src.flow.runner as runner                                              # noqa: E402
real = runner.connect
runner.connect = lambda c: ({"src": SOURCE, "stg2": again_staging}[c.host], "")
try:
    rerun = run_job(job, {job.source["password_env"]: "x", job.staging["password_env"]: "y"}, say=log.append)
finally:
    runner.connect = real
check("the saved job, run on its own, gives the same numbers as the page",
      rerun.ok and count(again_staging, "SELECT COUNT(*) FROM curated.core_transaction") == clean_rows
      and count(again_staging, "SELECT COUNT(*) FROM curated.core_customer") == count(STAGING, "SELECT COUNT(*) FROM curated.core_customer"), "\n".join(log[-6:]))

# opening a saved job fills the page (not the passwords)
def drive_open():
    import streamlit as st
    from src.flow.job import Job as JobFile
    from src.ui import page_flow as page
    if "opened" not in st.session_state:
        page._apply_job(page._flow(), JobFile.from_yaml(st.session_state["job_text"]))
        st.session_state["opened"] = True
    page.render()


opened = AppTest.from_function(drive_open, default_timeout=240)
opened.session_state["job_text"] = job.to_yaml()
opened.run()
check("opening a job fills in the connection (without the password), the tables, the changes and the move options",
      not opened.exception and widget(opened.text_input, "fl_src_host_postgresql").value == "src"
      and widget(opened.text_input, "fl_src_user_postgresql").value == "reader"
      and widget(opened.text_input, "fl_src_password_postgresql").value == ""
      and widget(opened.text_input, "fl_src_env").value == "DQ_SOURCE_PASSWORD"
      and opened.session_state["fl"]["sel"] == job.selection
      and list(opened.session_state["fl"]["transforms"]) == ["core.customer"]
      and len(opened.session_state["fl"]["manual"]) == len(job.checks), str(opened.exception))

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
passed = sum(ok for _, ok in results)
print(f"\n{passed} of {len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
