"""Self-test for the shared BankDemo (src/lab/bankdemo.py). Needs no database server.

It builds the lab inside SQLite, runs the check pack and compares with the answer key, and looks
at the table definitions that PostgreSQL and Oracle would receive.

Usage: python -m scripts.check_lab
"""
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects import oracle, postgresql
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.lab import bankdemo

results = []


def check(label, ok):
    results.append((label, bool(ok)))


engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})


@event.listens_for(engine, "connect")
def attach(dbapi_connection, _):
    for schema in bankdemo.SCHEMAS:
        dbapi_connection.execute(f"ATTACH DATABASE ':memory:' AS {schema}")


# ---- 1. the data
rows = bankdemo.rows()
check("5 branches, 4 currencies, 2000 customers, 3000 accounts, 20000 transactions, 800 loans",
      [len(rows[t]) for t in ("ref.branch", "ref.currency", "core.customer", "core.account", "core.transaction", "core.loan")]
      == [5, 4, 2000, 3000, 20000, 800])
check("the answer key lists 15 defects and 444 rows",
      len(rows["lab.answer_key"]) == 15 and sum(r["expected_count"] for r in rows["lab.answer_key"]) == 444)
check("every national id has 14 digits and starts with 29",
      all(len(r["national_id"]) == 14 and r["national_id"].startswith("29") for r in rows["core.customer"]))
check("every 100th customer repeats the id before it (planted duplicates)",
      rows["core.customer"][99]["national_id"] == rows["core.customer"][98]["national_id"])
check("no text value is an empty string (Oracle would turn it into NULL)",
      not any(v == "" for table in rows.values() for r in table for v in r.values()))

# ---- 2. building it, and the planted defects
counts = bankdemo.make_bankdemo(engine)
check("make_bankdemo reports the rows of every table", counts["core.transaction"] == 20000 and len(counts) == 7)
ran = run_checks(engine, load_checks("src/checks/packs/bankdemo.yml"))
with engine.connect() as conn:
    key = dict(conn.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())
found = {r.check_id: r.failed_rows for r in ran}
check("every planted defect is found with the exact count", all(found.get(n) == c for n, c in key.items()))
check("the failing rows add up to 444", sum(r.failed_rows for r in ran if r.status == "fail") == 444)
bankdemo.make_bankdemo(engine)                       # building it a second time replaces it
with engine.connect() as conn:
    check("building it again does not duplicate rows", conn.execute(text("SELECT COUNT(*) FROM core.customer")).scalar() == 2000)
    check("the view works", conn.execute(text("SELECT COUNT(*) FROM core.v_account_summary")).scalar() == 3000)

# ---- 3. what PostgreSQL and Oracle would be asked to create
md = bankdemo.define()
pg = " ".join(str(CreateTable(t).compile(dialect=postgresql.dialect())) for t in md.sorted_tables)
ora = " ".join(str(CreateTable(t).compile(dialect=oracle.dialect())) for t in md.sorted_tables)
check("the foreign keys and the check constraint are in the definition",
      "REFERENCES core.customer" in pg and "REFERENCES ref.branch" in ora and "ck_account_type" in ora)
check("Oracle gets NUMBER and VARCHAR2, and no identity columns",
      "NUMBER(19)" in ora and "VARCHAR2(120 CHAR)" in ora and "IDENTITY" not in ora)
check("PostgreSQL gets numeric and varchar, and no serial columns",
      "NUMERIC(18, 2)" in pg and "VARCHAR(120)" in pg and "SERIAL" not in pg)
check("every definition names the schema (core, ref or lab)",
      all(f"CREATE TABLE {s}." in ora for s in bankdemo.SCHEMAS))
check("each database type has a procedure and a trigger to create",
      all(len(bankdemo.EXTRA_OBJECTS[d]) >= 2 for d in ("postgresql", "oracle")))

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{sum(ok for _, ok in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok in results) else 1)
