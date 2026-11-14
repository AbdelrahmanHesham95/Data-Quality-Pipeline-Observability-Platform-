"""Self-test for the four web pages. It runs each page the way a browser would,
against the SQLite copy of BankDemo, so it needs no SQL Server and no browser.

Usage: python -m scripts.check_ui_pages
"""
import io
import logging
import os

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
from openpyxl import load_workbook
from sqlalchemy import text
from streamlit.proto.TextInput_pb2 import TextInput
from streamlit.testing.v1 import AppTest

from src.checks.runner import run_checks, summarize
from src.checks.sample_db import make_minibank
from src.checks.suggest import suggest_checks
from src.inspector.scan import scan

os.environ.pop("OPS_DSN", None)
os.environ["MSSQL_READER_USER"] = ""            # no demo settings: the form must be shown

results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok), detail))


def drive():
    """What the test runs in place of app.py: show the page named in session state."""
    import streamlit as st
    from src.ui.pages import PAGES
    PAGES[st.session_state.get("_page", "connect")][1]()


def fresh(page, **state):
    at = AppTest.from_function(drive, default_timeout=120)
    at.session_state["_page"] = page
    for key, value in state.items():
        at.session_state[key] = value
    return at.run()


def press(at, label):
    button = [b for b in at.button if b.label == label]
    assert button, f"no button called '{label}' (found: {[b.label for b in at.button]})"
    return button[0].click().run()


def texts(at):
    parts = [e.value for e in at.markdown] + [e.value for e in at.error] + [e.value for e in at.success] \
        + [e.value for e in at.info] + [e.value for e in at.warning] + [e.value for e in at.caption] \
        + [e.value for e in at.title] + [e.value for e in at.subheader]
    return " | ".join(str(p) for p in parts)


def no_crash(at):
    return not at.exception


# the "checked database": SQLite with a dq schema, so results can be saved and read back
engine = make_minibank()
raw = engine.raw_connection()
raw.execute("ATTACH DATABASE ':memory:' AS dq")
raw.commit()
raw.close()
meta = scan(engine, "minibank", profile=True)
connected = dict(engine=engine, writer_engine=engine, meta=meta, label="reader@minibank")

# ---- page 1: connect
at = fresh("connect")
check("page 1 opens without an error", no_crash(at) and "1. Connect and scan" in texts(at))
check("page 1 asks for server, database, user and password",
      {"Server (host)", "Database name", "User name (read-only login)", "Password"} <= {t.label for t in at.text_input})
check("both password boxes hide what is typed",
      all(t.proto.type == TextInput.PASSWORD for t in at.text_input if "assword" in t.label))
at = press(at, "Connect and scan")
check("an empty form is refused with a plain message", "Please fix" in texts(at) and "the server name" in texts(at))
check("an empty form does not store a scan", "meta" not in at.session_state or at.session_state["meta"] is None)
for choice, port, name_box in (("PostgreSQL", 5432, "Database name"),
                               ("Oracle", 1521, "Service name (FREEPDB1 for Oracle Free)"),
                               ("SQL Server", 1433, "Database name")):
    at.selectbox[0].select(choice).run()
    check(f"{choice}: the form shows port {port} and the box '{name_box}'",
          no_crash(at) and at.number_input[0].value == port and name_box in {t.label for t in at.text_input})
    check(f"{choice}: the certificate box is shown for SQL Server only",
          ("Trust the server certificate" in {c.label for c in at.checkbox}) == (choice == "SQL Server"))
at.selectbox[0].select("Oracle").run()
at = press(at, "Connect and scan")
check("Oracle: an empty form is refused and asks for the service name", "the service name is empty" in texts(at))

at = fresh("connect", **connected)
check("page 1 shows a finished scan", no_crash(at) and len(at.metric) == 4 and "reader@minibank" in texts(at))
tables_metric = int([m for m in at.metric if m.label == "Tables"][0].value)
check("the scan shows the right number of tables", tables_metric == len([t for t in meta.tables if t.kind == "table"]))

