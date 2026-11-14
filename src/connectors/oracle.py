"""Oracle connection helpers (the lab copy of BankDemo, in Oracle Free).

Oracle has no "database name" in the URL: you connect to a SERVICE (FREEPDB1 in Oracle Free).
python-oracledb runs in its "thin" mode, so no Oracle client has to be installed.
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine


def make_url(user: str | None = None, password: str | None = None,
             service: str | None = None) -> URL:
    """Build the connection URL from environment variables (URL.create escapes the password)."""
    return URL.create(
        "oracle+oracledb",
        username=user or os.environ["ORACLE_READER_USER"],
        password=password or os.environ["ORACLE_READER_PASSWORD"],
        host=os.environ.get("ORACLE_HOST", "oracle"),
        port=int(os.environ.get("ORACLE_PORT", "1521")),
        query={"service_name": service or os.environ.get("ORACLE_SERVICE", "FREEPDB1")},
    )


def make_engine(**kwargs) -> Engine:
    return create_engine(make_url(**kwargs), pool_pre_ping=True)


def make_writer_engine() -> Engine:
    """Engine for the login that owns the dq schema (in Oracle a schema IS a user)."""
    return make_engine(user=os.environ["ORACLE_WRITER_USER"], password=os.environ["ORACLE_WRITER_PASSWORD"])
