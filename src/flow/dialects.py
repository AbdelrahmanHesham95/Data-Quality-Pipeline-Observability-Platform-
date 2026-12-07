"""What differs between the four databases, written down in one place.

PostgreSQL, SQL Server, Oracle and Teradata can each be a source (read) and a target (written). SQLAlchemy hides
most differences; this file holds the rest:

    KINDS, DEFAULT_PORT      the four database types and their usual ports
    UNTESTED                 the types this tool was written for but could not be tried on a real server here
    system_schemas           the schemas that belong to the database engine itself (never offered for copying)
    @compiles rules          the column types that need a nicer spelling on a given database, for example an
                             Oracle text column must always have a length, and a SQL Server TEXT type is old
    ensure_schema            create a schema (on Oracle a user, on Teradata a database) or say how to get one
    write_test               prove that a login may create, fill and drop a table in a schema
    explain                  a database error in plain words

Rules this file follows (the same as src/ui/connection.py): a message never holds a password and never shows a raw
driver error when a plain sentence can say the same.
"""
from __future__ import annotations

from sqlalchemy import Column, Integer, MetaData, Table, inspect, text
from sqlalchemy import types as T
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.schema import CreateSchema

from src.inspector.portable import SYSTEM_SCHEMAS
from src.ui.connection import friendly_error

KINDS = {"PostgreSQL": "postgresql", "SQL Server": "mssql", "Oracle": "oracle", "Teradata": "teradata"}
KIND_LABEL = {kind: label for label, kind in KINDS.items()}
DEFAULT_PORT = {"postgresql": 5432, "mssql": 1433, "oracle": 1521, "teradata": 1025}
DATABASE_LABEL = {"postgresql": "Database name", "mssql": "Database name",
                  "oracle": "Service name (FREEPDB1 for Oracle Free)",
                  "teradata": "Default database (optional)"}
SCHEMA_WORD = {"postgresql": "schema", "mssql": "schema", "oracle": "schema (an Oracle user)",
                "teradata": "database (what other systems call a schema)"}
UNTESTED = {"teradata": "Teradata support was written from the driver's documentation and could not be tried on a "
                        "real Teradata system. It is meant to work, but test it on a copy first."}
DIALECT_TO_KIND = {"postgresql": "postgresql", "mssql": "mssql", "oracle": "oracle", "teradatasql": "teradata",
                   "sqlite": "sqlite"}

# Teradata keeps its own tables in these databases; they are never offered for copying.
SYSTEM_SCHEMAS["teradatasql"] = {
    "dbc", "sys_calendar", "sysudtlib", "sysbar", "sysadmin", "syslib", "sysspool", "systemfe", "sysjdbc", "sqlj",
    "td_sysfnlib", "td_sysxml", "td_sysgpl", "tdstats", "tdwm", "tdmaps", "tdqcd", "tdpuser", "tdbcmgmt", "tdsysflow",
    "tdaas_bar", "tdaas_dbcmgmt", "tdaas_tdbcmgmt1", "tdaas_tdbcmgmt2", "tdaas_tdwm", "tdaas_tdstats", "tdaas_maps",
    "tdaas_syslib", "tdaas_sysudtlib", "tdaas_sysadmin", "tdaas_sysspool", "tdaas_sqlj", "tdaas_sysjdbc",
    "tdaas_td_sysfnlib", "tdaas_systemfe", "tdaas_extusr", "extusr", "all", "default", "public", "crashdumps",
    "dbcmngr", "locklogshredder", "sysuif", "td_server_db", "td_sysfnlib", "tdqcd", "tdrowsecuritylogging",
    "tdpuser", "sysuif", "syslib", "sqlj", "console", "external_ap", "sys_calendar"}


def kind_of(engine: Engine) -> str:
    """'postgresql', 'mssql', 'oracle', 'teradata' (or 'sqlite' in the self-tests) for an engine."""
    return DIALECT_TO_KIND.get(engine.dialect.name, engine.dialect.name)


# ---- column types that need a nicer spelling -----------------------------------------------------------

ORACLE_TEXT_LIMIT = 4000                    # the longest VARCHAR2 Oracle allows in its standard setup


def _oracle_text(el, national: bool) -> str:
    length = getattr(el, "length", None)
    if not length:
        return f"VARCHAR2({ORACLE_TEXT_LIMIT})"          # Oracle refuses a VARCHAR2 without a length
    if length > ORACLE_TEXT_LIMIT:
        return "CLOB"
    return f"VARCHAR2({length} CHAR)"


@compiles(T.String, "oracle")
def _oracle_string(el, compiler, **kw):
    return _oracle_text(el, False)


@compiles(T.Unicode, "oracle")
def _oracle_unicode(el, compiler, **kw):
    return _oracle_text(el, True)


@compiles(T.Boolean, "oracle")
def _oracle_boolean(el, compiler, **kw):
    return "NUMBER(1)"                                    # older Oracle versions have no BOOLEAN


@compiles(T.DateTime, "oracle")
def _oracle_datetime(el, compiler, **kw):
    return "TIMESTAMP"                                    # the Oracle DATE type drops fractions of a second


@compiles(T.DateTime, "mssql")
def _mssql_datetime(el, compiler, **kw):
    return "DATETIME2(6)"                                 # DATETIME rounds to 3 milliseconds


@compiles(T.Text, "mssql")
def _mssql_text(el, compiler, **kw):
    return "VARCHAR(max)"                                 # the TEXT type is deprecated and cannot be compared


@compiles(T.UnicodeText, "mssql")
def _mssql_unicode_text(el, compiler, **kw):
    return "NVARCHAR(max)"


