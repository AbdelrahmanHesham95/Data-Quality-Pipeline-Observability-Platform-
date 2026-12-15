"""Remove the output of a Move that was made inside the SQL Server lab database (BankDemo), so the lab is as it was.

Run:  docker compose exec app python -m scripts.drop_move_output_mssql

It connects as the administrator (sa) and drops only three schemas by name: curated, curated_reject and dq_load, with
the tables inside them. It first lists what it found and drops nothing if a schema holds a table that a Move would not
have made (so it never removes something else that happens to live there). The source tables (core, ref and the others)
are never touched. Safe to run twice: a schema that is already gone is skipped.
"""
import os
import sys

import pyodbc

HOST = os.environ["MSSQL_HOST"]
PORT = os.environ.get("MSSQL_PORT", "1433")
DB = os.environ.get("MSSQL_DB", "BankDemo")
SCHEMAS = {"curated": {"core_account", "core_customer", "core_loan", "core_transaction", "ref_currency", "ref_branch",
                       "core_branch"},
           "curated_reject": {"core_account", "core_customer", "core_loan", "core_transaction", "ref_currency", "ref_branch",
                              "core_branch"},
           "dq_load": {"load_log"}}


def main() -> int:
    conn_str = (f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={HOST},{PORT};DATABASE={DB};UID=sa;"
                f"PWD={os.environ['MSSQL_SA_PASSWORD']};TrustServerCertificate=yes;")
    cur = pyodbc.connect(conn_str, autocommit=True, timeout=10).cursor()
    found = {}
    for schema, allowed in SCHEMAS.items():
        if not cur.execute("SELECT 1 FROM sys.schemas WHERE name = ?", schema).fetchone():
            print(f"{schema}: not there, skipped")
            continue
        tables = [r[0] for r in cur.execute(
            "SELECT t.name FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id WHERE s.name = ?", schema)]
        strange = sorted(set(tables) - allowed)
        if strange:
            print(f"STOPPED: {schema} holds {', '.join(strange)}, which a Move would not have made. Nothing was dropped.")
            return 1
        found[schema] = tables
        print(f"{schema}: {len(tables)} table(s): {', '.join(sorted(tables)) or '-'}")
    for schema, tables in found.items():
        for table in tables:
            cur.execute(f"DROP TABLE [{schema}].[{table}]")
        cur.execute(f"DROP SCHEMA [{schema}]")
        print(f"dropped {schema}")
    left = [r[0] for r in cur.execute("SELECT name FROM sys.schemas WHERE name IN ('curated', 'curated_reject', 'dq_load')")]
    print("DROP OK" if not left else f"STILL THERE: {', '.join(left)}")
    return 0 if not left else 1


if __name__ == "__main__":
    sys.exit(main())
