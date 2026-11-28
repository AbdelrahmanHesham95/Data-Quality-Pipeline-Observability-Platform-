"""Self-test for page 8 (Warehouse). The page runs the way a browser would run it, against the SQLite copy of
BankDemo and an empty SQLite warehouse, so it needs no database server and no browser.

Usage: python -m scripts.check_ui_warehouse
"""
import logging
import os

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from src.checks.definition import load_checks
from src.checks.sample_db import make_minibank
from src.checks.suggest import suggest_checks
from src.inspector.scan import scan
from src.warehouse import targets
from src.warehouse.sample_target import make_warehouse

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)                   # the test must not depend on the machine it runs on
results = []


def check(label, ok):
    results.append((label, bool(ok)))


def drive():
    import streamlit as st
    from src.ui.pages import PAGES
    PAGES["warehouse"][1]()


def fresh(**state):
    at = AppTest.from_function(drive, default_timeout=180)
    for key, value in state.items():
        at.session_state[key] = value
    return at.run()


def texts(at):
    parts = [e.value for e in at.markdown] + [e.value for e in at.error] + [e.value for e in at.success] \
        + [e.value for e in at.info] + [e.value for e in at.warning] + [e.value for e in at.caption] \
        + [e.value for e in at.title] + [e.value for e in at.subheader]
    return " | ".join(str(p) for p in parts)


def metric(at, label):
    found = [m for m in at.metric if m.label == label]
    return found[0] if found else None


def box(items, label):
    found = [w for w in items if w.label == label or getattr(w, "key", None) == label]
    assert found, f"no widget called '{label}' (found: {[w.label for w in items]})"
    return found[0]


