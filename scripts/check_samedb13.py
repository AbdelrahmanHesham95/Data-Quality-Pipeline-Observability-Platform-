"""Self-test of Phase 13.3: staging in the same database as the source.

It needs no database server and no browser. SQLite stands in for the databases: one engine plays the read-only login
on the source, another plays the second login that may write (its staging schemas live in files).

Usage: python -m scripts.check_samedb13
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
from src.flow import runner
from src.flow.catalog import scan_catalog
from src.flow.connections import Connection
from src.flow.job import Job
from src.flow.runner import run_job
from src.flow.same_db import is_same_database, login_for_same_database, same_database_problems
from src.ui import page_flow
from src.warehouse import targets

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)
for name in ("MSSQL_READER_USER", "PG_READER_USER", "ORACLE_READER_USER"):
    os.environ[name] = ""
results = []
FILES = tempfile.TemporaryDirectory()
READ_PASSWORD, WRITE_PASSWORD = "read-p@ss/1", "write-p@ss/2"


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
    for kind in (at.radio, at.selectbox, at.multiselect, at.text_input, at.text_area, at.number_input):
        for w in kind:
            if w.key == key:
                return w
    raise AssertionError(f"no widget '{key}'")


SOURCE = make_minibank()
meta = scan_catalog(SOURCE, "minibank")

# ---- 1. the rules ---------------------------------------------------------------------------------------------
source = Connection("postgresql", "Db.Example.com", 5432, "BankDemo", "reader", READ_PASSWORD)
writer = login_for_same_database(source, "writer", WRITE_PASSWORD)
check("the second login is on the same server and database as the source, with its own user and password",
      (writer.kind, writer.host, writer.port, writer.database) == (source.kind, source.host, source.port, source.database)
      and writer.user == "writer" and writer.password == WRITE_PASSWORD and source.password == READ_PASSWORD
      and WRITE_PASSWORD not in writer.label and WRITE_PASSWORD not in str(writer.public()))
check("two connections are the same database whatever the case of the names, and whatever the user",
      is_same_database(source, writer) and is_same_database(source, Connection("postgresql", "db.example.COM", 5432, "bankdemo", "x", "y")))
check("another server, port, database or database type is not the same database",
      not is_same_database(source, Connection("postgresql", "other", 5432, "BankDemo", "u", "p"))
      and not is_same_database(source, Connection("postgresql", "db.example.com", 5433, "BankDemo", "u", "p"))
      and not is_same_database(source, Connection("postgresql", "db.example.com", 5432, "Other", "u", "p"))
      and not is_same_database(source, Connection("mssql", "db.example.com", 5432, "BankDemo", "u", "p")))
elsewhere = Connection("postgresql", "elsewhere", 5432, "dwh", "writer", "x")
check("staging in another database has nothing to check here", same_database_problems(source, elsewhere, "core", meta) == ([], []))
wrong, careful = same_database_problems(source, writer, "stg_bankdemo", meta)
check("a new staging schema with a second login is fine", wrong == [] and careful == [], str((wrong, careful)))
wrong, _ = same_database_problems(source, writer, "core", meta)
check("a schema name the source already has is refused, with a suggestion", len(wrong) == 1 and "already has a schema called core" in wrong[0]
      and "stg_core" in wrong[0], str(wrong))
check("the comparison ignores the case of the schema name, and a schema with no name is left to the other checks",
      len(same_database_problems(source, writer, "CORE", meta)[0]) == 1 and same_database_problems(source, writer, "", meta)[0] == [])
check("a schema that starts with stg_ is a staging area of this tool and may be used again",
      same_database_problems(source, writer, "stg_core", meta)[0] == [])
_, careful = same_database_problems(source, login_for_same_database(source, "READER", "x"), "stg_x", meta)
check("using the source login for staging gets a warning, whatever the case of the user name",
      len(careful) == 1 and "read-only" in careful[0], str(careful))

# ---- 2. a job in which staging is the source's own database --------------------------------------------------
SRC_SPEC = {"kind": "mssql", "host": "src", "port": 1433, "database": "BankDemo", "user": "reader", "password_env": "DQ_SRC"}
STG_SPEC = {"kind": "mssql", "host": "src", "port": 1433, "database": "BankDemo", "user": "writer", "password_env": "DQ_STG"}
ENV = {"DQ_SRC": READ_PASSWORD, "DQ_STG": WRITE_PASSWORD}


def make_job(schema="stg_bankdemo", staging=None):
    job = Job(name="same_db_job", source=SRC_SPEC, staging=staging or STG_SPEC)
    job.schemas = {**job.schemas, "staging": schema}
    for name in ("core.customer", "core.account"):
        job.selection.add(name)
    job.checks = [CheckDef(id="c_range", type="range", table="core.account", columns=["balance"], params={"min": 0}, severity="error")]
    return job


def run(job):
    log = []
    stg = shared("stg_bankdemo", "core_copy", "curated", "curated_reject", "dq_load")
    engines = {("src", "reader"): SOURCE, ("src", "writer"): stg}
    real = runner.connect
    runner.connect = lambda c: (engines[(c.host, c.user)], "") if (c.host, c.user) in engines else (None, "Cannot reach the server.")
    try:
        return run_job(job, ENV, False, say=log.append), log, stg
    finally:
        runner.connect = real


job = make_job()
text_job = job.to_yaml()
check("the job file names both logins, each with its own password setting, and holds no password",
      "DQ_SRC" in text_job and "DQ_STG" in text_job and READ_PASSWORD not in text_job and WRITE_PASSWORD not in text_job
      and Job.from_yaml(text_job).staging == STG_SPEC and job.problems() == [], str(job.problems()))
report, log, stg = run(job)
steps = {s.name: s for s in report.steps}
check("the job runs: it copies into the new schema with the second login and moves the data",
      report.ok and count(stg, "SELECT COUNT(*) FROM stg_bankdemo.core_account") == 3000
      and any("staging is the source's own database, in the new schema stg_bankdemo" in line for line in steps["4. Copy to staging"].lines),
      "\n".join(log[-10:]))
check("the source was only read: nothing was added to it",
      count(SOURCE, "SELECT COUNT(*) FROM core.account") == 3000
      and not [r for r in SOURCE.connect().execute(text("PRAGMA database_list")).fetchall() if r[1] not in ("main", "core", "ref", "lab")])
bad, bad_log, bad_stg = run(make_job(schema="core"))
check("a schema the source already has stops the job at the copy, with the reason, and nothing was written",
      not bad.ok and not bad.steps[-1].ok and "already has a schema called core" in " ".join(bad.steps[-1].lines)
      and bad.steps[-1].name == "4. Copy to staging" and not bad.tables.get("staged"), "\n".join(bad_log[-6:]))
same_user = make_job(staging={**STG_SPEC, "user": "reader"})
log2 = []
real = runner.connect
stg2 = shared("stg_bankdemo", "curated", "curated_reject", "dq_load")
runner.connect = lambda c: (SOURCE, "") if c.user == "reader" and c.host == "src" and c.password == READ_PASSWORD else (stg2, "")
try:
    shown = run_job(same_user, {"DQ_SRC": READ_PASSWORD, "DQ_STG": READ_PASSWORD}, True, say=log2.append)
finally:
    runner.connect = real
check("a job that stages with the source login gets a 'careful' note in the copy step",
      any(line.startswith("careful:") and "read-only" in line for step in shown.steps for line in step.lines), "\n".join(log2))
other_db = make_job(staging={**STG_SPEC, "host": "elsewhere"})
log3 = []
real = runner.connect
runner.connect = lambda c: (SOURCE, "") if c.host == "src" else (shared("stg_bankdemo", "curated", "curated_reject", "dq_load"), "")
try:
    other = run_job(other_db, ENV, True, say=log3.append)
finally:
    runner.connect = real
check("a job with staging in another database does not mention the source's database",
      not any("own database" in line or "careful" in line for step in other.steps for line in step.lines), "\n".join(log3))

# ---- 3. the page ----------------------------------------------------------------------------------------------
STAGING_PAGE = shared("stg_bankdemo", "curated", "curated_reject", "dq_load")
ENGINES = {("src", "reader"): SOURCE, ("src", "writer"): STAGING_PAGE}
OPENED = []


def fake_connect(c):
    OPENED.append(c)
    return (ENGINES[(c.host, c.user)], "") if (c.host, c.user) in ENGINES else (None, "Cannot reach the server.")


page_flow.connect = fake_connect


def drive():
    from src.ui import page_flow as page
    page.render()


at = AppTest.from_function(drive, default_timeout=240).run()
widget(at, "fl_src_kind").select("PostgreSQL")
at.run()
for key, value in (("host", "src"), ("db", "BankDemo"), ("user", "reader"), ("password", READ_PASSWORD)):
    widget(at, f"fl_src_{key}_postgresql").set_value(value)
at.run()
at = press(at, "fl_src_connect")
at = press(at, "fl_scan")
at.session_state["fl_step"] = "3 Pick"
at.run()
widget(at, f"fl_pick_tables_{at.session_state['fl']['version']}").set_value(["core.customer", "core.account"])
at.run()
at.session_state["fl_step"] = "4 Stage"
at.run()
check("step 4 asks where the staging copy goes, and the answer starts on 'another database'",
      widget(at, "fl_stg_same").value is False and "Another database" in widget(at, "fl_stg_same").options[0], str(widget(at, "fl_stg_same").options))
widget(at, "fl_stg_same").set_value(True)
at.run()
check("for the same database the page asks only for the second login, and explains why",
      "second login" in texts(at) and "fl_stg_same_user" in [w.key for w in at.text_input]
      and "fl_stg_same_password" in [w.key for w in at.text_input] and "fl_stg_host_postgresql" not in [w.key for w in at.text_input], texts(at))
widget(at, "fl_stg_same_user").set_value("writer")
widget(at, "fl_stg_same_password").set_value(WRITE_PASSWORD)
at.run()
at = press(at, "fl_stg_connect")
flow = at.session_state["fl"]
opened = OPENED[-1]
check("it connects to the source's own server and database with the second login",
      flow["stg"] and flow["stg"]["same"] is True and (opened.host, opened.port, opened.database, opened.user) == ("src", 5432, "BankDemo", "writer"),
      str(flow["stg"]) + texts(at))
check("the job entry for staging has no password and names the setting that holds it",
      WRITE_PASSWORD not in str(flow["stg"]["spec"]) and flow["stg"]["spec"]["password_env"] == "DQ_STAGING_PASSWORD"
      and flow["stg"]["spec"]["host"] == "src" and flow["stg"]["spec"]["user"] == "writer", str(flow["stg"]["spec"]))
widget(at, "fl_schema_staging").set_value("core")
at.run()
check("a staging schema that the source already has is refused on the page, and the preview waits",
      "already has a schema called core" in texts(at) and [b for b in at.button if b.key == "fl_preview"][0].disabled
      and [b for b in at.button if b.key == "fl_stg_test"][0].disabled, texts(at))
widget(at, "fl_schema_staging").set_value("stg_bankdemo")
at.run()
check("with a new schema name the preview works again", not [b for b in at.button if b.key == "fl_preview"][0].disabled
      and "already has a schema" not in texts(at))
at = press(at, "fl_preview")
at = press(at, "fl_copy")
flow = at.session_state["fl"]
check("the copy is made with the second login", sorted(flow["staged"]) == ["core.account", "core.customer"]
      and count(STAGING_PAGE, "SELECT COUNT(*) FROM stg_bankdemo.core_customer") == 2000)
built = page_flow._build_job(flow, {"name": "page_job", "same": True, "schemas": {"clean": "curated", "reject": "curated_reject",
                                                                                   "log": "dq_load"}, "move": Job().move})
built_text = built.to_yaml()
check("the job built from the page has the two logins and no password",
      built.source["user"] == "reader" and built.staging["user"] == "writer" and built.staging["host"] == built.source["host"]
      and READ_PASSWORD not in built_text and WRITE_PASSWORD not in built_text and not [p for p in built.problems() if "staging" in p],
      str(built.problems()))
check("the page never shows a password", READ_PASSWORD not in texts(at) and WRITE_PASSWORD not in texts(at))
widget(at, "fl_stg_same").set_value(False)
at.run()
check("changing the answer forgets the connection and the copy, so nothing stale is used",
      at.session_state["fl"]["stg"] is None and not at.session_state["fl"]["staged"] and "fl_stg_host_postgresql" in [w.key for w in at.text_input])

# opening a job file whose staging is the source's own database sets the switch
def open_job():
    import streamlit as st
    from src.flow.job import Job
    from src.ui import page_flow as page
    if "applied" not in st.session_state:
        page._apply_job(page._flow(), Job.from_yaml(st.session_state["job_text"]))
        st.session_state["applied"] = True
    st.write("done")


opened_job = AppTest.from_function(open_job, default_timeout=60)
opened_job.session_state["job_text"] = text_job
opened_job.run()
check("opening a job whose staging is the source's database switches on 'the same database' and fills in the second login",
      opened_job.session_state["fl_stg_same"] is True and opened_job.session_state["fl_stg_same_user"] == "writer"
      and opened_job.session_state["fl_stg_same_env"] == "DQ_STG", str(opened_job.exception))
other_text = make_job(staging={**STG_SPEC, "host": "elsewhere"}).to_yaml()
opened_other = AppTest.from_function(open_job, default_timeout=60)
opened_other.session_state["job_text"] = other_text
opened_other.run()
check("opening a job with staging in another database leaves the switch off", opened_other.session_state["fl_stg_same"] is False)

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
passed = sum(ok for _, ok in results)
print(f"\n{passed} of {len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
