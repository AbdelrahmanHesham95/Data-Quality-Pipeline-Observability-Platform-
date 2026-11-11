"""Self-test for relationship inference, on a tiny throw-away SQLite database.
Needs no SQL Server.

Usage: python -m scripts.check_relationships
"""
from sqlalchemy import create_engine, text

from src.inspector.scan import scan

engine = create_engine("sqlite://")
with engine.begin() as c:
    for sql in [
        "CREATE TABLE currency (currency_code CHAR(3) PRIMARY KEY, name VARCHAR(20))",
        "CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, name VARCHAR(20))",
        "CREATE TABLE account (account_id INTEGER PRIMARY KEY, customer_id INTEGER, "
        "currency_code CHAR(3), status VARCHAR(10), "
        "FOREIGN KEY (customer_id) REFERENCES customer (customer_id))",
        "CREATE TABLE txn (txn_id INTEGER PRIMARY KEY, account_id INTEGER, note VARCHAR(10))",
        "CREATE TABLE junk (junk_id INTEGER PRIMARY KEY, account_id INTEGER)",
    ]:
        c.execute(text(sql))
    c.execute(text("INSERT INTO currency VALUES ('EGP','Pound'),('USD','Dollar')"))
    c.execute(text("INSERT INTO customer VALUES (1,'a'),(2,'b')"))
    # 1 account has an unknown currency (an orphan) - should still be found
    c.execute(text("INSERT INTO account VALUES "
                   + ",".join(f"({i},1,'{'EGP' if i % 2 else 'USD'}','x')" for i in range(1, 40))
                   + ",(40,2,'ZZZ','x')"))
    c.execute(text("INSERT INTO txn VALUES "
                   + ",".join(f"({i},{(i % 40) + 1},'n')" for i in range(1, 200))))
    # junk.account_id holds values that are NOT accounts - must be rejected
    c.execute(text("INSERT INTO junk VALUES "
                   + ",".join(f"({i},{1000 + i})" for i in range(1, 30))))

meta = scan(engine, "selftest")
found = {(r.from_table, r.from_columns[0], r.to_table, r.to_columns[0])
         for r in meta.relationships if not r.declared}
declared = {(r.from_table, r.from_columns[0]) for r in meta.relationships if r.declared}

checks = [
    ("declared FK is reported as declared", ("main.account", "customer_id") in declared),
    ("txn.account_id -> account found", ("main.txn", "account_id", "main.account", "account_id") in found),
    ("account.currency_code -> currency found (despite 1 orphan)",
     ("main.account", "currency_code", "main.currency", "currency_code") in found),
    ("junk.account_id rejected (values do not exist)",
     ("main.junk", "account_id", "main.account", "account_id") not in found),
    ("declared FK not guessed again",
     ("main.account", "customer_id", "main.customer", "customer_id") not in found),
    ("exactly 2 inferred", len(found) == 2),
]
failed = 0
for label, ok in checks:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(checks) - failed} of {len(checks)} passed")
raise SystemExit(1 if failed else 0)
