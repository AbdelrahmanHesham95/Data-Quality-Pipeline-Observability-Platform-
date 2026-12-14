"""Self-test of step 6 of the new guided page: the move into the warehouse, with names you choose for the tables and the
columns. The page runs the way a browser would run it, against the SQLite copy of BankDemo, an empty SQLite database for
staging (with the warehouse schemas in it) and a second one that plays "another database". It needs no database server
and no browser.

Usage: python -m scripts.check_ui_guided3
"""
import logging
import os
import tempfile
import warnings

logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event, inspect, text
from streamlit.testing.v1 import AppTest

from src.checks.sample_db import make_minibank
from src.flow.catalog import scan_catalog
from src.flow.guided import grid_key
from src.flow.guided_move import WHOLE, apply_naming, effective_names, naming_rows
from src.flow.job import Job
from src.staging.mover import MoveOptions, moved_name
from src.staging.transform import TableTransform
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
STAGING = shared("stg_bankdemo", "curated", "curated_reject", "dq_load")
WAREHOUSE = shared("curated", "curated_reject", "dq_load")
ENGINES = {"src": SOURCE, "stg": STAGING, "wh": WAREHOUSE}
page_guided.connect = lambda c: (ENGINES[c.host], "") if c.host in ENGINES else (None, "Cannot reach the server.")
from src.ui import guided_move  # noqa: E402
guided_move.connect = page_guided.connect


def drive():
    from src.ui import page_guided as page
    page.render()