@compiles(T.LargeBinary, "mssql")
def _mssql_binary(el, compiler, **kw):
    return "VARBINARY(max)"


# ---- schemas ------------------------------------------------------------------------------------------

class SchemaError(RuntimeError):
    """A schema cannot be created or used. The message is in plain words and says what to do."""


def schema_exists(engine: Engine, name: str) -> bool:
    kind = kind_of(engine)
    with engine.connect() as conn:
        if kind == "oracle":
            return conn.execute(text("SELECT COUNT(*) FROM all_users WHERE username = :n"),
                                {"n": name.upper()}).scalar_one() > 0
        if kind == "teradata":
            return conn.execute(text("SELECT COUNT(*) FROM dbc.databasesV WHERE DatabaseName = :n"),
                                {"n": name}).scalar_one() > 0
    return name.lower() in {s.lower() for s in inspect(engine).get_schema_names()}


def dba_script(kind: str, schemas: list[str], login: str) -> str:
    """The statements an administrator runs once so that this login may fill the given schemas."""
    lines = []
    if kind == "oracle":
        for name in schemas:
            lines += [f"CREATE USER {name} NO AUTHENTICATION;", f"ALTER USER {name} QUOTA UNLIMITED ON USERS;"]
        lines.append(f"GRANT CREATE ANY TABLE, CREATE ANY INDEX, DROP ANY TABLE, INSERT ANY TABLE, SELECT ANY TABLE, "
                     f"DELETE ANY TABLE TO {login};")
    elif kind == "teradata":
        for name in schemas:
            lines.append(f"CREATE DATABASE {name} FROM {login} AS PERM = 1000000000;")
        lines.append("-- the login needs CREATE TABLE, DROP TABLE, INSERT, SELECT and DELETE on these databases")
    elif kind == "mssql":
        lines += [f"CREATE SCHEMA {name};" for name in schemas]
        lines.append(f"-- give {login} CREATE TABLE on the database and CONTROL on these schemas")
    else:
        lines += [f"CREATE SCHEMA {name};" for name in schemas]
        lines.append(f"-- give {login} CREATE and USAGE on the database or on these schemas")
    return "\n".join(lines)


def ensure_schema(engine: Engine, name: str, login: str = "") -> bool:
    """Make sure the schema exists. True when it was created now, False when it was there. SchemaError otherwise."""
    kind = kind_of(engine)
    if kind == "sqlite":
        return False                                       # the self-tests attach their schemas
    if schema_exists(engine, name):
        return False
    try:
        with engine.begin() as conn:
            if kind == "oracle":
                conn.execute(text(f"CREATE USER {name} NO AUTHENTICATION"))
                conn.execute(text(f"ALTER USER {name} QUOTA UNLIMITED ON USERS"))
            elif kind == "teradata":
                owner = login or str(conn.execute(text("SELECT USER")).scalar_one())
                conn.execute(text(f"CREATE DATABASE {name} FROM {owner} AS PERM = 1000000000"))
            else:
                conn.execute(CreateSchema(name))
        return True
    except Exception as exc:
        word = SCHEMA_WORD.get(kind, "schema").split(" ")[0]
        raise SchemaError(f"the {word} '{name}' does not exist and this login may not create it. "
                          f"Ask an administrator to run: {dba_script(kind, [name], login or 'the_login')}  "
                          f"({_flat(exc)[:120]})") from exc


def _flat(exc) -> str:
    return " ".join(str(getattr(exc, "orig", exc)).split())


def explain(exc: Exception, kind: str = "", secret: str = "") -> str:
    """A database problem in plain words."""
    raw = _flat(exc)
    low = raw.lower()
    if secret:
        raw = raw.replace(secret, "***")
    if "ora-01950" in low or "ora-01031" in low or "ora-01918" in low or "ora-65096" in low or "ora-41900" in low:
        return ("Oracle says this login has no right to create tables there (a missing privilege or quota). "
                "Ask the administrator to run the script shown under the schema fields.")
    if "ora-00955" in low:
        return "A table with that name already exists in the schema."
    if "ora-00972" in low or "identifier is too long" in low:
        return "A table or column name is too long for this database."
    if kind == "teradata" and ("3524" in low or "3523" in low or "the user does not have" in low):
        return "Teradata says this login has no right to do that. Ask the administrator for CREATE TABLE and INSERT."
    if kind == "teradata" and ("3802" in low or "3807" in low):
        return "Teradata does not know that database or table."
    if "teradatasql" in low and ("no module" in low or "not found" in low):
        return "The Teradata driver (teradatasql) is not installed in this container."
    if "permission denied" in low or "create permission denied" in low or "insufficient privileges" in low:
        return "This login may not create tables there. Use a login with write rights, or ask for them."
    return friendly_error(exc, secret)


def write_test(engine: Engine, schema: str, login: str = "") -> tuple[bool, str]:
    """(True, "") when a table can be created, filled and dropped in the schema. Otherwise (False, plain words)."""
    kind = kind_of(engine)
    try:
        ensure_schema(engine, schema, login)
    except SchemaError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, explain(exc, kind)
    probe = Table("dq_write_probe", MetaData(), Column("n", Integer), schema=None if kind == "sqlite" else schema)
    try:
        with engine.begin() as conn:
            probe.drop(conn, checkfirst=True)
            probe.create(conn)
            conn.execute(probe.insert(), [{"n": 1}])
            probe.drop(conn)
        return True, ""
    except Exception as exc:
        return False, explain(exc, kind)
