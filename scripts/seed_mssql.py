"""Run every .sql file in mssql/seed (in name order) against SQL Server.

Usage: python -m scripts.seed_mssql
Files are split on lines that contain only GO, like sqlcmd does.
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

import pyodbc

SEED_DIR = Path("mssql/seed")


def connect(retries: int = 60) -> pyodbc.Connection:
    conn_str = (
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER={os.environ['MSSQL_HOST']},{os.environ.get('MSSQL_PORT', '1433')};"
        "DATABASE=master;UID=sa;"
        f"PWD={os.environ['MSSQL_SA_PASSWORD']};"
        "TrustServerCertificate=yes;"
    )
    for attempt in range(1, retries + 1):
        try:
            return pyodbc.connect(conn_str, autocommit=True, timeout=5)
        except pyodbc.Error as exc:
            print(f"waiting for SQL Server ({attempt}/{retries}): {str(exc)[:70]}")
            time.sleep(2)
    sys.exit("SQL Server did not become ready in time")


def split_batches(text: str) -> list[str]:
    parts = re.split(r"^\s*GO\s*$", text, flags=re.MULTILINE | re.IGNORECASE)
    return [p.strip() for p in parts if p.strip()]


def main() -> None:
    reader_password = os.environ["MSSQL_READER_PASSWORD"]
    writer_password = os.environ["MSSQL_WRITER_PASSWORD"]
    for path in sorted(SEED_DIR.glob("*.sql")):
        print(f"running {path.name}")
        text = (path.read_text(encoding="utf-8")
                .replace("__READER_PASSWORD__", reader_password)
                .replace("__WRITER_PASSWORD__", writer_password))
        conn = connect()  # new connection per file, so USE statements do not leak
        cursor = conn.cursor()
        for batch in split_batches(text):
            cursor.execute(batch)
            while cursor.nextset():  # drain any extra result sets
                pass
        conn.close()
    print("seed finished")


if __name__ == "__main__":
    main()
