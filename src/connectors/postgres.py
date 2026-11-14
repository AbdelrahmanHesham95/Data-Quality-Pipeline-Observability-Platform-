"""PostgreSQL connection helpers (the lab copy of BankDemo)."""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine


def make_url(user: str | None = None, password: str | None = None,
             database: str | None = None) -> URL:
    """Build the connection URL from environment variables (URL.create escapes the password)."""
    return URL.create(
        "postgresql+psycopg2",
        username=user or os.environ["PG_READER_USER"],
        password=password or os.environ["PG_READER_PASSWORD"],
        host=os.environ.get("PG_HOST", "postgres"),
        port=int(os.environ.get("PG_PORT", "5432")),
        database=database or os.environ.get("PG_DB", "bankdemo"),
    )


def make_engine(**kwargs) -> Engine:
    return create_engine(make_url(**kwargs), pool_pre_ping=True)


def make_writer_engine() -> Engine:
    """Engine for the login that owns the dq schema and may create tables only there."""
    return make_engine(user=os.environ["PG_WRITER_USER"], password=os.environ["PG_WRITER_PASSWORD"])
