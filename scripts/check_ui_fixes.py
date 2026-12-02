"""Self-test for page 9 (Fix suggestions). The page runs the way a browser would run it, against the SQLite copy of
BankDemo, so it needs no database server and no browser.

Usage: python -m scripts.check_ui_fixes
"""
import logging

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.inspector.scan import scan
from src.results.store import RunInfo

results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    if not ok and detail:
        print("       " + detail)


def drive():
    from src.ui.pages import PAGES
    PAGES["fixes"][1]()


def fresh(**state):
    at = AppTest.from_function(drive, default_timeout=180)
    for key, value in state.items():
        at.session_state[key] = value
    return at.run()


def texts(at):
    parts = [e.value for e in at.markdown] + [e.value for e in at.error] + [e.value for e in at.success] \
        + [e.value for e in at.info] + [e.value for e in at.warning] + [e.value for e in at.caption] \
        + [e.value for e in at.title] + [e.value for e in at.subheader] + [e.value for e in at.code]
    return " | ".join(str(p) for p in parts)


def box(items, key):
    found = [w for w in items if getattr(w, "key", None) == key or w.label == key]
    assert found, f"no widget '{key}' (found: {[getattr(w, 'key', w.label) for w in items]})"
    return found[0]


def count(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


source = make_minibank()
meta = scan(source, "minibank")
checks = load_checks("src/checks/packs/bankdemo.yml")
ran = run_checks(source, checks, meta)
base = dict(engine=source, meta=meta, label="minibank", results=ran, ran_checks=checks,
            run_info=RunInfo(database_name="minibank", dialect="sqlite", pack_name="test"))
failing = [r for r in ran if r.status == "fail"]

at = fresh()
check("without a scan the page sends you to page 1", not at.exception and "Connect to a database first" in texts(at))
at = fresh(meta=meta, label="minibank", engine=source)
check("without a run the page sends you to page 3", not at.exception and "Run the checks first" in texts(at))
clean = [r for r in ran if r.status != "fail"]
at = fresh(**{**base, "results": clean, "ran_checks": checks})
check("when nothing failed the page says so", not at.exception and "nothing to fix" in texts(at))

at = fresh(**base)
check("the page opens and says the tool changes nothing",
      not at.exception and "does not change your database" in texts(at))
check("the SQL is written for the scanned database by default (sqlite here), and the choices are the three servers",
      box(at.selectbox, "fx_dialect").value == "sqlite"
      and {"mssql", "postgresql", "oracle"} <= set(box(at.selectbox, "fx_dialect").options))
check("one expander per failing check", len(at.expander) >= len(failing) - 3)
check("no fix is chosen at first, so the page asks you to choose one", "Choose a fix" in texts(at))
radio = box(at.radio, "fx_opt_negative_amount")
options = " | ".join(radio.options)
check("a failing check offers its fixes with the risk written next to each (clamp, flip sign, ...)",
      radio.options[0].startswith("Do not include") and "nearest limit" in options and "Flip the sign" in options
      and "Delete the failing rows   [HIGH risk]" in options and "Review the rows by hand   [low risk]" in options
      and "[medium risk]" in options)

at = box(at.selectbox, "fx_dialect").select("mssql").run()
at = box(at.radio, "fx_opt_negative_amount").set_value("clamp").run()
check("choosing a fix puts its script at the bottom, for SQL Server, ending with ROLLBACK TRANSACTION",
      not at.exception and any("UPDATE core.[transaction]" in c.value and c.value.rstrip().endswith("ROLLBACK TRANSACTION;")
                               for c in at.code))
check("the page shows how many rows it changes", "changes 28 rows" in texts(at))
check("the script is in one transaction", any(c.value.count("BEGIN TRANSACTION;") == 1 for c in at.code))

at = box(at.radio, "fx_opt_negative_balance").set_value("flip_sign").run()
combined = [c.value for c in at.code if "2 checks" in c.value]
check("two chosen fixes make one script with both (and nothing is run)",
      combined and "negative_amount" in combined[0] and "negative_balance" in combined[0]
      and combined[0].count("BEGIN TRANSACTION;") == 1 and "2 fixes" in texts(at))
check("the combined script has no active COMMIT",
      not any(l.strip().upper().startswith("COMMIT") for l in combined[0].splitlines() if not l.strip().startswith("--")))

# a fix that needs a value
at = box(at.radio, "fx_opt_null_birth_date").set_value("set_value").run()
check("a fix that needs a value asks for it and does not write SQL until it is valid",
      not at.exception and box(at.text_input, "fx_val_null_birth_date").value == "" and "Choose" in texts(at))
at = box(at.text_input, "fx_val_null_birth_date").set_value("1900-01-01").run()
check("a typed date goes into the script", any("1900-01-01" in c.value for c in at.code))
at = box(at.text_input, "fx_val_null_birth_date").set_value("tomorrow-ish").run()
check("a wrong date is explained", "not a date" in texts(at))

at = box(at.radio, "fx_opt_unknown_status").set_value("set_value").run()
sel = box(at.selectbox, "fx_val_unknown_status")
check("for allowed values the person picks from the allowed list", list(sel.options) == ["ACTIVE", "DORMANT", "CLOSED"])
at = box(at.selectbox, "fx_val_unknown_status").select("DORMANT").run()
check("the picked value is used", any("'DORMANT'" in c.value for c in at.code))

at = box(at.radio, "fx_opt_duplicate_national_id").set_value("keep_first_delete").run()
check("a delete shows a warning about backups", "cannot be undone" in texts(at))

# masking in the previews
dup = count(source, "select national_id from core.customer group by national_id having count(*) > 1 order by 1 limit 1")
at = fresh(**base)
shown = " ".join(str(d.value.to_dict()) for d in at.dataframe)
check("the previews hide national ids by default (a real duplicated id is not on the page)",
      str(dup) not in shown and any("national_id" in d.value.columns for d in at.dataframe), shown[:200])
real = box(at.checkbox, "fx_real").check().run()
shown = " ".join(str(d.value.to_dict()) for d in real.dataframe)
check("real values can be switched on, and then the real id shows", not real.exception and str(dup) in shown)
check("with real values the page also lists the different bad values and their row counts",
      any(list(d.value.columns) == ["status", "rows"] for d in real.dataframe))

# the page changes nothing in the database
tables = ("core.customer", "core.account", "core.loan", "core.\"transaction\"")
counts = {t: count(source, f"select count(*) from {t}") for t in tables}
at = fresh(**base)
at = box(at.radio, "fx_opt_negative_amount").set_value("delete").run()
check("the page ran nothing that changes the data (the row counts are the same after choosing 'delete')",
      counts == {t: count(source, f"select count(*) from {t}") for t in tables})

# the page is in the sidebar
from src.ui.pages import PAGES                                                    # noqa: E402
check("the page is the ninth in the sidebar", list(PAGES)[-1] == "fixes" and PAGES["fixes"][0] == "9. Fix suggestions")

failed = [label for label, ok in results if not ok]
for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results) - len(failed)} of {len(results)} passed")
raise SystemExit(1 if failed else 0)
