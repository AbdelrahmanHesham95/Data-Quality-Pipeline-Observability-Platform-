"""Read the parts of a database that SQLAlchemy can read the same way everywhere.

That means schemas, tables, views, columns, primary keys, foreign keys,
unique constraints and indexes. Parts that differ per database (procedures,
triggers, sequences, comments, row counts) come in Step 3.3.
"""
from __future__ import annotations

from sqlalchemy import inspect
from sqlalchemy.engine import Engine

from src.inspector.model import (Column, DatabaseMeta, ForeignKey, Index,
                                 Relationship, Table)

# Schemas that belong to the database engine itself, per database type.
SYSTEM_SCHEMAS = {
    "mssql": {"information_schema", "sys", "guest", "db_owner", "db_accessadmin",
              "db_securityadmin", "db_ddladmin", "db_backupoperator",
              "db_datareader", "db_datawriter", "db_denydatareader",
              "db_denydatawriter"},
}

# Schemas that hold this tool's own result tables. They are never scanned.
TOOL_SCHEMAS = {"dq"}


def is_excluded(schema: str, dialect: str, extra: tuple[str, ...] = ()) -> bool:
    """True if a schema should be skipped (case does not matter)."""
    skip = SYSTEM_SCHEMAS.get(dialect, set()) | TOOL_SCHEMAS | set(extra)
    return schema.lower() in {s.lower() for s in skip}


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
                  exclude_schemas: tuple[str, ...] = ()) -> DatabaseMeta:
    """Scan one database and return its metadata."""
    insp = inspect(engine)
    dialect = engine.dialect.name
    meta = DatabaseMeta(name=name, dialect=dialect)

    for schema in sorted(insp.get_schema_names(), key=str.lower):
        if is_excluded(schema, dialect, exclude_schemas):
            continue
        meta.schemas.append(schema)
        for t in sorted(insp.get_table_names(schema=schema), key=str.lower):
            meta.tables.append(_read_table(insp, engine, schema, t, "table"))
        for v in sorted(insp.get_view_names(schema=schema), key=str.lower):
            meta.tables.append(_read_table(insp, engine, schema, v, "view"))

    meta.relationships = declared_relationships(meta.tables)
    return meta
