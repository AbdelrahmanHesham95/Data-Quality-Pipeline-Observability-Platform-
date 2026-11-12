"""CHECKPOINT 5: the web page, proved against the answer key.

It drives the real pages exactly as a browser would (connect, choose, run, save,
download) and checks the outcome against lab.answer_key. Then it starts the real
web server and asks it whether it is healthy.

 1. page 1 connects with the demo settings and scans the database
 2. page 2 suggests a check for every one of the 15 planted defects
 3. a check built by hand on page 2 finds the same number as the suggestion it replaces
 4. page 3 runs the checks: all 15 defects found with exact counts, nothing else fails, nothing errors
 5. page 4 saves the run inside the checked database and nothing sensitive is stored in clear
 6. page 4 prepares the Excel file: every bad row, no clear national ids
 7. page 3 shows the bad rows of a check and the ZIP of CSV files holds every one of them, masked
 8. the web server starts and answers its health check

Usage: python -m scripts.checkpoint5
"""
import io
import logging
import os
import re
import subprocess
import sys
import time
import urllib.request

logging.disable(logging.CRITICAL)                 # Streamlit's "bare mode" warnings are noise here
from openpyxl import load_workbook
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from scripts.verify_masking import inspect_place
from src.checks.definition import load_checks
from src.checks.suggest import signature
from src.results.locations import build_store, parse_location

PACK = "src/checks/packs/bankdemo.yml"
PORT = 8765


def drive():
    """The test runs this in place of app.py: it shows the page named in session state."""
    import streamlit as st
    from src.ui.pages import PAGES
    PAGES[st.session_state.get("_page", "connect")][1]()


def fresh(page, state=None):
    at = AppTest.from_function(drive, default_timeout=300)
    at.session_state["_page"] = page
    for key, value in (state or {}).items():
        at.session_state[key] = value
    return at.run()


def press(at, label):
    return [b for b in at.button if b.label == label][0].click().run()


def all_text(at):
    elements = [*at.markdown, *at.error, *at.success, *at.info, *at.warning, *at.caption, *at.title]
    return " | ".join(str(e.value) for e in elements)


def carry(at):
    """The session state to hand to the next page (a browser tab keeps it by itself)."""
    keys = ("engine", "writer_engine", "meta", "label", "suggestions", "ticked", "manual",
            "results", "ran_checks", "run_info", "excel")
    return {k: at.session_state[k] for k in keys if k in at.session_state}


def server_is_healthy() -> bool:
    env = dict(os.environ, STREAMLIT_BROWSER_GATHER_USAGE_STATS="false")
    server = subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", "src/ui/app.py", "--server.headless", "true",
         "--server.address", "127.0.0.1", "--server.port", str(PORT)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    try:
        for _ in range(40):
            time.sleep(1)
            try:
                if urllib.request.urlopen(f"http://127.0.0.1:{PORT}/_stcore/health", timeout=2).read().strip() == b"ok":
                    return True
            except OSError:
                continue
        return False
    finally:
        server.terminate()
        server.wait(timeout=10)