# ---- pages 2, 3, 4 need a scan
for page in ("checks", "run", "save"):
    at = fresh(page)
    check(f"page '{page}' without a scan sends you to page 1", no_crash(at) and "Connect to a database first" in texts(at))

# ---- page 2: choose checks
at = fresh("checks", **connected)
suggestions = suggest_checks(meta)
check("page 2 opens and counts the suggestions as selected",
      no_crash(at) and f"{len(suggestions)} checks selected" in texts(at))
check("page 2 has the three tabs", [t.label for t in at.tabs] == ["Suggested checks", "Build your own", "Your selection"])
at = press(at, "Untick all shown")
check("'Untick all shown' leaves nothing selected", "0 checks selected" in texts(at) and no_crash(at))
at = press(at, "Tick all shown")
check("'Tick all shown' selects everything again", f"{len(suggestions)} checks selected" in texts(at))

# build one check by hand: balance must not be below 100
at.selectbox(key="b_kind").select("Must be inside a range").run()
at.selectbox(key="b_table").select("core.account").run()
at.selectbox(key="b_col_core.account").select("balance").run()
at.text_input(key="b_range_min").set_value("100").run()
at = press(at, "Add this check")
check("a hand-built check is added", no_crash(at) and any("manual_core_account_balance_range" == c.id for c in at.session_state["manual"]))
check("the selection now counts it in place of the suggestion it replaces",
      f"{len(suggestions)} checks selected" in texts(at))
mine = at.session_state["manual"][0]
check("the hand-built check holds what was typed", mine.params == {"min": 100} and mine.columns == ["balance"])

# a wrong one is explained, not accepted
at.selectbox(key="b_kind").select("Must match a pattern").run()
at.selectbox(key="b_table").select("core.customer").run()
at.selectbox(key="b_col_core.customer").select("email").run()
at = press(at, "Add this check")
check("a check with a missing pattern is refused with a reason", "Not added" in texts(at) and len(at.session_state["manual"]) == 1)

# ---- page 3: run
chosen_state = dict(connected, suggestions=at.session_state["suggestions"], ticked=at.session_state["ticked"],
                    manual=at.session_state["manual"])
at = fresh("run", **chosen_state)
check("page 3 states how many checks will run", no_crash(at) and f"{len(suggestions)} checks" in texts(at))
at = press(at, "Run the checks")
check("the run finishes without an error", no_crash(at) and at.session_state["results"] is not None)
res = at.session_state["results"]
direct = run_checks(engine, at.session_state["ran_checks"], meta)
check("the page finds exactly what the engine finds",
      [(r.check_id, r.status, r.failed_rows) for r in res] == [(r.check_id, r.status, r.failed_rows) for r in direct])
s = summarize(res)
shown = {m.label: m.value for m in at.metric}
check("the numbers on screen match the run",
      shown["Passed"] == str(s["pass"]) and shown["Failed"] == str(s["fail"]) and shown["Errors"] == str(s["error"]))
check("the 15 planted defects all fail (more may fail, those are real findings)", s["fail"] >= 15)
check("no check ended in an error", s["error"] == 0)
check("the page offers the rows that have problems", "Rows with problems" in texts(at))
failing_ids = [r.check_id for r in res if r.status == "fail" and r.failed_rows]
with engine.connect() as c:
    ids = [r[0] for r in c.execute(text("SELECT national_id FROM core.customer"))]
box = [b for b in at.selectbox if b.label == "Check"][0]
check("the check picker lists every failing check, with its row count",
      list(box.options) == [f"{r.check_id}   ({r.failed_rows:,} failing rows)" for r in res if r.status == "fail" and r.failed_rows])


def pick(at, check_id):
    box = [b for b in at.selectbox if b.label == "Check"][0]
    label = [o for o in box.options if o.startswith(check_id + " ")][0]
    return box.select(label).run()


def frame_of(at):
    frames = [d.value for d in at.dataframe if len(d.value.columns) and "check" not in d.value.columns and "status" not in d.value.columns]
    return frames[-1] if frames else None


