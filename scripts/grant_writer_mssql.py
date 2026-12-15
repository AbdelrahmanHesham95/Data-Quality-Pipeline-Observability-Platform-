"""Let the SQL Server write login create its own schemas (stg_..., curated, ...) in the lab database. Run it once.

Run:  docker compose exec app python -m scripts.grant_writer_mssql

It connects as the administrator (sa), gives the write login two database rights (CREATE SCHEMA and CREATE TABLE), and
then proves it: it acts as the write login, makes a test schema and table, and removes them again. It is safe to run
twice. The login keeps no right on anything it did not create, and it still cannot read the tables of other schemas.
"""
import os
import sys

import pyodbc

HOST = os.environ["MSSQL_HOST"]
PORT = os.environ.get("MSSQL_PORT", "1433")
DB = os.environ.get("MSSQL_DB", "BankDemo")
WRITER = os.environ.get("MSSQL_WRITER_USER", "dq_writer")
PROBE = "stg_probe_grant"


def connect() -> pyodbc.Connection:
    conn_str = (f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={HOST},{PORT};DATABASE={DB};UID=sa;"
                f"PWD={os.environ['MSSQL_SA_PASSWORD']};TrustServerCertificate=yes;")
    return pyodbc.connect(conn_str, autocommit=True, timeout=10)


def main() -> int:
    conn = connect()
    cur = conn.cursor()
    if not cur.execute("SELECT 1 FROM sys.database_principals WHERE name = ?", WRITER).fetchone():
        print(f"The login {WRITER} is not a user of the database {DB}. Nothing was changed.")
        return 1
    cur.execute(f"GRANT CREATE SCHEMA TO [{WRITER}]")
    cur.execute(f"GRANT CREATE TABLE TO [{WRITER}]")
    print(f"granted CREATE SCHEMA and CREATE TABLE in {DB} to {WRITER}")
    try:
        cur.execute(f"EXECUTE AS USER = '{WRITER}'")
        try:
            cur.execute(f"CREATE SCHEMA [{PROBE}]")
            cur.execute(f"CREATE TABLE [{PROBE}].[t] (a INT)")
            cur.execute(f"INSERT INTO [{PROBE}].[t] VALUES (1)")
            cur.execute(f"DROP TABLE [{PROBE}].[t]")
            cur.execute(f"DROP SCHEMA [{PROBE}]")
        finally:
            cur.execute("REVERT")
    except pyodbc.Error as exc:
        print("PROOF FAILED: " + " ".join(str(exc).split())[:200])
        return 1
    print(f"proof: {WRITER} made a schema and a table in {DB}, wrote a row, and removed them")
    print("GRANT OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
