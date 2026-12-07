"""Self-test: one column the database refuses to measure must not stop the profile.

It pretends a database refuses the distinct count of the column "note" (as Oracle does for a
CLOB), and refuses everything about the column "broken". Needs no database, only SQLite.

Usage: python -m scripts.check_profile_fallback
"""
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError

from src.inspector.scan import scan

engine = create_engine("sqlite://")
with engine.begin() as c:
    c.execute(text("CREATE TABLE logbook (id INTEGER PRIMARY KEY, status VARCHAR(5), "
                   "note VARCHAR(20), broken VARCHAR(20))"))
    for i, (status, note) in enumerate([("A", "x"), ("A", "y"), ("B", None), ("B", "z")], start=1):
        c.execute(text("INSERT INTO logbook VALUES (:i, :s, :n, 'q')"), {"i": i, "s": status, "n": note})


@event.listens_for(engine, "before_cursor_execute")
def refuse(conn, cursor, statement, parameters, context, executemany):
    low = statement.lower()
    if "distinct t.note" in low or "min(t.note)" in low:
        raise OperationalError(statement, parameters, Exception("ORA-22849: Type CLOB is not supported"))
    if "t.broken" in low:
        raise OperationalError(statement, parameters, Exception("this column cannot be read at all"))


meta = scan(engine, "selftest", profile=True)
cols = {c.name: c.profile for c in meta.table("main.logbook").columns}

checks = [
    ("the scan finished", len(cols) == 4),
    ("id: normal profile", cols["id"] is not None and cols["id"].distinct == 4),
    ("status: normal profile and top values", cols["status"].distinct == 2 and cols["status"].top_values[0][1] == 2),
    ("note: counts kept", cols["note"] is not None and cols["note"].rows == 4 and cols["note"].null_count == 1),
    ("note: no distinct count, none invented", cols["note"].distinct is None and cols["note"].min_value is None),
    ("broken: skipped, no profile", cols["broken"] is None),
]

failed = 0
for name, ok in checks:
    print(("ok   " if ok else "FAIL ") + name)
    failed += not ok
print(f"\n{len(checks) - failed} of {len(checks)} passed")
raise SystemExit(1 if failed else 0)
