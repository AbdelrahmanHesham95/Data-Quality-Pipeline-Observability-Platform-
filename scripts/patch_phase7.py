"""Phase 7: make the shared code work for PostgreSQL and Oracle, not only SQL Server.

Usage: python3 scripts/patch_phase7.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes six files that already exist. For each file it replaces a few exact pieces of
text with their database-neutral version, then checks the result against a fingerprint.
Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    "src/inspector/portable.py": [
        ('''from sqlalchemy import inspect
from sqlalchemy.engine import Engine
''',
         '''from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
'''),
        ('''              "db_denydatawriter"},
}
''',
         '''              "db_denydatawriter"},
    "postgresql": {"information_schema", "pg_catalog", "pg_toast"},
    # Oracle: a fixed list for when the database cannot be asked (see oracle_maintained_schemas)
    "oracle": {"sys", "system", "outln", "dbsnmp", "appqossys", "dbsfwuser", "ggsys", "gsmadmin_internal",
               "gsmcatuser", "gsmuser", "gsmrootuser", "remote_scheduler_agent", "sys$umf", "ctxsys",
               "mdsys", "olapsys", "ordsys", "ordplugins", "ordata", "si_informtn_schema", "xdb", "wmsys",
               "lbacsys", "dvsys", "dvf", "audsys", "anonymous", "xs$null", "oracle_ocm", "sysbackup",
               "sysdg", "syskm", "sysrac", "dip", "exfsys", "pdbadmin", "vecsys"},
}
'''),
        ('''def _native_type(col_type, engine: Engine) -> str:''',
         '''def oracle_maintained_schemas(engine: Engine) -> tuple[str, ...]:
    """The users Oracle itself maintains (SYS, XDB, ...). Empty if the database cannot say."""
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT username FROM all_users WHERE oracle_maintained = 'Y'"))
            return tuple(r[0].lower() for r in rows)
    except Exception:
        return ()


def _native_type(col_type, engine: Engine) -> str:'''),
        ('''    meta = DatabaseMeta(name=name, dialect=dialect)
''',
         '''    meta = DatabaseMeta(name=name, dialect=dialect)
    if dialect == "oracle":
        exclude_schemas = tuple(exclude_schemas) + oracle_maintained_schemas(engine)
'''),
        ('''        meta.schemas.append(schema)
        for t in sorted(insp.get_table_names(schema=schema), key=str.lower):
            meta.tables.append(_read_table(insp, engine, schema, t, "table"))
        for v in sorted(insp.get_view_names(schema=schema), key=str.lower):
            meta.tables.append(_read_table(insp, engine, schema, v, "view"))
''',
         '''        tables = sorted(insp.get_table_names(schema=schema), key=str.lower)
        views = sorted(insp.get_view_names(schema=schema), key=str.lower)
        if dialect == "oracle" and not tables and not views:
            continue                              # an Oracle "schema" is a user; most users own nothing
        meta.schemas.append(schema)
        for t in tables:
            meta.tables.append(_read_table(insp, engine, schema, t, "table"))
        for v in views:
            meta.tables.append(_read_table(insp, engine, schema, v, "view"))
'''),
    ],
    "src/inspector/profile.py": [
        ('''DISTINCT_ONLY = {"boolean"}            # DISTINCT works, MIN/MAX does not (SQL Server bit)
''',
         '''DISTINCT_ONLY = {"boolean"}            # DISTINCT works, MIN/MAX does not (SQL Server bit)
NO_STATISTICS = {"clob", "nclob", "long", "blob", "bfile", "xmltype", "xml", "json", "jsonb"}   # cannot be counted as distinct
NO_MIN_MAX = {"uuid"}                  # DISTINCT works, MIN/MAX does not (PostgreSQL)
'''),
        ('''def _source(engine: Engine, table: Table, sample_rows: int | None) -> str:
    """The FROM part: the whole table, or its first N rows."""
    q = engine.dialect.identifier_preparer.quote_identifier
    full = f"{q(table.schema)}.{q(table.name)}"''',
         '''def _base_type(native_type: str) -> str:
    return (native_type or "").lower().split("(")[0].strip()


def _kind(column) -> str:
    """What can be asked of this column: 'all' (distinct, min, max), 'distinct' or 'none'."""
    base = _base_type(column.native_type)
    if base in NO_STATISTICS or column.generic_type not in COMPARABLE | DISTINCT_ONLY:
        return "none"
    if column.generic_type in DISTINCT_ONLY or base in NO_MIN_MAX:
        return "distinct"
    return "all"


def _source(engine: Engine, table: Table, sample_rows: int | None) -> str:
    """The FROM part: the whole table, or its first N rows."""
    prep = engine.dialect.identifier_preparer
    full = f"{prep.quote_schema(table.schema)}.{prep.quote(table.name)}"'''),
        ('''    q = engine.dialect.identifier_preparer.quote_identifier
    source = _source(engine, table, sample_rows)''',
         '''    q = engine.dialect.identifier_preparer.quote       # quotes only when the database needs it (Oracle: lower case = no quotes)
    source = _source(engine, table, sample_rows)'''),
        ('''                if c.generic_type in COMPARABLE | DISTINCT_ONLY:
                    parts.append(f"COUNT(DISTINCT {col}) AS d_{i}")
                if c.generic_type in COMPARABLE:''',
         '''                kind = _kind(c)
                if kind != "none":
                    parts.append(f"COUNT(DISTINCT {col}) AS d_{i}")
                if kind == "all":'''),
    ],
    "src/inspector/relationships.py": [
        ('''    q = engine.dialect.identifier_preparer.quote_identifier
    child = f"{q(c.child.schema)}.{q(c.child.name)}"
    parent = f"{q(c.parent.schema)}.{q(c.parent.name)}"''',
         '''    prep = engine.dialect.identifier_preparer
    q = prep.quote                                    # quotes only when the database needs it
    child = f"{prep.quote_schema(c.child.schema)}.{q(c.child.name)}"
    parent = f"{prep.quote_schema(c.parent.schema)}.{q(c.parent.name)}"'''),
    ],
    "src/results/store.py": [
        ('''        if self.schema and not inspect(self.engine).has_schema(self.schema):
            try:''',
         '''        if self.schema and not inspect(self.engine).has_schema(self.schema):
            if self.engine.dialect.name == "oracle":
                raise RuntimeError(
                    f"the Oracle user '{self.schema}' does not exist. In Oracle a schema is a user, and the "
                    f"tool's login may not create users: ask the administrator to create it (or save elsewhere)")
            try:'''),
    ],
    "src/inspector/scan.py": [
        ('''from src.inspector.model import DatabaseMeta
from src.inspector.mssql_extras import read_mssql_extras
''',
         '''from src.inspector.model import DatabaseMeta
from src.inspector.mssql_extras import read_mssql_extras
from src.inspector.oracle_extras import read_oracle_extras
from src.inspector.postgres_extras import read_postgres_extras
'''),
        ('''# Database-specific readers, keyed by SQLAlchemy dialect name.
# PostgreSQL and Oracle readers are added in Phase 7.
EXTRAS = {"mssql": read_mssql_extras}''',
         '''# Database-specific readers, keyed by SQLAlchemy dialect name.
EXTRAS = {"mssql": read_mssql_extras, "postgresql": read_postgres_extras, "oracle": read_oracle_extras}'''),
    ],
    "src/checks/sqlgen.py": [
        ('''        found = exists(select(literal(1)).select_from(parent)''',
         '''        found = exists(select(literal_column("1")).select_from(parent)'''),
    ],
}

EXPECTED = {
    "src/inspector/portable.py": "3516a4c29c84559be676cf2bbf14931a",
    "src/inspector/profile.py": "82578f26dff82918e4fd49078e71ceb8",
    "src/inspector/relationships.py": "cc4ed6589d66c990a7781492f2969253",
    "src/results/store.py": "5a5b44c190f44aa75bf60805e5d3b78d",
    "src/inspector/scan.py": "df22847448a980dc72f7330b08f77287",
    "src/checks/sqlgen.py": "1d2afe11288760fc7759f026892295e0",
}


def main() -> int:
    problems = 0
    for path, pairs in EDITS.items():
        with open(path, encoding="utf-8") as f:
            text = f.read()
        changed = False
        for old, new in pairs:
            if new in text:
                continue                                  # this piece is already done
            if text.count(old) != 1:
                print(f"PROBLEM {path}: the text to replace is not there exactly once:\n{old[:90]}...")
                problems += 1
                break
            text = text.replace(old, new)
            changed = True
        else:
            if changed:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            fingerprint = hashlib.md5(text.encode("utf-8")).hexdigest()
            state = "OK" if fingerprint == EXPECTED[path] else f"DIFFERENT (fingerprint {fingerprint})"
            print(f"{'changed' if changed else 'already done':<13} {path}  {state}")
            problems += state != "OK"
    print("\nPATCH OK" if not problems else "\nPATCH FAILED: a file with a PROBLEM or DIFFERENT line needs a look. Send me this output")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
