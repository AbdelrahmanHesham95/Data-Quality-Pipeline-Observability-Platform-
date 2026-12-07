"""Self-test of Phase 13: every kind of check from a form, your own SQL on the staging copy, choosing by kind.

The guided page runs the way a browser would run it, against the SQLite copy of BankDemo (the source) and an empty
SQLite database (staging), so it needs no database server and no browser.

Usage: python -m scripts.check_checks13
"""
import logging
import os
import tempfile
import warnings

logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event, text
from streamlit.testing.v1 import AppTest

from src.checks.definition import CheckDef
from src.checks.sample_db import make_minibank
from src.flow import check_forms, runner
from src.flow.check_forms import kind_summary, only_kinds, point_sql_at_staging, run_flow_checks, sql_tables, try_sql
from src.ui import page_flow
from src.ui.logic import CHECK_LABELS, selected_checks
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
    raise AssertionError(f"no widget '{key}'")


def metric(at, label):
    found = [m for m in at.metric if m.label == label]
    return found[0].value if found else None


SOURCE = make_minibank()
STAGING = shared("stg_bankdemo", "curated", "curated_reject", "dq_load")
ENGINES = {"src": SOURCE, "stg": STAGING}
page_flow.connect = lambda c: (ENGINES[c.host], "") if c.host in ENGINES else (None, "Cannot reach the server.")


def drive():
    from src.ui import page_flow as page
    page.render()


# ---- the engine of the SQL check -------------------------------------------------------------------------
STAGED = {"core.account": "stg_bankdemo.core_account", "core.customer": "stg_bankdemo.core_customer"}
check("the tables of a SQL check are the names written as {schema.table}",
      sql_tables("SELECT * FROM {core.account} a JOIN {Core.Customer} c ON 1=1 JOIN {core.account} b ON 1=1")
      == ["core.account", "Core.Customer"] and sql_tables("SELECT 1") == [])
pointed, why = point_sql_at_staging("SELECT * FROM {core.account} a JOIN {CORE.customer} c ON c.customer_id = a.customer_id", STAGED)
check("each {schema.table} becomes the name of its copy in staging, whatever the case",
      pointed == "SELECT * FROM stg_bankdemo.core_account a JOIN stg_bankdemo.core_customer c ON c.customer_id = a.customer_id", pointed)
check("a SQL check without {schema.table}, or with a table that was not copied, is explained",
      point_sql_at_staging("SELECT 1", STAGED)[0] is None and "{schema.table}" in point_sql_at_staging("SELECT 1", STAGED)[1]
      and point_sql_at_staging("SELECT * FROM {core.loan}", STAGED)[0] is None
      and "core.loan is not in the staging copy" in point_sql_at_staging("SELECT * FROM {core.loan}", STAGED)[1])

# ---- the page: up to step 5 ------------------------------------------------------------------------------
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
widget(at, f"fl_pick_tables_{at.session_state['fl']['version']}").set_value(
    ["core.customer", "core.account", "core.transaction", "core.loan", "ref.currency"])
at.run()
at.session_state["fl_step"] = "4 Stage"
at.run()
for key, value in (("host", "stg"), ("db", "dwh"), ("user", "loader"), ("password", "secret-2")):
    widget(at, f"fl_stg_{key}_postgresql").set_value(value)
at.run()
at = press(at, "fl_stg_connect")
at = press(at, "fl_preview")
at = press(at, "fl_copy")
check("the setup works: five tables are in staging", sorted(at.session_state["fl"]["staged"])
      == ["core.account", "core.customer", "core.loan", "core.transaction", "ref.currency"], texts(at))
flow = at.session_state["fl"]
staged = flow["staged"]

# ---- the SQL check on the staging copy -------------------------------------------------------------------
negative = count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_account WHERE balance < 0")
sql = "SELECT account_id, balance FROM {core.account} WHERE balance < 0"
found = try_sql(STAGING, sql, staged)
check("try_sql runs a SQL check on the copy and says how many bad rows it finds, with the first ones",
      found["ok"] and found["bad_rows"] == negative > 0 and found["columns"] == ["account_id", "balance"]
      and 0 < len(found["rows"]) <= 5, str(found))
check("try_sql explains a statement that cannot run: not a SELECT, two statements, a table that does not exist, a typo",
      all(not try_sql(STAGING, s, staged)["ok"] for s in (
          "DELETE FROM {core.account}", "SELECT 1 FROM {core.account}; SELECT 2", "SELECT * FROM {core.account} WHERE nope = 1",
          "SELEKT * FROM {core.account}", "SELECT * FROM {core.ghost}", "")), str(try_sql(STAGING, "SELECT * FROM {core.account} WHERE nope = 1", staged)))
