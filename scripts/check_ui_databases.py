"""Click through page 1 for every database type this container can reach.

For SQL Server, PostgreSQL and Oracle: choose the type, tick "Use this project's demo settings",
press "Connect and scan", and look at what the page shows. It needs no browser. A database whose
demo settings are missing, or that cannot be reached, is skipped with the reason.

Usage: python -m scripts.check_ui_databases
"""
import logging
import sys

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
from streamlit.testing.v1 import AppTest

from src.ui.connection import KINDS, build_engine, environment_available, settings_from_environment, test_connection

results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok), detail))


def drive():
    """What the test runs in place of app.py: show page 1."""
    from src.ui.pages import PAGES
    PAGES["connect"][1]()


def texts(at):
    parts = [e.value for e in at.markdown] + [e.value for e in at.error] + [e.value for e in at.success] \
        + [e.value for e in at.info] + [e.value for e in at.warning] + [e.value for e in at.caption]
    return " | ".join(str(p) for p in parts)


skipped = []
for name, kind in KINDS.items():
    if not environment_available(kind):
        skipped.append(f"{name}: demo settings missing in this container")
        continue
    try:
        ok, why = test_connection(build_engine(settings_from_environment(kind=kind)))
    except Exception as exc:                       # for example a driver that is not installed
        ok, why = False, str(exc)[:80]
    if not ok:
        skipped.append(f"{name}: cannot connect ({why})")
        continue

    at = AppTest.from_function(drive, default_timeout=180).run()
    at.selectbox[0].select(name).run()
    at.checkbox(key=f"demo_{kind}").check().run()
    check(f"[{name}] the demo box shows which login is used, without a password",
          not at.exception and "Using dq_reader@" in texts(at))
    button = [b for b in at.button if b.label == "Connect and scan"][0]
    at = button.click().run()
    metrics = {m.label: str(m.value) for m in at.metric}
    check(f"[{name}] page 1 connects and scans: 7 tables and 1 view", not at.exception
          and metrics.get("Tables") == "7" and metrics.get("Views") == "1", str(metrics) + " " + texts(at)[:200])
    check(f"[{name}] the scan finds the relations between tables", int(metrics.get("Relations", 0)) >= 5, str(metrics))
    check(f"[{name}] the sidebar label and the page never show a password",
          "dq_reader@" in str(at.session_state["label"]) and
          not any(secret and secret in texts(at) for secret in
                  (settings_from_environment(kind=kind).password,)))
    check(f"[{name}] a login that may save results in dq was found",
          at.session_state["writer_engine"] is not None, "no writer engine")

for line in skipped:
    print(f"skipped {line}")
for label, ok, detail in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))
print(f"\n{sum(ok for _, ok, _ in results)} of {len(results)} passed")
if not results:
    print("no database could be reached")
sys.exit(0 if results and all(ok for _, ok, _ in results) else 1)