def count(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


def columns_of(engine, schema, table):
    with engine.connect() as conn:
        return [r[1] for r in conn.execute(text(f"PRAGMA {schema}.table_info({table})"))]


def tables_of(engine, schema):
    with engine.connect() as conn:
        return {r[0] for r in conn.execute(text(f"SELECT name FROM {schema}.sqlite_master WHERE type='table'"))}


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
    at.session_state[key] = {"edited_rows": edits, "added_rows": [], "deleted_rows": []}
    return at.run()


def box(at, start):
    found = [c for c in at.checkbox if c.label.startswith(start)]
    assert found, f"no checkbox '{start}' (found: {[c.label for c in at.checkbox]})"
    return found[0]


def flow_of(at):
    return at.session_state["fl"]


def row_of(rows, table, column):
    return next(i for i, r in enumerate(rows) if r["table"] == table and r["column"] == column)


def names_key(at):
    flow = flow_of(at)
    rows = naming_rows(flow["small"], flow["staged"], flow["table_names"], flow["transforms"], flow.get("gd_name_tables"))
    return grid_key("gd_names", flow["version"], [r["id"] for r in rows]), rows


def plan_table(at):
    return next(d.value for d in at.dataframe if "goes to" in d.value.columns)


# ---- the rules, on their own -------------------------------------------------------------------------------------
meta = scan_catalog(SOURCE, "bank")
small = meta
staged = {"core.account": "stg_bankdemo.core_account", "core.customer": "stg_bankdemo.core_customer"}
names, transforms = {}, {}
rows = naming_rows(small, staged, names, transforms)
check("the list has a line for each table, then a line for each of its columns",
      [r["column"] for r in rows if r["table"] == "core.account"][0] == WHOLE and len(rows) == 2 + 8 + 7
      and rows[0]["new name"] == "core_account", rows[:2])
edit = [dict(r) for r in rows]
edit[row_of(rows, "core.account", WHOLE)]["new name"] = "customer_accounts"
edit[row_of(rows, "core.account", "balance")]["new name"] = "current_balance"
edit[row_of(rows, "core.account", "opened_on")]["move"] = False
edit[row_of(rows, "core.account", "account_id")]["move"] = False          # a key column: it still moves
check("a clean list of names is accepted", apply_naming(edit, small, staged, names, transforms) == [])
check("the table name is kept, and the usual one is not written down", names == {"core.account": "customer_accounts"}, names)
tt = transforms["core.account"]
check("the new column name and the left-out column go to the transformation, a key column cannot be left out",
      tt.rename == {"balance": "current_balance"} and tt.drop == ["opened_on"], (tt.rename, tt.drop))
check("the list shows what was chosen when it is made again", {r["column"]: r for r in naming_rows(small, staged, names, transforms)}[
    "balance"]["new name"] == "current_balance" and not {r["column"]: r for r in naming_rows(small, staged, names, transforms)}[
    "opened_on"]["move"])
edit = [dict(r) for r in naming_rows(small, staged, names, transforms)]
edit[row_of(edit, "core.account", WHOLE)]["new name"] = "core_account"
apply_naming(edit, small, staged, names, transforms)
check("going back to the usual name takes the table out of the list", names == {}, names)
bad = [dict(r) for r in rows]
bad[row_of(rows, "core.account", WHOLE)]["new name"] = "1 bad name"
bad[row_of(rows, "core.customer", WHOLE)]["new name"] = "same"
bad[row_of(rows, "core.account", "status")]["new name"] = "balance"
before = (dict(names), {k: (dict(v.rename), list(v.drop)) for k, v in transforms.items()})
problems = apply_naming(bad, small, staged, names, transforms)
check("a name that is not allowed is explained, and the table is left as it was",
      any("1 bad name" in p for p in problems) and any("two columns would be called balance" in p or "balance" in p for p in problems), problems)
two = [dict(r) for r in rows]
two[row_of(rows, "core.account", WHOLE)]["new name"] = "same"
two[row_of(rows, "core.customer", WHOLE)]["new name"] = "SAME"
check("two tables with one name are refused", any("both be called" in p for p in apply_naming(two, small, staged, {}, {})))
options = MoveOptions(table_names={"core.account": "customer_accounts"})
check("the options use the chosen name, and the usual one for the others",
      moved_name(options, "core.account") == "customer_accounts" and moved_name(options, "core.loan") == "core_loan")
check("the options refuse a bad or repeated name",
      MoveOptions(table_names={"core.account": "9x"}).problems() and MoveOptions(table_names={"a.b": "x", "c.d": "X"}).problems()
      and not options.problems())
check("a name changes the fingerprint of the options", options.signature() != MoveOptions().signature())
job = Job()
job.move = {**job.move, "tables": {"core.account": "customer_accounts"}}
check("the names are saved in the job file and read back", Job.from_yaml(job.to_yaml()).move_options().table_names
      == {"core.account": "customer_accounts"} and "customer_accounts" in job.to_yaml())
check("every table has a name when none is chosen", effective_names(staged, {}) == {"core.account": "core_account",
                                                                                      "core.customer": "core_customer"})

# ---- the way in: steps 1 to 4 ------------------------------------------------------------------------------------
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
at.session_state["gd_step"] = "6 Move"
at.run()
check("step 6 opens right after the copy, before the checks have been looked at", not at.exception
      and "Move the data into the warehouse" in texts(at), texts(at))
at.session_state["gd_step"] = "4 Checks"
at.run()
at.session_state["gd_step"] = "6 Move"
at.run()

# ---- 6. move -----------------------------------------------------------------------------------------------------
flow = flow_of(at)
check("step 6 opens without an error and the dry run is made by itself", not at.exception and flow["move_plan"] is not None
      and "What will happen" in texts(at), texts(at))
plan = plan_table(at)
check("the dry run says where every table goes", set(plan["goes to"]) == {"curated.core_account", "curated.core_customer",
                                                                          "curated.core_loan", "curated.core_transaction"}, plan)
check("the buttons of the step are the Move button and the job file, nothing else",
      sorted(b.key for b in at.button if b.key and not b.key.startswith(("fl_add", "gd_stg", "gd_wh"))) == ["gd_move"],
      [b.key for b in at.button])
check("there is no Continue button before the move", not [b for b in at.button if b.key == "gd_continue_6"])
key, rows = names_key(at)
at = tick(at, key, {row_of(rows, "core.account", WHOLE): {"new name": "customer_accounts"},
                    row_of(rows, "core.account", "balance"): {"new name": "current_balance"},
                    row_of(rows, "core.account", "opened_on"): {"move": False}})
flow = flow_of(at)
check("the names are kept in the flow", flow["table_names"] == {"core.account": "customer_accounts"}
      and flow["transforms"]["core.account"].rename == {"balance": "current_balance"}
      and flow["transforms"]["core.account"].drop == ["opened_on"], (flow["table_names"], flow["transforms"]))
check("the dry run shows the new name at once", "curated.customer_accounts" in set(plan_table(at)["goes to"]), plan_table(at))
before = count(SOURCE, "SELECT COUNT(*) FROM core.account")
at = press(at, "gd_move")
flow = flow_of(at)
done = flow["move_done"]
check("the data moves", done and all(r.status == "loaded" and r.verified for r in done["results"]), texts(at))
check("the table has the name that was chosen, and the usual name is not made",
      "customer_accounts" in tables_of(STAGING, "curated") and "core_account" not in tables_of(STAGING, "curated")
      and "core_customer" in tables_of(STAGING, "curated"), tables_of(STAGING, "curated"))
cols = columns_of(STAGING, "curated", "customer_accounts")
check("the column has the name that was chosen and the left-out column is not moved",
      "current_balance" in cols and "balance" not in cols and "opened_on" not in cols and "account_id" in cols, cols)
check("the rows are all there", count(STAGING, "SELECT COUNT(*) FROM curated.customer_accounts") + count(
    STAGING, "SELECT COUNT(*) FROM curated_reject.customer_accounts") == before)
check("the rejected rows are in a table with the chosen name too", "customer_accounts" in tables_of(STAGING, "curated_reject"))
check("the proof checks passed in the warehouse", not any(p["status"] == "fail" for p in done["proof"]), done["proof"])
check("the page says what was written under the new name", "customer_accounts" in " ".join(
    str(v) for d in at.dataframe for col in d.value.columns for v in d.value[col]), texts(at))
check("the Continue button appears after the move", [b for b in at.button if b.key == "gd_continue_6"])
check("the source is untouched", count(SOURCE, "SELECT COUNT(*) FROM core.account") == before
      and "opened_on" in columns_of(SOURCE, "core", "account"))

# a bad name is explained and nothing changes
key, rows = names_key(at)
at = tick(at, key, {row_of(rows, "core.loan", WHOLE): {"new name": "bad name!"}})
check("a bad table name is explained on the page and the old result stays", "bad name!" in texts(at)
      and flow_of(at)["move_done"] is not None and "core.loan" not in flow_of(at)["table_names"], texts(at))
at = tick(at, key, {row_of(rows, "core.loan", WHOLE): {"new name": "customer_accounts"}})
check("two tables with one name are explained on the page", "would both be called" in texts(at), texts(at))
# a good change throws the result away
at = tick(at, key, {row_of(rows, "core.loan", WHOLE): {"new name": "loans_2026"}})
check("a changed name takes the old result away and the dry run follows", flow_of(at)["move_done"] is None
      and "curated.loans_2026" in set(plan_table(at)["goes to"]), texts(at))
check("the Continue button goes with the result", not [b for b in at.button if b.key == "gd_continue_6"])

# ---- another database --------------------------------------------------------------------------------------------
widget(at.radio, "fl_wh_same").set_value(False)
at.run()
check("choosing another database asks for the login and waits for it",
      "Connect to the warehouse" in [b.label for b in at.button] and "Connect to the warehouse to go on" in texts(at)
      and not [b for b in at.button if b.key == "gd_move"], texts(at))
for key_, value in (("host", "wh"), ("db", "warehouse"), ("user", "loader"), ("password", "secret-3")):
    widget(at.text_input, f"fl_wh_{key_}_postgresql").set_value(value)
at.run()
at = press(at, "gd_wh_connect")
check("the warehouse connects and the dry run is made for it", flow_of(at)["wh"] and "Connected" in texts(at)
      and "What will happen" in texts(at), texts(at))
at = press(at, "gd_move")
done = flow_of(at)["move_done"]
check("the data lands in the other database, with the chosen names",
      done and all(r.status == "loaded" and r.verified for r in done["results"])
      and {"customer_accounts", "loans_2026", "core_customer", "core_transaction"} <= tables_of(WAREHOUSE, "curated"),
      (texts(at), tables_of(WAREHOUSE, "curated")))
check("the log of the move names the tables as they are called in the warehouse",
      count(WAREHOUSE, "SELECT COUNT(*) FROM dq_load.load_log WHERE target_table LIKE '%customer_accounts'") >= 1)
at = press(at, "gd_continue_6")
check("Continue opens step 7", at.radio[0].value == "7 Results", texts(at))

failed = [label for label, ok in results if not ok]
for label, ok in results:
    print(("ok   " if ok else "FAIL ") + label)
print(f"\n{len(results) - len(failed)} of {len(results)} checks passed")
raise SystemExit(1 if failed else 0)
