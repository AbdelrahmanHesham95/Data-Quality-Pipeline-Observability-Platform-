"""Phase 14.6b check: a scan skips what the login cannot read, and one unreadable pair does not stop it.
Run:  docker compose exec app python -m scripts.check_access14"""
import sqlite3
import sys
import tempfile
import os

from sqlalchemy import create_engine

from src.inspector import relationships
from src.inspector.portable import unreadable_schemas
from src.inspector.scan import scan

passed = failed = 0


def check(label, ok, detail=""):
    global passed, failed
    print(f"  {'ok  ' if ok else 'FAIL'} {label}" + (f"   [{detail}]" if detail and not ok else ""))
    passed += bool(ok)
    failed += not ok


path = os.path.join(tempfile.mkdtemp(), "t.db")
con = sqlite3.connect(path)
con.executescript("""
CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE account (account_id INTEGER PRIMARY KEY, customer_id INTEGER);
INSERT INTO customer VALUES (1,'a'),(2,'b');
INSERT INTO account VALUES (10,1),(11,2),(12,1);
""")
con.commit()
con.close()
engine = create_engine(f"sqlite:///{path}")


class FakeDialect:
    name = "postgresql"


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, q):
        sql = str(q)
        assert "has_schema_privilege" in sql and "USAGE" in sql
        return [("cp13_curated",), ("Secret",)]


class FakeEngine:
    dialect = FakeDialect()

    def connect(self):
        return FakeConn()


class BrokenEngine(FakeEngine):
    def connect(self):
        raise RuntimeError("no catalog")


print("schemas the login cannot read")
check("on SQLite nothing is hidden", unreadable_schemas(engine) == ())
check("on PostgreSQL the schemas without USAGE are named, in lower case",
      unreadable_schemas(FakeEngine()) == ("cp13_curated", "secret"))
check("if the database cannot say, nothing is hidden", unreadable_schemas(BrokenEngine()) == ())

print("a scan with an unreadable pair")
found = scan(engine, "t").relationships
check("the relationship is found normally", any(r.from_table.endswith("account") and r.to_table.endswith("customer")
                                                for r in found), str(found))
real = relationships.measure_overlap


def refuse(engine_, c):
    raise PermissionError("permission denied for schema")


relationships.measure_overlap = refuse
try:
    meta2 = scan(engine, "t")
    check("the scan does not stop when a pair cannot be read", len(meta2.tables) == 2)
    check("that pair is simply left out", not [r for r in meta2.relationships if not r.declared])
finally:
    relationships.measure_overlap = real

print(f"\n{passed} of {passed + failed} checks passed")
sys.exit(1 if failed else 0)
