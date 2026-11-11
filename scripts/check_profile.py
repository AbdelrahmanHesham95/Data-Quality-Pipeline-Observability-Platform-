"""Self-test for data profiling, on a tiny throw-away SQLite database.
Needs no SQL Server.

Usage: python -m scripts.check_profile
"""
import json

from sqlalchemy import create_engine, text

from src.inspector.scan import scan

engine = create_engine("sqlite://")
with engine.begin() as c:
    c.execute(text("CREATE TABLE person (id INTEGER PRIMARY KEY, status VARCHAR(5), "
                   "email VARCHAR(20), born DATE, score DECIMAL(5,2))"))
    rows = [
        (1, "A", "a@x.com", "1990-01-01", 1.5),
        (2, "A", "b@x.com", "1985-05-05", 2.5),
        (3, "A", None, "2000-12-31", 3.5),
        (4, "A", None, None, 4.5),
        (5, "B", "e@x.com", "1970-07-07", None),
        (6, "B", "e@x.com", "1999-09-09", 6.5),
        (7, "C", None, None, 7.5),
        (8, None, None, "1980-02-02", 8.5),
    ]
    for r in rows:
        c.execute(text("INSERT INTO person VALUES (:a,:b,:c,:d,:e)"),
                  dict(zip("abcde", r)))

meta = scan(engine, "selftest", profile=True)
t = meta.table("main.person")
p = {c.name: c.profile for c in t.columns}

checks = [
    ("row count", p["id"].rows == 8),
    ("status: 1 null", p["status"].null_count == 1),
    ("status: 3 distinct", p["status"].distinct == 3),
    ("status: top value is A with 4", p["status"].top_values[0] == ["A", 4]),
    ("email: 4 nulls = 50%", p["email"].null_count == 4 and p["email"].null_pct == 50.0),
    ("email: duplicate counted once", p["email"].distinct == 3),
    ("born: min and max", p["born"].min_value == "1970-07-07" and p["born"].max_value == "2000-12-31"),
    ("score: min and max", float(p["score"].min_value) == 1.5 and float(p["score"].max_value) == 8.5),
    ("id: no nulls, 8 distinct", p["id"].null_count == 0 and p["id"].distinct == 8),
]

sampled = scan(engine, "selftest", profile=True, sample_rows=3).table("main.person")
checks.append(("sample of 3 rows", sampled.columns[0].profile.rows == 3
               and sampled.columns[0].profile.sampled))
checks.append(("profile survives JSON", "null_pct" in json.dumps(meta.to_dict())))

failed = 0
for label, ok in checks:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(checks) - failed} of {len(checks)} passed")
raise SystemExit(1 if failed else 0)
