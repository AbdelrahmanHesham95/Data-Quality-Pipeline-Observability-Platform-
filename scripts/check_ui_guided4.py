"""Self-test of step 7 of the new guided page: what this run did. The page runs the way a browser would run it, against the
SQLite copy of BankDemo and empty SQLite databases for staging and the warehouse, so it needs no database server and no
browser. The run goes all the way: copy, checks, one fix, the move, and then the results.

Usage: python -m scripts.check_ui_guided4
"""
import logging
import os
import tempfile
import warnings

logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event
from streamlit.testing.v1 import AppTest

from src.checks.runner import CheckResult
from src.checks.sample_db import make_minibank
from src.flow.guided_results import earlier_moves, headline, move_trend, moved_rows, table_quality
from src.staging.mover import MoveOptions
from src.ui import guided_move, page_guided
from src.warehouse import targets
from src.warehouse.loader import TableResult

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)
for name in ("MSSQL_READER_USER", "PG_READER_USER", "ORACLE_READER_USER"):
    os.environ[name] = ""
results = []
FILES = tempfile.TemporaryDirectory()


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    if not ok and len(str(detail)):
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
ENGINES = {"src": SOURCE, "stg": STAGING}
page_guided.connect = lambda c: (ENGINES[c.host], "") if c.host in ENGINES else (None, "Cannot reach the server.")
guided_move.connect = page_guided.connect


def drive():
    from src.ui import page_guided as page
    page.render()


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


def frames(at):
    return [d.value for d in at.dataframe]


# ---- the rules, on their own -------------------------------------------------------------------------------------
def result(check_id, table, status, failed=0, severity="error"):
    return CheckResult(check_id, "range", table, ["balance"], severity, check_id, status, total_rows=10, failed_rows=failed)


staged = {"core.account": "stg_bank.core_account", "core.loan": "stg_bank.core_loan"}
first = [result("a", "stg_bank.core_account", "fail", 3), result("b", "stg_bank.core_account", "pass"),
         result("c", "stg_bank.core_loan", "pass")]
now = [result("a", "stg_bank.core_account", "pass"), result("b", "stg_bank.core_account", "pass"),
       result("c", "stg_bank.core_loan", "pass")]
quality = {q["table"]: q for q in table_quality(first, now, staged)}
check("the score of a table is given before and after the fixes, under the name of the source table",
      set(quality) == {"core.account", "core.loan"} and quality["core.account"]["score before"] == 50.0
      and quality["core.account"]["score now"] == 100.0 and quality["core.account"]["change"] == 50.0
      and quality["core.account"]["checks failed before"] == 1 and quality["core.account"]["checks failed now"] == 0, quality)
check("without a first run, before and now are the same",
      all(q["change"] == 0.0 for q in table_quality(None, now, staged)))
options = MoveOptions(table_names={"core.account": "customer_accounts"})
moved = [TableResult("core.account", "curated.customer_accounts", "loaded", 10, 8, 0, 2, 8, True),
         TableResult("core.loan", "", "failed", 5, 0, 0, 0, None, False, message="too many rejected")]
rows = {r["table"]: r for r in moved_rows(moved, options)}
check("what moved is told for each table, with the share rejected and the name in the warehouse",
      rows["core.account"]["goes to"] == "curated.customer_accounts" and rows["core.account"]["rejected %"] == 20.0
      and rows["core.account"]["verified"] == "yes" and rows["core.loan"]["goes to"] == "clean.core_loan"
      and rows["core.loan"]["verified"] == "-" and rows["core.loan"]["note"] == "too many rejected", rows)
top = headline(first, now, moved, staged)
check("the four numbers at the top add up", top["tables moved"] == 1 and top["tables"] == 2 and top["rows moved"] == 8
      and top["rows rejected"] == 2 and top["score before"] < top["score now"] and top["change"] > 0, top)
check("a warehouse without a load log has no earlier moves, and that is not an error",
      earlier_moves(create_engine("sqlite://"), MoveOptions()) == [])
check("the trend numbers the moves from the oldest",
      [t["move"] for t in move_trend([{"when": 2, "rows moved": 1, "rows rejected": 0, "rejected %": 0.0},
                                      {"when": 1, "rows moved": 2, "rows rejected": 1, "rejected %": 33.3}])] == [1, 2])

