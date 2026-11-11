"""Print the CREATE TABLE statements of the result tables for each database.
Needs no database. Shows that ONE definition becomes three dialects.

Usage: python -m scripts.show_store_ddl
"""
from sqlalchemy.dialects import mssql, oracle, postgresql
from sqlalchemy.schema import CreateTable

from src.results.schema import build_tables

for name, dialect in [("SQL Server", mssql.dialect()), ("PostgreSQL", postgresql.dialect()),
                      ("Oracle", oracle.dialect())]:
    print(f"==== {name}")
    for table in build_tables("dq"):
        print(str(CreateTable(table).compile(dialect=dialect)).strip())
        print()