id_checks = [r for r in res if r.status == "fail" and r.table.endswith("customer") and "national_id" in r.columns]
check("a check on national ids is among the failures", bool(id_checks))
at = pick(at, id_checks[0].check_id)
frame = frame_of(at)
check("picking a check loads its rows without an error", no_crash(at) and frame is not None and len(frame) > 0)
check("the loaded row count is what the check found (or all members of each duplicate pair)",
      len(frame) >= id_checks[0].failed_rows)
check("national ids on screen are fingerprints, not real ids",
      "national_id" in frame.columns and all(str(v).startswith("h:") for v in frame["national_id"].dropna()))
at = pick(at, [r.check_id for r in res if r.status == "fail" and "email" in r.columns][0])
frame = frame_of(at)
check("emails on screen keep their shape but hide their letters",
      "email" in frame.columns and len(frame) and all(set(str(v)) <= set("*@._-") for v in frame["email"].dropna()))
dl = [e for e in at.get("download_button")]
check("each check offers a CSV download", any("as CSV" in str(d.proto.label) for d in dl))
check("the page keeps the rows it loaded for this run", len(at.session_state["bad_rows_cache"]["loaded"]) >= 2)
at = press(at, f"Prepare a ZIP with a CSV for each of the {len(failing_ids)} failing checks")
packed = at.session_state["bad_rows_cache"]["zip"]
check("the ZIP has one CSV per failing check and a summary", no_crash(at) and len(packed["files"]) == len(failing_ids))
import zipfile as _zf
with _zf.ZipFile(io.BytesIO(packed["bytes"])) as zf:
    names = zf.namelist()
    zipped = b"".join(zf.read(n) for n in names).decode("utf-8-sig", "ignore")
check("the ZIP contains a _summary.csv", "_summary.csv" in names)
check("the ZIP holds no national id in clear text", not any(i in zipped for i in ids))
real_box = [c for c in at.checkbox if c.label.startswith("Show real values")][0]
at = pick(real_box.check().run(), id_checks[0].check_id)
frame = frame_of(at)
check("with the real-values tick the screen shows real ids and warns about it",
      no_crash(at) and "Real values are on" in texts(at) and any(str(v) in set(ids) for v in frame["national_id"].dropna()))
check("the run remembers the checks it ran (for Excel)", len(at.session_state["ran_checks"]) == len(res))

# ---- page 4: save, history, Excel
after_run = dict(chosen_state, results=res, ran_checks=at.session_state["ran_checks"], run_info=at.session_state["run_info"])
at = fresh("save", **after_run)
check("page 4 opens", no_crash(at) and "4. Save and history" in texts(at))
check("history starts empty", "Nothing has been saved" in texts(at) or "No saved runs" in texts(at))
at = press(at, "Save")
check("saving inside the checked database works", no_crash(at) and any("saved run" in str(e.value) for e in at.success),
      texts(at))
at = fresh("save", **after_run)
check("the saved run shows up in the history", no_crash(at) and len(at.dataframe) >= 2)
with engine.connect() as c:
    stored = c.execute(text("SELECT count(*) FROM dq.dq_check_result")).scalar()
    leaked = c.execute(text("SELECT count(*) FROM dq.dq_check_result WHERE sample_rows LIKE '%\"290000%'")).scalar()
check("every check result was stored", stored == len(res))
check("no national id was stored in clear text", leaked == 0)

at = press(at, "Prepare the Excel file")
excel = at.session_state["excel"]
check("the Excel file is prepared", excel and len(excel["bytes"]) > 1000 and not excel["real"])
book = load_workbook(io.BytesIO(excel["bytes"]))
cells = " ".join(str(c.value) for n in book.sheetnames for row in book[n].iter_rows() for c in row if c.value is not None)
check("the workbook has a Summary and one sheet per failing check", book.sheetnames[0] == "Summary" and len(book.sheetnames) == 1 + excel["sheets"])
check("the Excel file holds no national id in clear text", not any(i in cells for i in ids))

at = fresh("save", **dict(after_run, writer_engine=None))
check("without a results login the page says how to get one", no_crash(at) and "results login" in texts(at))

print()
for label, ok, detail in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))
print(f"\n{sum(ok for _, ok, _ in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok, _ in results) else 1)