# ---- the whole run -----------------------------------------------------------------------------------------------
at = AppTest.from_function(drive, default_timeout=240).run()
at.session_state["gd_step"] = "7 Results"
at.run()
check("step 7 asks for the move first when nothing was moved", not at.exception and "Move the data first" in texts(at), texts(at))
at.session_state["gd_step"] = "1 Scan"
at.run()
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
at.session_state["gd_step"] = "4 Checks"
at.run()
at = add_check(at, "range", "core.account", "balance", {"fl_add_range_min": "0"})
range_id = flow_of(at)["manual"][0].id
at = press(at, "gd_run")
failed_before = [r.check_id for r in flow_of(at)["check_run"]["results"] if r.status == "fail"]
check("the checks run and the range check fails", range_id in failed_before, failed_before)
at = press(at, "gd_continue_4")
widget(at.selectbox, f"gd_fix_{range_id}").select("clamp")
for other in [s for s in at.selectbox if s.key and s.key.startswith("gd_fix_") and s.key != f"gd_fix_{range_id}"]:
    other.select("")
at.run()
at = press(at, "gd_fix_apply")
at = press(at, "gd_continue_5")
at = press(at, "gd_move")
check("the data is moved", flow_of(at)["move_done"] and all(r.verified for r in flow_of(at)["move_done"]["results"]), texts(at))
at = press(at, "gd_continue_6")

# ---- 7. results --------------------------------------------------------------------------------------------------
check("step 7 opens and nothing breaks", at.radio[0].value == "7 Results" and not at.exception
      and "What this run did" in texts(at), texts(at))
metrics = {m.label: m for m in at.metric}
done = flow_of(at)["move_done"]
check("the four numbers are on the page", set(metrics) == {"Tables moved", "Rows moved", "Rows rejected", "Quality score"}
      and metrics["Tables moved"].value == "4 of 4" and metrics["Rows moved"].value == f"{sum(r.loaded_rows for r in done['results']):,}",
      {k: v.value for k, v in metrics.items()})
check("the score went up by the fix, and the page says so", metrics["Quality score"].delta and metrics["Quality score"].delta.startswith("+"),
      metrics["Quality score"].delta)
check("the proof of the warehouse is told in one line", "proof checks passed" in texts(at), texts(at))
check("there are four tabs", [t.label for t in at.tabs] == ["Quality of each table", "What failed, what was fixed", "What moved",
                                                          "Earlier moves"], [t.label for t in at.tabs])
tables = frames(at)
quality = next(f for f in tables if "score before" in f.columns)
account = quality[quality["table"] == "core.account"].iloc[0]
check("the table that was fixed shows a better score now", account["score now"] > account["score before"]
      and account["checks failed now"] < account["checks failed before"], quality)
check("a chart of the scores is drawn", len(at.get("vega_lite_chart")) == 1)
outcome = next(f for f in tables if "failed rows before" in f.columns)
check("what failed is told with what became of it", "fixed" in set(outcome["result"]), outcome)
moved_table = next(f for f in tables if "rows moved" in f.columns and "goes to" in f.columns)
check("what moved shows the new place of every table", set(moved_table["goes to"]) == {
    "curated.core_account", "curated.core_customer", "curated.core_loan", "curated.core_transaction"}, moved_table)
earlier = next(f for f in tables if "rejected %" in f.columns and "goes to" not in f.columns)
check("the move just made is the first earlier move", len(earlier) == 1 and earlier.iloc[0]["tables"] == 4, earlier)
check("the only button of the page is the download", [b.key for b in at.button if b.key and b.key.startswith("gd_")] == [], [b.key for b in at.button])

# a second move makes a second line and a trend
at.session_state["gd_step"] = "6 Move"
at.run()
at = press(at, "gd_move")
at.session_state["gd_step"] = "7 Results"
at.run()
earlier = next(f for f in frames(at) if "rejected %" in f.columns and "goes to" not in f.columns)
check("a second move adds a line, and a chart of the trend appears", len(earlier) == 2 and len(at.get("vega_lite_chart")) == 2, earlier)
check("the source is untouched", SOURCE.connect().exec_driver_sql("SELECT COUNT(*) FROM core.account WHERE balance < 0").scalar() > 0)

failed = [label for label, ok in results if not ok]
for label, ok in results:
    print(("ok   " if ok else "FAIL ") + label)
print(f"\n{len(results) - len(failed)} of {len(results)} checks passed")
raise SystemExit(1 if failed else 0)
