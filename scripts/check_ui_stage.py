"""Self-test for page 10 (Stage, check and move). The page runs the way a browser would run it, against the SQLite copy
of BankDemo and an empty SQLite database for staging, so it needs no database server and no browser.

Usage: python -m scripts.check_ui_stage
"""
import logging
import os
import re
import tempfile
import warnings

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event, text
from streamlit.testing.v1 import AppTest

from src.checks.definition import load_checks
from src.checks.sample_db import make_minibank
from src.inspector.scan import scan
from src.warehouse import targets

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)                   # the test must not depend on the machine it runs on
results = []
FILES = tempfile.TemporaryDirectory()


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    if not ok and detail:
        print("       " + detail[:400])


def drive():
    from src.ui.pages import PAGES
    PAGES["stage"][1]()


def fresh(**state):
    at = AppTest.from_function(drive, default_timeout=240)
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
    return found[0].value if found else None


def box(items, key):
    found = [w for w in items if getattr(w, "key", None) == key or w.label == key]
    assert found, f"no widget '{key}' (found: {[getattr(w, 'key', w.label) for w in items]})"
    return found[0]


def count(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


def shared():
    engine = create_engine(f"sqlite:///{FILES.name}/stage.db")

    @event.listens_for(engine, "connect")
    def attach(dbapi_connection, _):
        for schema in ("stg", "curated", "curated_reject", "dq_load"):
            dbapi_connection.execute(f"ATTACH DATABASE '{FILES.name}/{schema}.db' AS {schema}")

    return engine


source = make_minibank()
writes = []


@event.listens_for(source, "before_cursor_execute")
def spy(conn, cursor, statement, params, context, executemany):
    if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|REPLACE)", statement, re.I):
        writes.append(statement[:60])


meta = scan(source, "minibank")
checks = load_checks("src/checks/packs/bankdemo.yml")
base = dict(engine=source, meta=meta, label="minibank", suggestions=[], ticked={}, manual=checks)

# ---- before anything is ready
at = fresh()
check("without a scan the page sends you to page 1", not at.exception and "Connect to a database first" in texts(at))
at = fresh(engine=source, meta=meta, label="minibank", suggestions=[], ticked={}, manual=[])
check("without chosen checks the page sends you to page 2", not at.exception and "No check is selected" in texts(at))
at = fresh(engine=source, meta=meta, label="minibank")
check("without any choice of checks the page sends you to page 2", not at.exception and "Choose checks first" in texts(at))

# ---- the page, without a database for staging
at = fresh(**base)
check("the page opens, names the four steps and says the data is copied first",
      not at.exception and "first" in texts(at) and all(n in texts(at) for n in ("1. Where", "2. Copy", "3. Check", "4. Move")))
check("nothing can be copied before a database is connected: the preview is on, the copy button is not shown yet",
      not box(at.button, "st_preview").disabled and "Nothing is written by the preview" in texts(at))
check("the tables with checks are chosen by default (customer, account, transaction, loan, currency)",
      set(box(at.multiselect, "st_tables").value) == {"core.customer", "core.account", "core.transaction", "core.loan",
                                                      "ref.currency"})
check("steps 3 and 4 wait for the copy", "Nothing is staged yet" in texts(at))

# ---- the copy
staging = shared()
here = targets.Target("local", "Local warehouse: test@sqlite", staging, cloud=False, dialect="sqlite")
at = fresh(**base, wh_target=here)
check("a connected database is shown, with the warning that staging holds real values",
      "Connected: Local warehouse: test@sqlite" in texts(at) and "real values" in texts(at))
at = box(at.button, "st_preview").click().run()
plan = at.session_state["stg_plan"]["plans"]
check("the preview counts the tables and the rows (5 tables, 25,804 rows) and writes nothing",
      not at.exception and metric(at, "Tables to copy") == "5" and metric(at, "Rows") == "25,804"
      and count(staging, "SELECT COUNT(*) FROM stg.sqlite_master") == 0, str(metric(at, "Rows")))
check("the copy button is on after the preview", not box(at.button, "st_copy").disabled)
at = box(at.multiselect, "st_tables").set_value(["core.customer"]).run()
check("changing the tables makes the preview out of date and the copy button goes off",
      "You changed the tables" in texts(at) and box(at.button, "st_copy").disabled)
at = box(at.multiselect, "st_tables").set_value(sorted(plan_t.table for plan_t in plan)).run()
check("changing them back makes the preview current again", not box(at.button, "st_copy").disabled)
at = box(at.button, "st_copy").click().run()
check("the copy puts every table in staging and says so (5 tables, 25,804 rows)",
      not at.exception and metric(at, "Tables copied") == "5" and metric(at, "Rows in staging") == "25,804"
      and "5 tables are in staging" in texts(at) and count(staging, "SELECT COUNT(*) FROM stg.core_customer") == 2000,
      texts(at)[-300:])
check("the copy holds the bad rows too", count(staging, "SELECT COUNT(*) FROM stg.core_customer WHERE email IS NULL") == 40)
check("the source was only read", not writes, str(writes[:3]))

# ---- the checks
check("the staged tables are listed in step 3, and step 4 waits for the checks",
      "5 tables are staged" in texts(at) and "Run the checks on the staging copy first" in texts(at))
