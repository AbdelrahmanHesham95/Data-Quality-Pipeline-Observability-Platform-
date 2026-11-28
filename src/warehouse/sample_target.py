"""An empty warehouse inside SQLite, for tests that need no real database.

SQLite has no schemas, so three in-memory databases are attached under the names the loader writes to
(clean, reject and dq_load), the same trick as the BankDemo copy in src/checks/sample_db.py.
"""
from __future__ import annotations

from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool

SCHEMAS = ("clean", "reject", "dq_load")


def make_warehouse(schemas: tuple[str, ...] = SCHEMAS):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def attach(dbapi_connection, _):
        for schema in schemas:
            dbapi_connection.execute(f"ATTACH DATABASE ':memory:' AS {schema}")

    return engine
