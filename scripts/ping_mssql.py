"""Connect as the tool's two logins and print what each can do.

Usage: python -m scripts.ping_mssql
"""
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.connectors.mssql import make_engine, make_writer_engine

TABLES_SQL = text("""
    SELECT s.name AS schema_name, t.name AS table_name, SUM(p.rows) AS row_count
    FROM sys.tables AS t
    JOIN sys.schemas AS s ON s.schema_id = t.schema_id
    JOIN sys.partitions AS p ON p.object_id = t.object_id AND p.index_id IN (0, 1)
    GROUP BY s.name, t.name
    ORDER BY s.name, t.name
""")


def show_reader() -> None:
    engine = make_engine()
    with engine.connect() as conn:
        version = conn.execute(text("SELECT @@VERSION")).scalar()
        login, database = conn.execute(text("SELECT SUSER_SNAME(), DB_NAME()")).one()
        print(version.splitlines()[0])
        print(f"reader login: {login}   database: {database}\n")

        print("tables and row counts")
        for schema_name, table_name, row_count in conn.execute(TABLES_SQL):
            print(f"  {schema_name}.{table_name:<14} {row_count:>8}")

        print("\nplanted defects (the answer key)")
        key = conn.execute(text(
            "SELECT check_name, table_name, expected_count FROM lab.answer_key ORDER BY table_name, check_name"))
        for check_name, table_name, expected in key:
            print(f"  {table_name:<18} {check_name:<24} {expected:>5}")


def show_writer() -> None:
    engine = make_writer_engine()
    print("\nwriter login test")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE dq.ping_test (id INT)"))
        conn.execute(text("INSERT INTO dq.ping_test (id) VALUES (1)"))
        rows = conn.execute(text("SELECT COUNT(*) FROM dq.ping_test")).scalar()
        conn.execute(text("DROP TABLE dq.ping_test"))
    print(f"  created, filled ({rows} row) and dropped dq.ping_test: ok")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE core.not_allowed (id INT)"))
        print("  PROBLEM: the writer could create a table in core")
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE core.not_allowed"))
    except DBAPIError:
        print("  creating a table in core is blocked, as expected")


def main() -> None:
    show_reader()
    show_writer()


if __name__ == "__main__":
    main()
