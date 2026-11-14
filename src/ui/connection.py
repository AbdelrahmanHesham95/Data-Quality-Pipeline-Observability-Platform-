"""Turn what a person typed in the connection form into a database engine, safely.

Rules this file follows:
  - the password lives only in the settings object and the engine, never in a
    label, an error message or a log line
  - a problem is reported in plain words, never as a raw driver message
  - three database types work: SQL Server, PostgreSQL and Oracle
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from sqlalchemy import create_engine, literal_column, select
from sqlalchemy.engine import URL, Engine

DRIVER = "ODBC Driver 18 for SQL Server"
KINDS = {"SQL Server": "mssql", "PostgreSQL": "postgresql", "Oracle": "oracle"}
DEFAULT_PORT = {"mssql": 1433, "postgresql": 5432, "oracle": 1521}
DATABASE_LABEL = {"mssql": "Database name", "postgresql": "Database name",
                  "oracle": "Service name (FREEPDB1 for Oracle Free)"}
ENV_PREFIX = {"mssql": "MSSQL", "postgresql": "PG", "oracle": "ORACLE"}


@dataclass
class ConnectionSettings:
    host: str = ""
    port: int = 1433
    database: str = ""                  # for Oracle this is the service name
    user: str = ""
    password: str = field(default="", repr=False)          # repr=False: never printed
    trust_server_certificate: bool = True                  # SQL Server only
    kind: str = "mssql"

    def problems(self) -> list[str]:
        """What is missing or wrong, in plain words. Empty means fine."""
        found = []
        if self.kind not in KINDS.values():
            found.append(f"unknown database type '{self.kind}' (use SQL Server, PostgreSQL or Oracle)")
        if not self.host.strip():
            found.append("the server name (host) is empty")
        if not 1 <= int(self.port or 0) <= 65535:
            found.append("the port must be a number between 1 and 65535")
        if not self.database.strip():
            found.append("the service name is empty" if self.kind == "oracle" else "the database name is empty")
        if not self.user.strip():
            found.append("the user name is empty")
        if not self.password:
            found.append("the password is empty")
        return found

    def url(self) -> URL:
        # URL.create escapes special characters in the password, so ! or @ are safe
        common = dict(username=self.user.strip(), password=self.password,
                      host=self.host.strip(), port=int(self.port))
        if self.kind == "postgresql":
            return URL.create("postgresql+psycopg2", database=self.database.strip(), **common)
        if self.kind == "oracle":
            return URL.create("oracle+oracledb", query={"service_name": self.database.strip()}, **common)
        return URL.create(
            "mssql+pyodbc", database=self.database.strip(),
            query={"driver": DRIVER,
                   "TrustServerCertificate": "yes" if self.trust_server_certificate else "no"}, **common)

    @property
    def label(self) -> str:
        """A name for people to read. It never contains the password."""
        return f"{self.user.strip()}@{self.host.strip()}:{int(self.port)}/{self.database.strip()}"


def _names(kind: str, who: str) -> tuple[str, str, str, str]:
    """The settings a demo login needs: host, database (or service), user, password."""
    p = ENV_PREFIX[kind]
    database = f"{p}_SERVICE" if kind == "oracle" else f"{p}_DB"
    return f"{p}_HOST", database, f"{p}_{who}_USER", f"{p}_{who}_PASSWORD"


def environment_available(kind: str = "mssql") -> bool:
    """True when this container has the demo settings (the .env file) loaded for that database type."""
    return all(os.environ.get(n) for n in _names(kind, "READER"))


def settings_from_environment(writer: bool = False, kind: str = "mssql") -> ConnectionSettings:
    """The demo login from the container's settings. Passwords never reach the browser."""
    names = _names(kind, "WRITER" if writer else "READER")
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise ValueError("these settings are missing in the container: " + ", ".join(missing))
    host, database, user, password = (os.environ[n] for n in names)
    port = int(os.environ.get(f"{ENV_PREFIX[kind]}_PORT", DEFAULT_PORT[kind]))
    return ConnectionSettings(host=host, port=port, database=database, user=user, password=password, kind=kind)


def build_engine(settings: ConnectionSettings) -> Engine:
    problems = settings.problems()
    if problems:
        raise ValueError("; ".join(problems))
    return create_engine(settings.url(), pool_pre_ping=True)


def friendly_error(exc: Exception, secret: str = "") -> str:
    """Explain a connection problem in plain words (and never show the password)."""
    raw = " ".join(str(getattr(exc, "orig", exc)).split())
    if secret:
        raw = raw.replace(secret, "***")
    low = raw.lower()
    if any(w in low for w in ("login failed", "password authentication failed", "ora-01017", "invalid username/password")):
        return "The server refused the user name or password."
    if "ora-28000" in low:
        return "The account is locked. Ask the database administrator to unlock it."
    if any(w in low for w in ("not registered with the listener", "ora-12514", "dpy-6001")):
        return "The server is reachable, but it does not know that service name (for Oracle Free it is FREEPDB1)."
    if "cannot open database" in low or ("database" in low and "does not exist" in low):
        return "The login works, but it may not open that database (or the name is wrong)."
    if "certificate" in low:
        return "The server's certificate is not trusted. Tick 'Trust the server certificate' for a lab server."
    if "data source name not found" in low or "can't open lib" in low:
        return "The SQL Server driver is missing in this container."
    if any(w in low for w in ("could not open a connection", "tcp provider", "named pipes", "08001", "timeout expired",
                              "connection refused", "name or service not known", "could not translate host name",
                              "could not connect to server", "dpy-6005", "ora-12541", "ora-12170")):
        return "Cannot reach the server. Check the host name, the port, and that the database is running."
    return raw[:250]


def test_connection(engine: Engine, secret: str = "") -> tuple[bool, str]:
    """Return (True, "") if a trivial query works, otherwise (False, plain-words reason)."""
    try:
        with engine.connect() as conn:
            conn.execute(select(literal_column("1")))       # Oracle needs FROM DUAL; SQLAlchemy adds it
        return True, ""
    except Exception as exc:
        return False, friendly_error(exc, secret)
