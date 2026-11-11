"""Self-test for the type mapping. Needs no database.

Usage: python -m scripts.check_types
"""
from src.inspector.generic_types import generic_type

CASES = [
    # (dialect, native type, expected generic type)
    ("mssql", "nvarchar(100)", "string"),
    ("mssql", "varchar(max)", "string"),
    ("mssql", "char(3)", "string"),
    ("mssql", 'varchar(10) collate "sql_latin1_general_cp1_ci_as"', "string"),
    ("mssql", 'nvarchar(100) collate "sql_latin1_general_cp1_ci_as"', "string"),
    ("mssql", "int", "integer"),
    ("mssql", "bigint", "integer"),
    ("mssql", "decimal(18, 2)", "decimal"),
    ("mssql", "money", "decimal"),
    ("mssql", "date", "date"),
    ("mssql", "datetime2(0)", "timestamp"),
    ("mssql", "datetimeoffset", "timestamp"),
    ("mssql", "bit", "boolean"),
    ("mssql", "varbinary(max)", "binary"),
    ("mssql", "uniqueidentifier", "string"),
    ("postgresql", "character varying(50)", "string"),
    ("postgresql", "integer", "integer"),
    ("postgresql", "numeric(10, 2)", "decimal"),
    ("postgresql", "double precision", "decimal"),
    ("postgresql", "timestamp without time zone", "timestamp"),
    ("postgresql", "boolean", "boolean"),
    ("postgresql", "bytea", "binary"),
    ("oracle", "varchar2(40)", "string"),
    ("oracle", "number(10, 0)", "integer"),
    ("oracle", "number(10, 2)", "decimal"),
    ("oracle", "number", "decimal"),
    ("oracle", "date", "timestamp"),
    ("oracle", "clob", "string"),
    ("mssql", "geography", "unknown"),
]

failed = 0
for dialect, native, expected in CASES:
    got = generic_type(native, dialect)
    ok = got == expected
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {dialect:<11} {native:<30} -> {got}"
          f"{'' if ok else '  (expected ' + expected + ')'}")

print(f"\n{len(CASES) - failed} of {len(CASES)} passed")
raise SystemExit(1 if failed else 0)
