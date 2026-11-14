"""Build the BankDemo lab inside PostgreSQL: database, logins, schemas, tables, data, rights.

Usage: python -m scripts.seed_postgres

Runs as the PostgreSQL administrator of the container (the login inside OPS_DSN). It can be run
again at any time: the lab tables are dropped and rebuilt, the logins and the dq schema stay.
Creates:
    database  bankdemo
    dq_reader read-only on core, ref, lab and dq (it changes nothing)
    dq_writer owns the schema dq and may create tables only there
"""
from __future__ import annotations

import os
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from src.lab.bankdemo import SCHEMAS, extra_objects, make_bankdemo

DATABASE = os.environ.get("PG_DB", "bankdemo")


def main() -> int:
    needed = ["OPS_DSN", "PG_READER_USER", "PG_READER_PASSWORD", "PG_WRITER_USER", "PG_WRITER_PASSWORD"]
    missing = [n for n in needed if not os.environ.get(n)]
    if missing:
        print("These settings are missing in the container: " + ", ".join(missing))
        return 2
    admin_url = make_url(os.environ["OPS_DSN"])
    reader, writer = os.environ["PG_READER_USER"], os.environ["PG_WRITER_USER"]

    admin = create_engine(admin_url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        for role, password in ((reader, os.environ["PG_READER_PASSWORD"]), (writer, os.environ["PG_WRITER_PASSWORD"])):
            exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": role}).first()
            verb = "ALTER" if exists else "CREATE"
            conn.exec_driver_sql(f'{verb} ROLE "{role}" LOGIN PASSWORD %s', (password,))
        if not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": DATABASE}).first():
            conn.execute(text(f'CREATE DATABASE "{DATABASE}"'))
            print(f"created database {DATABASE}")
    admin.dispose()

    engine = create_engine(admin_url.set(database=DATABASE))
    with engine.begin() as conn:
        for schema in SCHEMAS:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
        conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS dq AUTHORIZATION "{writer}"'))
    print("building the lab tables and loading the data (a few seconds)...")
    for table, count in make_bankdemo(engine).items():
        print(f"  {table:<18}{count:>8} rows")
    for label, sql in extra_objects(engine):
        try:
            with engine.begin() as conn:
                conn.execute(text(sql))
            print(f"  created {label}")
        except Exception as exc:                                  # optional: the lab works without them
            print(f"  skipped {label}: {' '.join(str(exc).split())[:100]}")
    with engine.begin() as conn:
        for schema in (*SCHEMAS, "dq"):
            conn.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{reader}"'))
        for schema in SCHEMAS:
            conn.execute(text(f'GRANT SELECT ON ALL TABLES IN SCHEMA "{schema}" TO "{reader}"'))
        # tables the writer creates in dq later are readable by the reader too
        conn.execute(text(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{writer}" IN SCHEMA dq GRANT SELECT ON TABLES TO "{reader}"'))
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("ANALYZE"))                           # fills in the row counts
    print("PostgreSQL seed finished")
    return 0


if __name__ == "__main__":
    sys.exit(main())
