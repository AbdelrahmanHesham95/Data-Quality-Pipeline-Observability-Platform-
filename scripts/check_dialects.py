"""Self-test for the database-neutral code. Needs no database server.

It writes the SQL of every check, the profile and the relationship test for SQL Server, PostgreSQL and
Oracle WITHOUT connecting, and looks at the text; it also runs the catalog readers on a stand-in.

Usage: python -m scripts.check_dialects
"""
from unittest import mock

from sqlalchemy import create_engine, create_mock_engine
from sqlalchemy.dialects import mssql, oracle, postgresql
from sqlalchemy.pool import StaticPool

from src.checks.definition import load_checks
from src.checks.sqlgen import build_queries
from src.inspector import oracle_extras, postgres_extras
from src.inspector.extras_common import _lower_if_plain, read_extras
from src.inspector.model import Column, DatabaseMeta, Table
from src.inspector.portable import is_excluded, oracle_maintained_schemas
from src.inspector.profile import _kind, _source
from src.inspector.relationships import Candidate, measure_overlap
from src.results.store import ResultStore

results = []


def check(label, ok):
    results.append((label, bool(ok)))


def sql(statement, dialect):
    return " ".join(str(statement.compile(dialect=dialect)).split())


pack = load_checks("src/checks/packs/bankdemo.yml")
DIALECTS = {"mssql": mssql.dialect(), "postgresql": postgresql.dialect(), "oracle": oracle.dialect()}

# ---- 1. the SQL of every check, written for each database
texts = {name: [] for name in DIALECTS}
for check_def in pack:
    queries = build_queries(check_def, key_columns=["id"] if check_def.table else [])
    if queries is None:
        continue
    for name, dialect in DIALECTS.items():
        for part in (queries.total, queries.failed, queries.sample):
            if part is not None:
                texts[name].append(sql(part, dialect))
check("all 15 SQL-based checks can be written for all three databases", all(len(v) >= 45 for v in texts.values()))
check("SQL Server limits rows with TOP", any("SELECT TOP" in t for t in texts["mssql"]))
check("PostgreSQL limits rows with LIMIT", any(" LIMIT " in t for t in texts["postgresql"]))
check("Oracle limits rows with FETCH FIRST", any("FETCH FIRST" in t for t in texts["oracle"]) and not any(" LIMIT " in t for t in texts["oracle"]))
check("Oracle selects without a table from DUAL", all("FROM DUAL" in t for t in texts["oracle"] if t.startswith("SELECT (") or t.startswith("SELECT CASE")))
check("Oracle never writes AS before the alias of a sub-query (Oracle refuses it)",
      any(") d ON" in t for t in texts["oracle"]) and not any(") AS d ON" in t or ") AS anon_2" in t for t in texts["oracle"])
      and any(") AS d ON" in t for t in texts["postgresql"]))
check("no database gets a value in the SELECT list of the exists test (SELECT 1, not SELECT :param)",
      not any("SELECT :param_1 AS" in t for v in texts.values() for t in v))

# ---- 2. names are quoted only when the database needs it
def never_connects(*args, **kwargs):          # engines that only know their database's spelling, never connect
    raise AssertionError("this test must not connect")


oracle_engine = create_mock_engine("oracle+oracledb://", never_connects)
pg_engine = create_mock_engine("postgresql+psycopg2://", never_connects)
ms_engine = create_mock_engine("mssql+pyodbc://", never_connects)
plain = Table("core", "customer", columns=[Column("email", "varchar2(120)", "string")])
check("Oracle: lower-case names are written without quotes (they mean the UPPER CASE names)",
      _source(oracle_engine, plain, None) == "core.customer t")
check("Oracle: the first N rows of a table", "FETCH FIRST 100 ROWS ONLY" in _source(oracle_engine, plain, 100))
check("PostgreSQL: a mixed-case name keeps its quotes",
      _source(pg_engine, Table("core", "Customer"), None) == 'core."Customer" t')
