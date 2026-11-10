"""SQL Server connection helpers."""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine

DRIVER = "ODBC Driver 18 for SQL Server"


def make_url(user: str | None = None, password: str | None = None,
             database: str | None = None) -> URL:
    """Build the connection URL from environment variables.

    URL.create() escapes special characters in the password for us,
    so passwords with symbols such as ! or @ are safe here.
    """
    return URL.create(
        "mssql+pyodbc",
        username=user or os.environ["MSSQL_READER_USER"],
        password=password or os.environ["MSSQL_READER_PASSWORD"],
        host=os.environ["MSSQL_HOST"],
        port=int(os.environ.get("MSSQL_PORT", "1433")),
        database=database or os.environ["MSSQL_DB"],
        query={"driver": DRIVER, "TrustServerCertificate": "yes"},
    )


def make_engine(**kwargs) -> Engine:
    return create_engine(make_url(**kwargs), pool_pre_ping=True)


def make_writer_engine() -> Engine:
    """Engine for the login that may create tables in the dq schema only."""
    return make_engine(user=os.environ["MSSQL_WRITER_USER"],
                       password=os.environ["MSSQL_WRITER_PASSWORD"])
