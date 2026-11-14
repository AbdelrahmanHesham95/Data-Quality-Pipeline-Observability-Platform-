"""Build the BankDemo lab inside Oracle Free: users, tables, data, rights.

Usage: python -m scripts.seed_oracle

Runs as SYSTEM, the administrator of the Oracle container (password: ORACLE_ADMIN_PASSWORD).
It can be run again at any time: the lab tables are dropped and rebuilt, the users stay.
In Oracle a schema is a user, so this creates:
    CORE, REF, LAB   schema-only users that own the lab tables (nobody logs in as them)
    DQ               the writer: owns the dq schema and may create tables only there
    DQ_READER        the reader: may read, and change nothing
"""
from __future__ import annotations

import os
import re
import sys
import time

from sqlalchemy import text

from src.connectors.oracle import make_engine
from src.lab.bankdemo import SCHEMAS, extra_objects, make_bankdemo


def wait_for_oracle(admin_password: str, tries: int = 90):
    for attempt in range(1, tries + 1):
        try:
            engine = make_engine(user="system", password=admin_password)
            with engine.connect() as conn:
                conn.execute(text("SELECT 1 FROM dual"))
            return engine
        except Exception as exc:
            print(f"waiting for Oracle ({attempt}/{tries}): {' '.join(str(exc).split())[:70]}")
            time.sleep(4)
    sys.exit("Oracle did not become ready in time. Look at: docker compose logs oracle")


def main() -> int:
    needed = ["ORACLE_ADMIN_PASSWORD", "ORACLE_READER_PASSWORD", "ORACLE_WRITER_PASSWORD"]
    missing = [n for n in needed if not os.environ.get(n)]
    if missing:
        print("These settings are missing in the container: " + ", ".join(missing))
        return 2
    for name in needed[1:]:
        if not re.fullmatch(r"[A-Za-z0-9_#$]+", os.environ[name]):
            print(f"{name} may only hold letters, digits and _ # $ (Oracle needs it inside quotes)")
            return 2
    engine = wait_for_oracle(os.environ["ORACLE_ADMIN_PASSWORD"])
    reader = os.environ.get("ORACLE_READER_USER", "dq_reader").upper()
    writer = os.environ.get("ORACLE_WRITER_USER", "dq").upper()

    def run(sql: str) -> None:
        with engine.begin() as conn:
            conn.execute(text(sql))

    with engine.connect() as conn:
        users = {r[0] for r in conn.execute(text("SELECT username FROM all_users"))}
    for schema in SCHEMAS:
        if schema.upper() not in users:
            run(f"CREATE USER {schema} NO AUTHENTICATION DEFAULT TABLESPACE users QUOTA UNLIMITED ON users")
    for user, password, rights in ((writer, os.environ["ORACLE_WRITER_PASSWORD"], "CREATE SESSION, CREATE TABLE"),
                                   (reader, os.environ["ORACLE_READER_PASSWORD"], "CREATE SESSION, SELECT ANY TABLE")):
        if user not in users:
            run(f'CREATE USER {user} IDENTIFIED BY "{password}" DEFAULT TABLESPACE users QUOTA UNLIMITED ON users')
        else:
            run(f'ALTER USER {user} IDENTIFIED BY "{password}"')
        run(f"GRANT {rights} TO {user}")
    print("building the lab tables and loading the data (a few seconds)...")
    for table, count in make_bankdemo(engine).items():
        print(f"  {table:<18}{count:>8} rows")
    for label, sql in extra_objects(engine):
        try:
            run(sql)
            print(f"  created {label}")
        except Exception as exc:                                  # optional: the lab works without them
            print(f"  skipped {label}: {' '.join(str(getattr(exc, 'orig', exc)).split())[:100]}")
    with engine.connect() as conn:
        names = [r[0] for r in conn.execute(text(
            "SELECT owner || '.' || table_name FROM all_tables WHERE owner IN ('CORE', 'REF', 'LAB')"))]
        names += [r[0] for r in conn.execute(text("SELECT owner || '.' || view_name FROM all_views WHERE owner = 'CORE'"))]
    for name in names:
        run(f"GRANT SELECT ON {name} TO {reader}")               # the reader sees exactly the lab objects
    for schema in SCHEMAS:
        try:
            run(f"BEGIN DBMS_STATS.GATHER_SCHEMA_STATS(ownname => '{schema.upper()}'); END;")   # row counts
        except Exception as exc:
            print(f"  could not gather statistics for {schema}: {' '.join(str(getattr(exc, 'orig', exc)).split())[:80]}")
    print("Oracle seed finished")
    return 0


if __name__ == "__main__":
    sys.exit(main())