check("the copy was not changed by testing", count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_account") == 3000)
mine = CheckDef(id="neg_balance", type="custom_sql", params={"sql": sql}, severity="error")
no_table = CheckDef(id="no_table", type="custom_sql", params={"sql": "SELECT 1"})
ran, left_out, used = run_flow_checks(STAGING, [mine, no_table], staged)
check("run_flow_checks runs a SQL check on the copy, and leaves out one that names no copied table",
      len(ran) == 1 and ran[0].check_id == "neg_balance" and ran[0].failed_rows == negative and ran[0].status == "fail"
      and [c for c, _ in left_out] == ["no_table"] and left_out[0][1].startswith("custom SQL"), str((ran, left_out)))
check("the job runner uses it", runner.run_flow_checks is check_forms.run_flow_checks)

# ---- choosing by kind -------------------------------------------------------------------------------------
at.session_state["fl_step"] = "5 Check"
at.run()
at = press(at, "fl_suggest")
flow = at.session_state["fl"]
summary = kind_summary(flow["suggestions"], flow["ticked"])
check("the kinds of check that are suggested are counted, all on at first",
      summary and sum(r["suggested"] for r in summary) == len(flow["suggestions"])
      and all(r["on"] == r["suggested"] for r in summary), str(summary))
widget(at, f"fl_kinds_{flow['version']}").set_value(["not_null"])
at.run()
at = press(at, "fl_kinds_apply")
flow = at.session_state["fl"]
on = {s.check.type for s in flow["suggestions"] if flow["ticked"].get(s.check.id, True)}
check("'Use only these kinds' turns on the chosen kind and turns every other kind off", on == {"not_null"},
      str(on))
at = press(at, "fl_tick_all")
check("'Tick every check' brings them all back", all(at.session_state["fl"]["ticked"].get(s.check.id, True)
                                                    for s in at.session_state["fl"]["suggestions"]))
flow = at.session_state["fl"]
check("only_kinds also works on its own and reports what changed",
      only_kinds(flow["suggestions"], dict(flow["ticked"]), list({s.check.type for s in flow["suggestions"]})) == 0)

# ---- every kind of check from the form ---------------------------------------------------------------------
def pick(at, kind, table=None, column=None, second=None, more=None, params=None):
    widget(at, "fl_add_kind").select(kind)
    at.run()
    if table:
        widget(at, "fl_add_table").select(table)
        at.run()
    if column:
        widget(at, f"fl_add_column_{table}").select(column)
        at.run()
    if second:
        widget(at, f"fl_add_second_{table}").select(second)
    if more:
        widget(at, f"fl_add_more_{table}").set_value(more)
    for key, value in (params or {}).items():
        field = widget(at, key)
        if isinstance(value, list) or not hasattr(field, "select"):
            field.set_value(value)
        else:
            field.select(value)
        at.run()
    return at


def add(at, kind, **kw):
    before = len(at.session_state["fl"]["manual"])
    at = pick(at, kind, **kw)
    at = press(at, "fl_add_check")
    manual = at.session_state["fl"]["manual"]
    ok = len(manual) == before + 1 and manual[-1].type == kind
    return at, ok, (manual[-1] if ok else texts(at))


cases = [
    ("not_null", dict(table="core.customer", column="full_name")),
    ("unique", dict(table="core.customer", column="national_id", more=["email"])),
    ("pattern", dict(table="core.customer", column="email", params={"fl_add_pattern_like": "%@%.%"})),
    ("allowed_values", dict(table="core.account", column="status", params={"fl_add_allowed_values_values": "ACTIVE, DORMANT, CLOSED"})),
    ("forbidden_values", dict(table="core.account", column="account_type", params={"fl_add_forbidden_values_values": "TEST, DEMO"})),
    ("range", dict(table="core.account", column="balance", params={"fl_add_range_min": "-1000000", "fl_add_range_max": "1000000"})),
    ("referential", dict(table="core.account", column="customer_id",
                         params={"fl_add_referential_ref_table": "core.customer", "fl_add_referential_ref_column_core.customer": "customer_id"})),
    ("column_compare", dict(table="core.loan", column="end_date", second="start_date")),
    ("row_count", dict(table="core.customer", params={"fl_add_row_count_min": "1000"})),
    ("column_type", dict(table="core.account", column="balance", params={"fl_add_column_type_expected": ["decimal"]})),
]
added = {}
for kind, kw in cases:
    at, ok, made = add(at, kind, **kw)
    added[kind] = made
    check(f"the form adds a '{CHECK_LABELS[kind]}' check", ok, made)
check("the checks keep what was typed: the pattern, the list, the bounds, the parent table, the operator, the minimum",
      added["pattern"].params == {"like": "%@%.%"} and added["allowed_values"].params == {"values": ["ACTIVE", "DORMANT", "CLOSED"]}
      and added["range"].params == {"min": -1000000, "max": 1000000} and added["referential"].params["ref_table"] == "core.customer"
      and added["column_compare"].columns == ["end_date", "start_date"] and added["column_compare"].params["op"] == ">="
      and added["row_count"].params == {"min": 1000} and added["unique"].columns == ["national_id", "email"], str(added))

widget(at, "fl_add_kind").select("pattern")
at.run()
widget(at, "fl_add_pattern_like").set_value("")
at.run()
at = press(at, "fl_add_check")
check("a check with a missing part is refused in words, and not added",
      "Not added" in texts(at) and len(at.session_state["fl"]["manual"]) == len(cases), texts(at))

# ---- your own SQL on the page ----------------------------------------------------------------------------
widget(at, "fl_add_kind").select("custom_sql")
at.run()
check("for SQL the page explains the {schema.table} way of writing and lists the tables you can use",
      "{core.account}" in texts(at) and "{schema.table}" in texts(at) and "fl_add_table" not in [w.key for w in at.selectbox], texts(at))
widget(at, "fl_add_sql").set_value("SELECT * FROM {core.account} WHERE nope = 1")
at.run()
at = press(at, "fl_add_sql_test")
check("a SQL check that cannot run is explained when you test it", "It did not run" in texts(at), texts(at))
widget(at, "fl_add_sql").set_value(sql)
at.run()
at = press(at, "fl_add_sql_test")
check("a SQL check that runs shows how many bad rows it finds and the first ones",
      f"it finds {negative} bad rows" in texts(at) and len(at.dataframe[-1].value) == 5, texts(at))
widget(at, "fl_add_sql").set_value("SELECT * FROM account WHERE balance < 0")
at.run()
at = press(at, "fl_add_check")
check("a SQL check that names no copied table is not added", "Not added" in texts(at) and "{schema.table}" in texts(at)
      and len(at.session_state["fl"]["manual"]) == len(cases), texts(at))
widget(at, "fl_add_sql").set_value(sql)
at.run()
at = press(at, "fl_add_check")
manual = at.session_state["fl"]["manual"]
check("the SQL check is added, and it keeps the SQL with {core.account} in it",
      len(manual) == len(cases) + 1 and manual[-1].type == "custom_sql" and manual[-1].params["sql"] == sql, texts(at))

# ---- run them all -----------------------------------------------------------------------------------------
flow = at.session_state["fl"]
wanted = len(selected_checks(flow["suggestions"], flow["ticked"], manual))
at = press(at, "fl_run_checks")
flow = at.session_state["fl"]
run = flow["check_run"]
by_id = {r.check_id: r for r in run["results"]}
check("all the checks run on the staging copy, the ones you built and the SQL check, and none says 'could not run'",
      metric(at, "Checks run") == str(wanted) and int(metric(at, "Could not run")) == 0 and not run["left_out"],
      str((metric(at, "Checks run"), wanted, run["left_out"], [(r.check_id, r.error) for r in run["results"] if r.status == "error"])))
check("the SQL check finds the same bad rows as the same SELECT run by hand",
      by_id[manual[-1].id].failed_rows == negative and by_id[manual[-1].id].status == "fail")
check("the checks you built find real problems: the pattern finds bad e-mails, the row count passes, the type passes",
      by_id[added["pattern"].id].failed_rows > 0 and by_id[added["row_count"].id].status == "pass"
      and by_id[added["column_type"].id].status == "pass" and by_id[added["column_compare"].id].failed_rows > 0,
      str({k: (v.status, v.failed_rows) for k, v in by_id.items() if k.startswith("manual")}))
check("the page does not show a password anywhere",
      "secret-1" not in texts(at) and "secret-2" not in texts(at))

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
passed = sum(ok for _, ok in results)
print(f"\n{passed} of {len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