def run(preset=None, xlsx_path=None) -> bool:
    """preset: a ready-made session (engine, writer_engine, meta, label) used by the offline
    self-test. In real use it is None and page 1 connects with the demo settings."""
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    # ---- page 1
    if preset is None:
        at = fresh("connect")
        check("the demo settings are available in this container",
              any(c.label.startswith("Use this project's demo settings") for c in at.checkbox),
              "the .env settings are not loaded into the app container")
        [c for c in at.checkbox if c.label.startswith("Use this project's demo settings")][0].check().run()
        at = press(at, "Connect and scan")
        session = carry(at)
    else:
        session = dict(preset)
    meta = session.get("meta")
    check(f"page 1 connected and scanned ({len(meta.tables) if meta else 0} tables)", meta is not None and len(meta.tables) >= 7,
          all_text(at) if preset is None else "")
    engine = session["engine"]
    with engine.connect() as conn:
        planted = dict(conn.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())
        ids = {r[0] for r in conn.execute(text("SELECT national_id FROM core.customer WHERE national_id IS NOT NULL"))}
    pack = {c.id: c for c in load_checks(PACK)}

    # ---- page 2
    at = fresh("checks", session)
    suggestions = at.session_state["suggestions"]
    by_sig = {signature(s.check): s.check.id for s in suggestions}
    covered = [name for name in planted if signature(pack[name]) in by_sig]
    check(f"page 2 suggests a check for {len(covered)} of {len(planted)} planted defects", len(covered) == len(planted),
          "missing: " + ", ".join(n for n in planted if n not in covered))

    at.selectbox(key="b_kind").select("Must be inside a range").run()
    at.selectbox(key="b_table").select("core.account").run()
    at.selectbox(key="b_col_core.account").select("balance").run()
    at.text_input(key="b_range_min").set_value("0").run()
    at = press(at, "Add this check")
    by_hand = at.session_state["manual"]
    check("a check built by hand was added", len(by_hand) == 1 and by_hand[0].params == {"min": 0}, all_text(at))
    session = carry(at)

    # ---- page 3
    at = fresh("run", session)
    at = press(at, "Run the checks")
    results = at.session_state["results"]
    by_id = {r.check_id: r for r in results}
    # which check answers for which planted defect; negative_balance is answered by the check built by hand,
    # because it replaced the suggested check about the same thing
    answer = {n: by_sig[signature(pack[n])] for n in planted}
    replaced = answer["negative_balance"]
    answer["negative_balance"] = by_hand[0].id
    check("the check built by hand replaced the suggestion about the same thing",
          replaced not in by_id and by_hand[0].id in by_id)
    exact = [n for n in planted if n in answer and answer[n] in by_id and by_id[answer[n]].failed_rows == planted[n]]
    check(f"page 3 found {len(exact)} of {len(planted)} planted defects with the exact count",
          len(exact) == len(planted), "differs: " + ", ".join(n for n in planted if n not in exact))
    others = [r.check_id for r in results if r.status == "fail" and r.check_id not in set(answer.values())]
    check("no other check fails", not others, ", ".join(others))
    check("no check ended in an error", all(r.status != "error" for r in results))
    total = sum(r.failed_rows for r in results)
    check(f"the failing rows add up to the planted total ({sum(planted.values())})", total == sum(planted.values()), str(total))
    session = carry(at)

    # ---- page 4
    at = fresh("save", session)
    at = press(at, "Save")
    saved = [e.value for e in at.success if "saved run" in str(e.value)]
    check("page 4 saved the run inside the checked database", bool(saved), all_text(at))
    store = build_store(parse_location("checked"), checked_engine=engine)
    info = inspect_place(store, ids)
    stored = store.get_results(info["run_id"]) if info.get("run_id") else []
    check(f"every result was stored ({len(stored)} of {len(results)})", len(stored) == len(results))
    check("no national id is stored in clear text", info.get("leaked", 1) == 0, f"{info.get('leaked')} cells")

    at = press(at, "Prepare the Excel file")
    excel = at.session_state["excel"]
    path = xlsx_path or "output/bankdemo_web_bad_rows.xlsx"
    if excel:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as f:
            f.write(excel["bytes"])
    book = load_workbook(io.BytesIO(excel["bytes"])) if excel else None
    sheets = len(book.sheetnames) - 1 if book else 0
    check(f"the Excel file has a sheet for each of the {len(planted)} failing checks plus a Summary",
          book is not None and book.sheetnames[0] == "Summary" and sheets == len(planted), f"{sheets} sheets")
    rows = sum(book[n].max_row - 1 for n in book.sheetnames[1:]) if book else 0
    duplicates = planted["duplicate_national_id"]          # both rows of every duplicated pair are listed
    check(f"the Excel file lists every bad row ({sum(planted.values()) + duplicates})",
          rows == sum(planted.values()) + duplicates, str(rows))
    cells = " ".join(str(c.value) for n in book.sheetnames for row in book[n].iter_rows() for c in row if c.value is not None) if book else ""
    check("the Excel file holds no national id in clear text", not any(i in cells for i in ids) and not re.search(r"\d{14}", cells))

    # ---- page 3 again: the rows with problems, and the CSV download
    import csv as _csv
    import zipfile
    at = fresh("run", session)
    failing = [r for r in results if r.status == "fail" and r.failed_rows]
    at = press(at, f"Prepare a ZIP with a CSV for each of the {len(failing)} failing checks")
    packed = at.session_state["bad_rows_cache"]["zip"]
    check(f"the ZIP has a CSV for each of the {len(failing)} failing checks", packed and len(packed["files"]) == len(failing))
    check(f"the CSV files list every bad row ({sum(planted.values()) + duplicates})",
          packed and sum(packed["files"].values()) == sum(planted.values()) + duplicates,
          str(sum(packed["files"].values()) if packed else None))
    check("no CSV file was cut short", packed and not packed["cut"])
    with zipfile.ZipFile(io.BytesIO(packed["bytes"])) as zf:
        names = zf.namelist()
        body = "\n".join(zf.read(n).decode("utf-8-sig") for n in names)
        summary = list(_csv.DictReader(io.StringIO(zf.read("_summary.csv").decode("utf-8-sig"))))
    check("the CSV files hold no national id in clear text", not any(i in body for i in ids) and not re.search(r"\d{14}", body))
    check("the summary file lists every failing check", len(summary) == len(failing))
    # one check on screen: the rows loaded equal what the check found
    one = answer["duplicate_email"] if "duplicate_email" in answer else answer[next(iter(planted))]
    box = [b for b in at.selectbox if b.label == "Check"][0]
    at = box.select([o for o in box.options if o.startswith(one + " ")][0]).run()
    frames = [d.value for d in at.dataframe if "status" not in d.value.columns]
    check(f"picking {one} shows its bad rows on screen", frames and len(frames[-1]) >= by_id[one].failed_rows)

    # ---- the real server
    check("the web server starts and answers its health check", server_is_healthy())

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 5 PASSED" if ok else "CHECKPOINT 5 FAILED")
    print(f"Excel file: {path}")
    if ok:
        print("\nStart the web page with:  docker compose exec app bash scripts/run_ui.sh   then open http://localhost:8501")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
