"""Connect as the tool's logins to one lab database and print what each can do.

Usage: python -m scripts.ping_database postgresql
       python -m scripts.ping_database oracle
(SQL Server has its own: python -m scripts.ping_mssql)
"""
import sys

from sqlalchemy import literal_column, select, text
from sqlalchemy.exc import DBAPIError

from src.connectors import oracle, postgres
from src.inspector.scan import scan

KINDS = {"postgresql": postgres, "oracle": oracle}


def main(kind: str) -> int:
    module = KINDS[kind]
    reader = module.make_engine()
    with reader.connect() as conn:
        conn.execute(select(literal_column("1")))
    meta = scan(reader, "BankDemo")
    print(f"{meta.dialect}: {meta.version.splitlines()[0][:80] if meta.version else '(version unknown)'}")
    print(f"schemas: {', '.join(meta.schemas)}\n\ntables and row counts (from the database statistics)")
    for t in meta.tables:
        print(f"  {t.full_name:<26}{t.kind:<7}{'' if t.row_count is None else t.row_count:>8}")
    with reader.connect() as conn:
        key = conn.execute(text("SELECT check_name, table_name, expected_count FROM lab.answer_key "
                                "ORDER BY table_name, check_name")).all()
    print(f"\nplanted defects (the answer key): {len(key)} defects, {sum(k[2] for k in key)} rows")

    print("\nthe reader must not be able to create anything")
    try:
        with reader.begin() as conn:
            conn.execute(text("CREATE TABLE dq.reader_must_not (id INTEGER)"))
        print("  PROBLEM: the reader could create a table")
        return 1
    except DBAPIError:
        print("  blocked, as expected")

    writer = module.make_writer_engine()
    print("\nthe writer may create tables in dq only")
    with writer.begin() as conn:
        conn.execute(text("CREATE TABLE dq.ping_test (id INTEGER)"))
        conn.execute(text("INSERT INTO dq.ping_test (id) VALUES (1)"))
        rows = conn.execute(text("SELECT COUNT(*) FROM dq.ping_test")).scalar()
        conn.execute(text("DROP TABLE dq.ping_test"))
    print(f"  created, filled ({rows} row) and dropped dq.ping_test: ok")
    try:
        with writer.begin() as conn:
            conn.execute(text("CREATE TABLE core.not_allowed (id INTEGER)"))
        print("  PROBLEM: the writer could create a table in core")
        return 1
    except DBAPIError:
        print("  creating a table in core is blocked, as expected")
    print("\nOK")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in KINDS:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