def count(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


source = make_minibank()
meta = scan(source, "minibank")
suggestions = suggest_checks(meta)
base = dict(engine=source, meta=meta, label="minibank", suggestions=suggestions, ticked={}, manual=[])

# ---- before anything is ready
at = fresh()
check("without a scan the page sends you to page 1", not at.exception and "Connect to a database first" in texts(at))
at = fresh(engine=source, meta=meta, label="minibank")
check("without chosen checks the page sends you to page 2", not at.exception and "Choose checks first" in texts(at))

# ---- the page with a scan and checks
at = fresh(**base)
check("the page opens and says how many of the selected checks look at single rows",
      not at.exception and "of the" in texts(at) and "selected checks" in texts(at))
radio = box(at.radio, "wh_choice")
check("the targets offered are the local warehouse, Azure SQL and 'type the details'",
      list(radio.options)[:2] == ["Local warehouse (PostgreSQL in Docker)  (settings missing)",
                                  "Azure SQL Database (cloud)  (settings missing)"] and len(radio.options) == 3)
check("a target whose settings are missing is explained, and its Connect button is off",
      "DWH_HOST" in texts(at) and box(at.button, "wh_connect_env").disabled)
check("nothing can move yet: the preview button exists and the move button is off",
      box(at.button, "wh_preview") and box(at.button, "wh_move").disabled and "Connect to a warehouse" in texts(at))
check("by default the tables with checks are chosen, and the severities error and warning",
      len(box(at.multiselect, "wh_tables").value) >= 1 and box(at.multiselect, "wh_severities").value == ["error", "warning"])
check("a local warehouse hides nothing by default; 'rejected rows' and 'cascade' are on",
      not box(at.checkbox, "wh_hide_local").value and box(at.checkbox, "wh_cascade").value and box(at.checkbox, "wh_rejects").value)

# ---- typing a target that does not answer
at = box(at.radio, "wh_choice").set_value("typed").run()
check("'type the details' shows the form with a password box (the first type offered is Azure SQL Database)",
      not at.exception and box(at.text_input, "wh_password").proto.type == 1
      and box(at.selectbox, "wh_type").value == "Azure SQL Database" and box(at.number_input, "wh_port_azure").value == 1433)
at = box(at.selectbox, "wh_type").select("PostgreSQL").run()
check("choosing PostgreSQL changes the default port to 5432", box(at.number_input, "wh_port_postgresql").value == 5432)
box(at.text_input, "wh_host").set_value("localhost")
box(at.number_input, "wh_port_postgresql").set_value(1)
box(at.text_input, "wh_db").set_value("dwh")
box(at.text_input, "wh_user").set_value("someone")
box(at.text_input, "wh_password").set_value("Sup3r#Secret")
at = box(at.button, "wh_connect_typed").click().run()
check("a server that does not answer gives a plain message and keeps no target",
      not at.exception and "Cannot reach the server" in texts(at) and at.session_state["wh_target"] is None)
check("the password typed on the page is nowhere on the screen", "Sup3r#Secret" not in texts(at))

# ---- preview, then move, with a warehouse that is already connected
warehouse = make_warehouse()
local = targets.Target("local", "Local warehouse: test@sqlite", warehouse, cloud=False, dialect="sqlite")
at = fresh(**base, wh_target=local)
check("a connected warehouse is shown", "Connected: Local warehouse: test@sqlite" in texts(at))
check("the move button is still off before a preview, and says why",
      box(at.button, "wh_move").disabled and "Make a preview" in texts(at))
at = box(at.button, "wh_preview").click().run()
plan = at.session_state["wh_plan"]["plans"]
movable = [p for p in plan if p.movable]
check("the preview shows the tables, and counts clean and rejected rows that add up",
      not at.exception and metric(at, "Tables that will move").value == str(len(movable))
      and metric(at, "Clean rows").value == f"{sum(p.clean for p in movable):,}"
      and metric(at, "Rejected rows").value == f"{sum(p.rejected for p in movable):,}")
check("the preview wrote nothing to the warehouse", count(warehouse, "SELECT COUNT(*) FROM clean.sqlite_master") == 0)
check("the move button is on after the preview", not box(at.button, "wh_move").disabled)
frame = at.dataframe[0].value
check("the preview table has one line per table with rows, clean, rejected and a note",
      {"table", "rows", "clean", "rejected", "rejected %", "note"} <= set(frame.columns) and len(frame) == len(plan))

at = box(at.radio, "wh_mode").set_value("add").run()
check("changing an option makes the preview out of date, and the move button goes off again",
      "You changed something" in texts(at) and box(at.button, "wh_move").disabled)
at = box(at.radio, "wh_mode").set_value("replace").run()
check("changing it back makes the preview current again", not box(at.button, "wh_move").disabled)

at = box(at.button, "wh_move").click().run()
result = at.session_state["wh_result"]
loaded = [r for r in result["results"] if r.status == "loaded"]
check("the move wrote the tables and every one was verified",
      not at.exception and loaded and all(r.verified for r in loaded) and metric(at, "Tables moved").value == str(len(loaded)))
check("the warehouse holds exactly the clean rows the preview promised",
      all(count(warehouse, f"SELECT COUNT(*) FROM clean.{p.table.replace('.', '_')}") == p.clean for p in movable))
check("the rejected rows are in the reject tables",
      sum(count(warehouse, f"SELECT COUNT(*) FROM reject.{p.table.replace('.', '_')}") for p in movable)
      == sum(p.rejected for p in movable))
check("the page says the same checks were run on the warehouse with 0 failing rows",
      "0 failing rows" in texts(at) and not at.error)
check("the page says where to look", "load_log" in texts(at) and "reject_reason" in texts(at))
check("the log table has one line per table", count(warehouse, "SELECT COUNT(*) FROM dq_load.load_log") == len(result["results"]))

# ---- a cloud target hides sensitive values by default
cloud = targets.Target("typed", "Azure SQL Database: loader@example.database.windows.net:1433/dwh",
                       make_warehouse(), cloud=True, dialect="mssql")
at = fresh(**base, wh_target=cloud)
check("a cloud warehouse gets a warning and 'hide sensitive values' is on by default",
      "in the cloud" in texts(at) and box(at.checkbox, "wh_hide_cloud").value)

# ---- a new connection forgets the plan
from src.ui import state as ui_state                                         # noqa: E402
check("a new connection forgets the preview and the result (they belong to the old source)",
      {"wh_plan", "wh_result"} <= set(ui_state.WORK_KEYS))

failed = [label for label, ok in results if not ok]
for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results) - len(failed)} of {len(results)} passed")
raise SystemExit(1 if failed else 0)