at = box(at.button, "st_check").click().run()
check("the checks run on the staging copy: 17 checks, 15 fail, 2 pass",
      not at.exception and metric(at, "Checks run") == "17" and metric(at, "Fail") == "15" and metric(at, "Pass") == "2",
      f"{metric(at, 'Checks run')} {metric(at, 'Fail')} {metric(at, 'Pass')}")
frames = [d.value for d in at.dataframe]
check("the result table names every check with its failing rows (null_channel 206)",
      any("check" in f.columns and "failing rows" in f.columns and
          int(f[f["check"] == "null_channel"]["failing rows"].iloc[0]) == 206 for f in frames if "check" in f.columns))

# ---- the move: clean rows
check("step 4 now offers the scope, the transformations and the options",
      box(at.radio, "mv_scope").value == "clean" and box(at.radio, "mv_tx").value == "none"
      and box(at.multiselect, "mv_severities").value == ["error", "warning"])
check("the move waits for its preview", "Nothing is written by the preview" in texts(at))
at = box(at.button, "mv_preview").click().run()
check("the preview of the move counts clean and rejected rows (25,182 clean, 622 rejected) and writes nothing",
      not at.exception and metric(at, "Tables that will move") == "5" and metric(at, "Rows that broke a check") == "622"
      and metric(at, "Clean rows") == f"{25804 - 622:,}" and count(staging, "SELECT COUNT(*) FROM curated.sqlite_master") == 0,
      f"{metric(at, 'Clean rows')} {metric(at, 'Rows that broke a check')}")
at = box(at.radio, "mv_scope").set_value("all").run()
check("changing the scope makes the preview out of date, and the move button goes off",
      "You changed something" in texts(at) and box(at.button, "mv_move").disabled)
at = box(at.radio, "mv_scope").set_value("clean").run()
at = box(at.button, "mv_move").click().run()
check("the move writes the clean rows: 1915 customers, 85 rejected, and the success line says 0 failing rows",
      not at.exception and metric(at, "Tables moved") == "5" and metric(at, "Rows rejected") == "622"
      and count(staging, "SELECT COUNT(*) FROM curated.core_customer") == 1915
      and count(staging, "SELECT COUNT(*) FROM curated_reject.core_customer") == 85
      and "0 failing rows" in texts(at), texts(at)[-300:])
check("the staging copy is still complete after the move", count(staging, "SELECT COUNT(*) FROM stg.core_customer") == 2000)

# ---- the move: all rows
at = box(at.radio, "mv_scope").set_value("all").run()
at = box(at.button, "mv_preview").click().run()
at = box(at.button, "mv_move").click().run()
check("scope all moves every row and marks the bad ones (2000 customers, 85 marked)",
      not at.exception and metric(at, "Rows marked") == "622" and "Every row of 5 tables moved" in texts(at)
      and count(staging, "SELECT COUNT(*) FROM curated.core_customer") == 2000
      and count(staging, "SELECT COUNT(*) FROM curated.core_customer WHERE dq_reject_reason IS NOT NULL") == 85, texts(at)[-300:])

# ---- transformations
at = box(at.radio, "mv_scope").set_value("clean").run()
at = box(at.radio, "mv_tx").set_value("example").run()
at = box(at.button, "mv_preview").click().run()
check("the example transformations are described in words for each table",
      not at.exception and any("What the transformations do" in e.label for e in at.expander)
      and "email: trim, lower, empty_to_null" in texts(at))
at = box(at.button, "mv_move").click().run()
check("the move with the example transformations works, adds the columns and still proves the checks it can",
      not at.exception and count(staging, "SELECT COUNT(*) FROM curated.core_customer WHERE source_system = 'BANKDEMO'") == 1915
      and "checks were not run on the moved data" in texts(at), texts(at)[-300:])

at = box(at.radio, "mv_tx").set_value("paste").run()
check("choosing 'paste' asks for the file, and the preview button waits for a valid one",
      "Write or paste the transformation file" in texts(at) and box(at.button, "mv_preview").disabled)
at = box(at.text_area, "mv_yaml").set_value("tables:\n  core.customer:\n    columns:\n      email: [shout]").run()
check("an unknown change is explained in words and nothing can move", "'shout' is not a known change" in texts(at)
      and box(at.button, "mv_preview").disabled)
at = box(at.text_area, "mv_yaml").set_value("tables: [oops").run()
check("text that is not YAML is explained", "not valid YAML" in texts(at))
at = box(at.text_area, "mv_yaml").set_value("tables:\n  core.customer:\n    columns:\n      phone: [abs]").run()
at = box(at.button, "mv_preview").click().run()
check("a change that does not fit the column is explained before the move",
      "abs works on number columns" in texts(at) and "will not be moved" in texts(at))
at = box(at.button, "mv_move").click().run()
by = {r.table: r for r in at.session_state["mv_result"]["results"]}
check("a bad transformation stops only its table: customers fail, the other four move",
      by["core.customer"].status == "failed" and all(by[t].status == "loaded" for t in by if t != "core.customer"))
check("the source was only read during the whole test", not writes, str(writes[:3]))

from src.ui.pages import PAGES                                                    # noqa: E402
check("the page is the tenth in the sidebar", list(PAGES)[9] == "stage" and PAGES["stage"][0] == "10. Stage and move")

failed = [label for label, ok in results if not ok]
for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results) - len(failed)} of {len(results)} passed")
raise SystemExit(1 if failed else 0)
