"""Back up BankDemo (SQL Server) into one file that keeps everything as it is.

Usage: python -m scripts.backup_bankdemo

The backup holds all tables with their data, the keys, the declared relationships, the view, the procedure
and the trigger. Anyone with SQL Server can restore it. It is written inside the SQL Server container, in
/var/opt/mssql/data/BankDemo.bak, and then copied to your project folder with:

    docker compose cp mssql:/var/opt/mssql/data/BankDemo.bak output/BankDemo.bak

It connects as the SQL Server administrator (the sa login of the lab). Nothing in the database is changed.
"""
from __future__ import annotations

import os
import re
import sys

import pyodbc

BACKUP_FILE = "/var/opt/mssql/data/BankDemo.bak"           # a path inside the SQL Server container


def main() -> int:
    missing = [n for n in ("MSSQL_HOST", "MSSQL_SA_PASSWORD") if not os.environ.get(n)]
    if missing:
        print("These settings are missing in the container: " + ", ".join(missing))
        return 2
    database = os.environ.get("MSSQL_DB", "BankDemo")
    if not re.fullmatch(r"[A-Za-z0-9_]+", database):
        print(f"The database name '{database}' has characters this script does not accept.")
        return 2
    conn_str = ("DRIVER={ODBC Driver 18 for SQL Server};"
                f"SERVER={os.environ['MSSQL_HOST']},{os.environ.get('MSSQL_PORT', '1433')};"
                f"DATABASE=master;UID=sa;PWD={os.environ['MSSQL_SA_PASSWORD']};TrustServerCertificate=yes;")
    try:
        conn = pyodbc.connect(conn_str, autocommit=True, timeout=10)
    except pyodbc.Error as exc:
        print("Cannot connect to SQL Server: " + " ".join(str(exc).split())[:120].replace(os.environ["MSSQL_SA_PASSWORD"], "***"))
        return 1
    cursor = conn.cursor()
    for label, sql in (("backing up", f"BACKUP DATABASE [{database}] TO DISK = N'{BACKUP_FILE}' WITH INIT, COPY_ONLY"),
                       ("checking the backup file", f"RESTORE VERIFYONLY FROM DISK = N'{BACKUP_FILE}'")):
        print(f"{label}...")
        cursor.execute(sql)
        while cursor.nextset():                              # drain the messages SQL Server sends
            pass
    conn.close()
    print(f"\nbackup of {database} written and checked, inside the SQL Server container: {BACKUP_FILE}")
    print("Copy it to your project folder:  docker compose cp mssql:" + BACKUP_FILE + " output/BankDemo.bak")
    return 0


if __name__ == "__main__":
    sys.exit(main())
