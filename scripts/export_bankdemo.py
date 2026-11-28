"""Export BankDemo to files you can open on your own computer.

Usage: python -m scripts.export_bankdemo              (SQL Server, the default)
       python -m scripts.export_bankdemo postgresql
       python -m scripts.export_bankdemo oracle

It reads every table and view of the schemas core, ref and lab with the read-only login and writes, in
output/bankdemo_export/ (the output folder of the project):

    core.customer.csv, core.account.csv, ...   one CSV file for each table and view (opens in Excel)
    bankdemo.xlsx                              the same data, one sheet for each table and view
and next to that folder:
    bankdemo_export.zip                        both of the above in one file

lab.answer_key lists the 15 planted defects and how many rows each one has. Nothing in the database is changed.
"""
from __future__ import annotations

import csv
import os
import shutil
import sys
from datetime import date, datetime
from decimal import Decimal

from openpyxl import Workbook
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

SCHEMAS = ("core", "ref", "lab")
FOLDER = os.path.join("output", "bankdemo_export")


def _cell(value):
    """A value in the form a CSV file and an Excel cell can hold."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "<binary>"
    return value


def objects(engine: Engine) -> list[tuple[str, str]]:
    """[(schema, name)] of every table and view in the lab schemas, tables first."""
    insp = inspect(engine)
    found = []
    for schema in SCHEMAS:
        try:
            names = sorted(insp.get_table_names(schema=schema), key=str.lower) + sorted(insp.get_view_names(schema=schema), key=str.lower)
        except Exception:
            names = []
        found += [(schema, n) for n in names]
    return found


def export(engine: Engine, folder: str = FOLDER) -> list[tuple[str, int]]:
    """Write the CSV files and the workbook. Returns [(schema.name, rows)]."""
    shutil.rmtree(folder, ignore_errors=True)               # an older export is replaced, nothing else is touched
    os.makedirs(folder)
    prep = engine.dialect.identifier_preparer
    book = Workbook(write_only=True)
    done = []
    for schema, name in objects(engine):
        label = f"{schema}.{name}"
        source = f"{prep.quote_schema(schema)}.{prep.quote(name)}"
        sheet = book.create_sheet(label[:31])
        count = 0
        with engine.connect() as conn, open(os.path.join(folder, f"{label}.csv"), "w", newline="", encoding="utf-8-sig") as handle:
            result = conn.execute(text(f"SELECT * FROM {source}"))
            writer = csv.writer(handle)
            header = list(result.keys())
            writer.writerow(header)
            sheet.append(header)
            for row in result:
                values = [_cell(v) for v in row]
                writer.writerow(["" if v is None else (v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat() if isinstance(v, date) else v) for v in values])
                sheet.append(values)
                count += 1
        done.append((label, count))
    book.save(os.path.join(folder, "bankdemo.xlsx"))
    shutil.make_archive(folder.rstrip("/\\"), "zip", folder)
    return done


def main() -> int:
    from scripts.check_databases import engines_from_environment          # builds the engines from the .env settings
    kind = sys.argv[1] if len(sys.argv) > 1 else "mssql"
    if kind not in ("mssql", "postgresql", "oracle"):
        print("Choose mssql, postgresql or oracle.")
        return 2
    readers, _, skipped = engines_from_environment([kind])
    if kind not in readers:
        print("\n".join(skipped) or f"{kind} is not available")
        return 2
    done = export(readers[kind])
    if not done:
        print("No tables found in the schemas core, ref and lab. Run the seed for this database first.")
        return 1
    for label, count in done:
        print(f"  {label:<24}{count:>8} rows")
    print(f"\nexported {len(done)} tables and views from {kind}")
    print(f"folder: {FOLDER}   zip: {FOLDER}.zip")
    return 0


if __name__ == "__main__":
    sys.exit(main())