check("SQL Server: a reserved word is put in brackets", _source(ms_engine, Table("core", "transaction"), None) == "core.[transaction] t")
check("SQL Server: the first N rows of a table", _source(ms_engine, plain, 5) == "(SELECT TOP (5) * FROM core.customer) t")
parent = Table("ref", "currency", columns=[Column("currency_code", "char(3)", "string")], primary_key=["currency_code"])
child = Table("core", "account", columns=[Column("currency_code", "char(3)", "string")])
statement = []
fake = mock.MagicMock()
fake.dialect = oracle_engine.dialect
fake.connect.return_value.__enter__.return_value.execute.side_effect = lambda s: (statement.append(str(s)), mock.MagicMock(one=lambda: (1, 1)))[1]
measure_overlap(fake, Candidate(child, "currency_code", parent, "currency_code", 1.0))
check("Oracle: the relationship test uses unquoted names", "FROM core.account c LEFT JOIN ref.currency p ON p.currency_code = c.currency_code" in statement[0])

# ---- 3. columns that cannot be counted as distinct values
check("a CLOB column gets no statistics, a UUID column gets no MIN/MAX, an ordinary column gets all",
      [_kind(Column("a", "clob", "string")), _kind(Column("b", "uuid", "string")), _kind(Column("c", "varchar2(10)", "string")),
       _kind(Column("d", "blob", "binary")), _kind(Column("e", "bit", "boolean"))] == ["none", "distinct", "all", "none", "distinct"])

# ---- 4. system schemas
check("PostgreSQL system schemas are skipped", is_excluded("pg_catalog", "postgresql") and not is_excluded("core", "postgresql"))
check("Oracle system users are skipped, in any case", is_excluded("SYS", "oracle") and is_excluded("xdb", "oracle") and not is_excluded("CORE", "oracle"))
check("the tool's own dq schema is never scanned", is_excluded("DQ", "oracle") and is_excluded("dq", "postgresql"))
check("when Oracle cannot be asked for its system users, the fixed list is used instead",
      oracle_maintained_schemas(create_engine("sqlite://")) == ())

# ---- 5. the catalog readers: errors never stop a scan, Oracle's upper case is turned to lower case
stand_in = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
meta = DatabaseMeta("x", "oracle", tables=[Table("core", "account", columns=[Column("status", "varchar2(10)", "string")])])
queries = {
    "version": "SELECT 'Oracle Database 23ai Free' AS version",
    "routines": "SELECT 'CORE' AS schema_name, 'USP_CLOSE' AS name, 'procedure' AS kind",
    "triggers": "SELECT 1 FROM no_such_table",
    "sequences": "SELECT 'CORE' AS schema_name WHERE 1 = 0",
    "checks": "SELECT 'CORE' AS schema_name, 'ACCOUNT' AS table_name, 'CK_TYPE' AS name, 'type IN (1)' AS definition",
    "uniques": "SELECT 'CORE' AS schema_name, 'ACCOUNT' AS table_name, 'UQ_A' AS name, 'STATUS' AS column_name, 1 AS position",
    "comments": "SELECT 'CORE' AS schema_name, 'ACCOUNT' AS table_name, 'STATUS' AS column_name, 'the state' AS \"comment\"",
    "row_counts": "SELECT 'CORE' AS schema_name, 'ACCOUNT' AS table_name, 3000 AS row_count",
}
failed = read_extras(stand_in, meta, queries, normalize_names=True)
t = meta.table("core.account")
check("a catalog query that fails is reported and skipped", failed == ["triggers"] and meta.version.startswith("Oracle"))
check("Oracle's upper-case names match the names the scan already has",
      meta.routines[0].name == "usp_close" and t.check_constraints[0].name == "ck_type" and t.unique_constraints == [["status"]]
      and t.columns[0].comment == "the state" and t.row_count == 3000)
check("only plain upper-case names are changed, mixed-case names stay", _lower_if_plain("CORE") == "core" and _lower_if_plain("MyTable") == "MyTable")
check("both catalog readers ask for the same seven facts as SQL Server",
      set(oracle_extras.QUERIES) == set(postgres_extras.QUERIES) == {"version", "routines", "triggers", "sequences", "checks", "uniques", "comments", "row_counts"})

# ---- 6. results cannot be saved in an Oracle schema that does not exist
store = ResultStore(oracle_engine, schema="dq")
with mock.patch("src.results.store.inspect") as fake_inspect:
    fake_inspect.return_value.has_schema.return_value = False
    try:
        store.create()
        message = ""
    except RuntimeError as exc:
        message = str(exc)
check("Oracle: a missing dq user is explained instead of a CREATE SCHEMA error", "a schema is a user" in message)

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{sum(ok for _, ok in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok in results) else 1)
