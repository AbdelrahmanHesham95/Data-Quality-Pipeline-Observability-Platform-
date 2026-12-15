"""Self-test of the new guided page (steps 1 to 3). The page runs the way a browser would run it, against the SQLite
copy of BankDemo (the source) and empty SQLite databases (staging), so it needs no database server and no browser.

Usage: python -m scripts.check_ui_guided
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
from src.flow.guided import grid_key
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


def st_seq(at):
    return at.session_state["gd_fseq"]


def flow_of(at):
    return at.session_state["fl"]


at = AppTest.from_function(drive, default_timeout=240).run()
check("the page opens on step 1 with the seven steps in a row",
      not at.exception and list(at.radio[0].options) == page_guided.STEPS and at.radio[0].value == "1 Scan", texts(at))
check("the only button is the one that connects and scans, and it is off until a server is typed",
      [b.key for b in at.button if b.key.startswith("gd_")] == ["gd_scan"] and widget(at.button, "gd_scan").disabled)

# 1. scan
for key, value in (("host", "src"), ("db", "BankDemo"), ("user", "reader"), ("password", "secret-1")):
    widget(at.text_input, f"fl_src_{key}_postgresql").set_value(value)
at.run()
at = press(at, "gd_scan")
check("one button connects and scans", not at.exception and flow_of(at)["meta"] is not None
      and "7 tables" in texts(at) and len(at.dataframe[0].value) == 7, texts(at))
check("the row counts are known and the password is nowhere on the page",
      flow_of(at)["meta"].table("core.transaction").row_count == 20000 and "secret-1" not in texts(at))
at = press(at, "gd_continue_1")
check("Continue opens step 2", at.radio[0].value == "2 Where to" and "Where should the copy go" in texts(at), texts(at))

# 2. where to
check("the copy gets a schema name made from the source, in the staging login's own words",
      widget(at.text_input, "fl_schema_staging").value == "stg_bankdemo")
for key, value in (("host", "stg"), ("db", "dwh"), ("user", "loader"), ("password", "secret-2")):
    widget(at.text_input, f"fl_stg_{key}_postgresql").set_value(value)
at.run()
check("Continue is not offered before the connection is tested", not [b for b in at.button if b.key == "gd_continue_2"])
widget(at.text_input, "fl_schema_staging").set_value("bad name!")
at.run()
check("a schema name with spaces is refused and the button is off",
      "must be letters, digits and _" in texts(at) and widget(at.button, "gd_stg").disabled)
widget(at.text_input, "fl_schema_staging").set_value("stg_bankdemo")
at.run()
at = press(at, "gd_stg")
check("Connect and test connects and writes a test table",
      flow_of(at)["stg"] and flow_of(at)["stg"]["schema"] == "stg_bankdemo" and "A table was created" in texts(at), texts(at))
check("the staging password is nowhere on the page", "secret-2" not in texts(at))
at = press(at, "gd_continue_2")
check("Continue opens step 3", at.radio[0].value == "3 What", texts(at))

# 3. what
check("nothing is picked yet and the page says so", "Tick the tables" in texts(at) and not flow_of(at)["sel"].picks)
box(at, "Select all 7").set_value(True)
at.run()
check("'Select all' picks every shown table", len(flow_of(at)["sel"].picks) == 7, str(flow_of(at)["sel"].picks))
box(at, "Select all 7").set_value(False)
at.run()
check("and unticking it picks none", not flow_of(at)["sel"].picks)
at.multiselect[0].set_value(["core"])
at.run()
check("the schema list narrows the table list to the 4 tables of the schema core", len(at.dataframe) >= 1 and "Select all 4" in
      " ".join(c.label for c in at.checkbox), [c.label for c in at.checkbox])
box(at, "Select all 4").set_value(True)
at.run()
check("the four tables of core are picked", sorted(flow_of(at)["sel"].picks)
      == ["core.account", "core.customer", "core.loan", "core.transaction"], str(flow_of(at)["sel"].picks))
names = [t.full_name for t in flow_of(at)["meta"].tables if t.schema == "core"]
key = grid_key("gd_tables", flow_of(at)["version"], names)
# untick core.loan (row order is the scan order of the shown tables)
row = names.index("core.loan")
at = tick(at, key, {row: {"copy": False}})
check("a table is unticked in the grid itself", "core.loan" not in flow_of(at)["sel"].picks
      and len(flow_of(at)["sel"].picks) == 3, str(flow_of(at)["sel"].picks))

# the columns of a table
at.selectbox[[s.key for s in at.selectbox].index("gd_focus")].select("core.customer")
at.run()
check("the page offers to hide the columns that look sensitive in one tick",
      any(c.label.startswith("Hide the 3 columns that look sensitive") for c in at.checkbox), [c.label for c in at.checkbox])
box(at, "Hide the 3 columns").set_value(True)
at.run()
pick = flow_of(at)["sel"].picks["core.customer"]
check("one tick hides them: a fingerprint, a shape", pick.hide == {"national_id": "hash", "email": "shape", "phone": "shape"}, str(pick.hide))
cols = [c.name for c in flow_of(at)["meta"].table("core.customer").columns]
key = f"gd_cols_core.customer_{flow_of(at)['version']}"
at = tick(at, key, {cols.index("phone"): {"copy": False}, cols.index("customer_id"): {"copy": False}})
pick = flow_of(at)["sel"].picks["core.customer"]
table = flow_of(at)["meta"].table("core.customer")
check("a column is left out in the grid; the key column is copied anyway; a left-out column is no longer hidden",
      "phone" not in pick.chosen(table) and "customer_id" in pick.chosen(table) and "phone" not in pick.hide, str(pick))
at = tick(at, key, {cols.index("full_name"): {"hide": "redact"}})
pick = flow_of(at)["sel"].picks["core.customer"]
check("a column is hidden by choosing how in the grid", pick.hide.get("full_name") == "redact", str(pick.hide))
check("nothing was copied by all this, and Continue is not offered",
      not flow_of(at)["staged"] and not [b for b in at.button if b.key == "gd_continue_3"])
check("the plan is shown before anything is copied: 3 tables", "3 tables," in texts(at) and "will be copied into stg_bankdemo" in texts(at), texts(at))

# only some rows: the filter is built from a column, a condition and a value
v = lambda: flow_of(at)["version"]
branch = lambda: widget(at.selectbox, f"gd_fcol_core.customer_{v()}")
check("the filter builder offers the columns of the table with their types and no free text",
      "branch_id  (integer)" in [o for o in branch().options] and not [t for t in at.text_input if t.key.startswith("gd_where_")],
      [o for o in branch().options])
branch().select("branch_id")
at.run()
check("the conditions fit the type: a number offers 'is between', not 'contains'",
      "is between" in widget(at.selectbox, f"gd_fop_core.customer_branch_id_{v()}").options
      and "contains" not in widget(at.selectbox, f"gd_fop_core.customer_branch_id_{v()}").options)
widget(at.selectbox, f"gd_fop_core.customer_branch_id_{v()}").select("equals")
at.run()
widget(at.text_input, f"gd_fval_core.customer_branch_id_equals_0_{v()}").set_value("not a number")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
check("a value that does not fit the type is refused and no filter is added",
      "is not a number" in texts(at) and not flow_of(at)["sel"].picks["core.customer"].filters, texts(at))
widget(at.text_input, f"gd_fval_core.customer_branch_id_equals_0_{v()}").set_value("1")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
pick = flow_of(at)["sel"].picks["core.customer"]
in_branch = count(SOURCE, "SELECT COUNT(*) FROM core.customer WHERE branch_id = 1")
check("Add filter adds it, shows it in words, and builds the condition the copy uses",
      [f["op"] for f in pick.filters] == ["equals"] and pick.where == "branch_id = 1"
      and "branch_id equals 1" in texts(at) and in_branch > 0, (pick, texts(at)))
check("the plan counts only the rows that match", [p.rows for p in flow_of(at)["plans"]["rows"] if p.table == "core.customer"] == [in_branch],
      [(p.table, p.rows) for p in flow_of(at)["plans"]["rows"]])
widget(at.selectbox, f"gd_fcol_core.customer_{v()}").select("full_name")
at.run()
widget(at.selectbox, f"gd_fop_core.customer_full_name_{v()}").select("contains")
at.run()
widget(at.text_input, f"gd_fval_core.customer_full_name_contains_1_{v()}").set_value("x; drop table y")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
check("a value that tries to add SQL is refused when it is added",
      "semicolon" in texts(at) and len(flow_of(at)["sel"].picks["core.customer"].filters) == 1, texts(at))
widget(at.text_input, f"gd_fval_core.customer_full_name_contains_1_{v()}").set_value("a:b'c")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
pick = flow_of(at)["sel"].picks["core.customer"]
check("a second filter is joined with AND, and quotes and colons in the value are escaped",
      len(pick.filters) == 2 and pick.where == "branch_id = 1 AND full_name LIKE '%a\\:b''c%' ESCAPE '!'", pick.where)
at = press(at, f"gd_fdel_core.customer_0_{v()}")
pick = flow_of(at)["sel"].picks["core.customer"]
check("Remove takes a filter away and the condition follows",
      [f["column"] for f in pick.filters] == ["full_name"] and pick.where.startswith("full_name LIKE"), pick.where)
at = press(at, f"gd_fdel_core.customer_0_{v()}")
check("with no filter left every row is copied again", not pick.filters and flow_of(at)["sel"].picks["core.customer"].where == "")
widget(at.toggle, f"gd_adv_core.customer_{v()}").set_value(True)
at.run()
widget(at.text_input, f"gd_where_core.customer_{v()}").set_value("status = 'ACTIVE'; drop table x")
at.run()
check("the advanced way (typing the condition) still refuses what is not one plain condition",
      "semicolon" in texts(at) and not [b for b in at.button if b.key == "gd_copy"], texts(at))
widget(at.text_input, f"gd_where_core.customer_{v()}").set_value("")
at.run()
widget(at.toggle, f"gd_adv_core.customer_{v()}").set_value(False)
at.run()

# copy
at = press(at, "gd_copy")
check("the copy is made and checked against the source",
      sorted(flow_of(at)["staged"]) == ["core.account", "core.customer", "core.transaction"]
      and "3 tables are in" in texts(at) and count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_transaction") == 20000, texts(at))
check("the hidden columns are hidden in staging, and the left-out column is not there",
      count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_customer WHERE national_id NOT LIKE 'h:%'") == 0
      and count(STAGING, "SELECT COUNT(*) FROM pragma_table_info('core_customer', 'stg_bankdemo') WHERE name = 'phone'") == 0)
check("Continue to the checks is offered", [b for b in at.button if b.key == "gd_continue_3"])

# changing the choice after the copy makes the copy old
at = tick(at, key, {cols.index("email"): {"copy": False}})
check("a change after the copy throws the copy away: Continue goes, the copy button is back, nothing downstream is kept",
      "Copy to staging" in [b.label for b in at.button] and not flow_of(at)["staged"]
      and not [b for b in at.button if b.key == "gd_continue_3"], texts(at))
at = press(at, "gd_copy")
check("copying again makes it current", [b for b in at.button if b.key == "gd_continue_3"]
      and count(STAGING, "SELECT COUNT(*) FROM pragma_table_info('core_customer', 'stg_bankdemo') WHERE name = 'email'") == 0, texts(at))
# a filter made on the page really narrows the copy
widget(at.selectbox, f"gd_fcol_core.customer_{v()}").select("branch_id")
at.run()
widget(at.selectbox, f"gd_fop_core.customer_branch_id_{v()}").select("equals")
at.run()
widget(at.text_input, f"gd_fval_core.customer_branch_id_equals_{st_seq(at)}_{v()}").set_value("1")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
check("a new filter makes the copy old", "Copy again" in [b.label for b in at.button] or "Copy to staging" in [b.label for b in at.button])
at = press(at, "gd_copy")
check("the copy holds only the rows that match the filter",
      count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_customer") == in_branch
      and count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_customer WHERE branch_id <> 1") == 0, texts(at))
at = press(at, f"gd_fdel_core.customer_0_{v()}")
at = press(at, "gd_copy")
check("without the filter the copy holds every row again",
      count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_customer") == count(SOURCE, "SELECT COUNT(*) FROM core.customer"))
at = press(at, "gd_continue_3")
check("Continue opens step 4, which suggests the checks by itself", at.radio[0].value == "4 Checks" and "Which checks should run" in texts(at), texts(at))

# a database that cannot be reached is explained
at = AppTest.from_function(drive, default_timeout=240).run()
for key, value in (("host", "nowhere"), ("db", "x"), ("user", "u"), ("password", "p")):
    widget(at.text_input, f"fl_src_{key}_postgresql").set_value(value)
at.run()
at = press(at, "gd_scan")
check("a database that cannot be reached is explained and nothing is scanned",
      "Cannot reach the server." in texts(at) and flow_of(at)["meta"] is None, texts(at))

failed = [label for label, ok in results if not ok]
for label, ok in results:
    print(("ok   " if ok else "FAIL ") + label)
print(f"\n{len(results) - len(failed)} of {len(results)} checks passed")
raise SystemExit(1 if failed else 0)
