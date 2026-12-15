"""Read the parts of a database that SQLAlchemy can read the same way everywhere.

That means schemas, tables, views, columns, primary keys, foreign keys,
unique constraints and indexes. Parts that differ per database (procedures,
triggers, sequences, comments, row counts) come in Step 3.3.
"""
from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from src.inspector.model import (Column, DatabaseMeta, ForeignKey, Index,
                                 Relationship, Table)

# Schemas that belong to the database engine itself, per database type.
SYSTEM_SCHEMAS = {
    "mssql": {"information_schema", "sys", "guest", "db_owner", "db_accessadmin",
              "db_securityadmin", "db_ddladmin", "db_backupoperator",
              "db_datareader", "db_datawriter", "db_denydatareader",
              "db_denydatawriter"},
    "postgresql": {"information_schema", "pg_catalog", "pg_toast"},
    # Oracle: a fixed list for when the database cannot be asked (see oracle_maintained_schemas)
    "oracle": {"sys", "system", "outln", "dbsnmp", "appqossys", "dbsfwuser", "ggsys", "gsmadmin_internal",
               "gsmcatuser", "gsmuser", "gsmrootuser", "remote_scheduler_agent", "sys$umf", "ctxsys",
               "mdsys", "olapsys", "ordsys", "ordplugins", "ordata", "si_informtn_schema", "xdb", "wmsys",
               "lbacsys", "dvsys", "dvf", "audsys", "anonymous", "xs$null", "oracle_ocm", "sysbackup",
               "sysdg", "syskm", "sysrac", "dip", "exfsys", "pdbadmin", "vecsys"},
}

# Schemas that hold this tool's own result tables. They are never scanned.
TOOL_SCHEMAS = {"dq"}

# A schema that starts like this is a staging area made by the guided flow (stg_<database>). A scan of a source skips
# it too, so a copy made earlier is not mistaken for part of the source. (The tool's own scan of a staging copy names
# the schema in keep_schemas, and then it is read.)
TOOL_PREFIXES = ("stg_",)


def is_excluded(schema: str, dialect: str, extra: tuple[str, ...] = (), keep: tuple[str, ...] = ()) -> bool:
    """True if a schema should be skipped (case does not matter). A schema named in keep is never skipped."""
    name = schema.lower()
    if name in {k.lower() for k in keep}:
        return False
    if name.startswith(TOOL_PREFIXES):
        return True
    skip = SYSTEM_SCHEMAS.get(dialect, set()) | TOOL_SCHEMAS | set(extra)
    return name in {s.lower() for s in skip}


def unreadable_schemas(engine: Engine) -> tuple[str, ...]:
    """PostgreSQL only: the schemas this login has no USAGE right on. A scan lists only what the login can read, so the
    schemas the tool made for itself (the warehouse inside the source database) do not appear in a read-only scan.
    Empty on any other database, or if the database cannot say."""
    if engine.dialect.name != "postgresql":
        return ()
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT nspname FROM pg_namespace WHERE NOT has_schema_privilege(nspname, 'USAGE')"))
            return tuple(r[0].lower() for r in rows)
    except Exception:
        return ()


def oracle_maintained_schemas(engine: Engine) -> tuple[str, ...]:
    """The users Oracle itself maintains (SYS, XDB, ...). Empty if the database cannot say."""
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT username FROM all_users WHERE oracle_maintained = 'Y'"))
            return tuple(r[0].lower() for r in rows)
    except Exception:
        return ()


def _native_type(col_type, engine: Engine) -> str:
    try:
        return str(col_type.compile(dialect=engine.dialect)).lower()
    except Exception:
        return str(col_type).lower()


def _read_table(insp, engine: Engine, schema: str, name: str, kind: str) -> Table:
    table = Table(schema=schema, name=name, kind=kind)

    pk = insp.get_pk_constraint(name, schema=schema) if kind == "table" else {}
    table.primary_key = list(pk.get("constrained_columns") or [])

    for c in insp.get_columns(name, schema=schema):
        table.columns.append(Column(
            name=c["name"],
            native_type=_native_type(c["type"], engine),
            nullable=bool(c.get("nullable", True)),
            default=str(c["default"]) if c.get("default") is not None else None,
            comment=c.get("comment"),
            is_primary_key=c["name"] in table.primary_key,
        ))

    if kind == "view":
        try:
            table.definition = insp.get_view_definition(name, schema=schema)
        except Exception:
            table.definition = None
        return table

    for fk in insp.get_foreign_keys(name, schema=schema):
        table.foreign_keys.append(ForeignKey(
            name=fk.get("name"),
            columns=list(fk["constrained_columns"]),
            ref_schema=fk.get("referred_schema") or schema,
            ref_table=fk["referred_table"],
            ref_columns=list(fk["referred_columns"]),
        ))

    try:
        for uq in insp.get_unique_constraints(name, schema=schema):
            table.unique_constraints.append(list(uq["column_names"]))
    except NotImplementedError:                  # some dialects cannot list them
        pass

    for ix in insp.get_indexes(name, schema=schema):
        if ix.get("duplicates_constraint"):      # an index that backs a unique constraint
            cols = [c for c in ix["column_names"] if c]
            if cols not in table.unique_constraints:
                table.unique_constraints.append(cols)
            continue
        table.indexes.append(Index(
            name=ix["name"],
            columns=[c for c in ix["column_names"] if c],
            unique=bool(ix.get("unique", False)),
        ))
    return table


def declared_relationships(tables: list[Table]) -> list[Relationship]:
    """Turn declared foreign keys into relationships."""
    result = []
    for t in tables:
        for fk in t.foreign_keys:
            result.append(Relationship(
                from_table=t.full_name, from_columns=fk.columns,
                to_table=f"{fk.ref_schema}.{fk.ref_table}", to_columns=fk.ref_columns,
                declared=True, confidence=1.0,
                evidence=f"foreign key {fk.name or '(unnamed)'}",
            ))
    return result


def read_portable(engine: Engine, name: str,
                  exclude_schemas: tuple[str, ...] = (), keep_schemas: tuple[str, ...] = (),
                  only_schemas: tuple[str, ...] = ()) -> DatabaseMeta:
    """Scan one database and return its metadata."""
    insp = inspect(engine)
    dialect = engine.dialect.name
    meta = DatabaseMeta(name=name, dialect=dialect)
    if dialect == "oracle":
        exclude_schemas = tuple(exclude_schemas) + oracle_maintained_schemas(engine)
    elif dialect == "postgresql":
        exclude_schemas = tuple(exclude_schemas) + unreadable_schemas(engine)

    for schema in sorted(insp.get_schema_names(), key=str.lower):
        if is_excluded(schema, dialect, exclude_schemas, keep_schemas):
            continue
        if only_schemas and schema.lower() not in {s.lower() for s in only_schemas}:
            continue                                  # a scan of the staging copy reads the staging schema only
        tables = sorted(insp.get_table_names(schema=schema), key=str.lower)
        views = sorted(insp.get_view_names(schema=schema), key=str.lower)
        if dialect == "oracle" and not tables and not views:
            continue                              # an Oracle "schema" is a user; most users own nothing
        meta.schemas.append(schema)
        for t in tables:
            meta.tables.append(_read_table(insp, engine, schema, t, "table"))
        for v in views:
            meta.tables.append(_read_table(insp, engine, schema, v, "view"))

    meta.relationships = declared_relationships(meta.tables)
    return meta
