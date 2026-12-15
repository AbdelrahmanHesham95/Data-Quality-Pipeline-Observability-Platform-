"""One entry point: scan a database with the portable reader plus its extras."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.engine import Engine

from src.inspector.generic_types import apply_generic_types
from src.inspector.model import DatabaseMeta
from src.inspector.mssql_extras import read_mssql_extras
from src.inspector.oracle_extras import read_oracle_extras
from src.inspector.postgres_extras import read_postgres_extras
from src.inspector.portable import read_portable
from src.inspector.profile import profile_database
from src.inspector.relationships import infer_relationships

# Database-specific readers, keyed by SQLAlchemy dialect name.
EXTRAS = {"mssql": read_mssql_extras, "postgresql": read_postgres_extras, "oracle": read_oracle_extras}


def scan(engine: Engine, name: str,
         exclude_schemas: tuple[str, ...] = (),
         profile: bool = False, sample_rows: int | None = None,
         keep_schemas: tuple[str, ...] = (), only_schemas: tuple[str, ...] = ()) -> DatabaseMeta:
    meta = read_portable(engine, name, exclude_schemas, keep_schemas, only_schemas)
    extras = EXTRAS.get(meta.dialect)
    if extras is not None:
        extras(engine, meta)
    apply_generic_types(meta)
    meta.relationships += infer_relationships(engine, meta)
    if profile:
        profile_database(engine, meta, sample_rows=sample_rows)
    meta.scanned_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return meta
