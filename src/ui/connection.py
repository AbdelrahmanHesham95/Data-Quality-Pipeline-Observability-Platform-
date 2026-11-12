"""Turn what a person typed in the connection form into a database engine, safely.

Rules this file follows:
  - the password lives only in the settings object and the engine, never in a
    label, an error message or a log line
  - a problem is reported in plain words, never as a raw driver message
  - only SQL Server works for now; PostgreSQL and Oracle arrive in Phase 7
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine

DRIVER = "ODBC Driver 18 for SQL Server"
SUPPORTED = {"SQL Server": "mssql"}
LATER = ("PostgreSQL", "Oracle")


@dataclass
class ConnectionSettings:
    host: str = ""
    port: int = 1433
    database: str = ""
    user: str = ""
    password: str = field(default="", repr=False)          # repr=False: never printed
    trust_server_certificate: bool = True
    kind: str = "mssql"

    def problems(self) -> list[str]:
        """What is missing or wrong, in plain words. Empty means fine."""
        found = []
        if self.kind != "mssql":
            found.append("only SQL Server is supported so far (PostgreSQL and Oracle come in Phase 7)")
        if not self.host.strip():
            found.append("the server name (host) is empty")
        if not 1 <= int(self.port or 0) <= 65535:
            found.append("the port must be a number between 1 and 65535")
        if not self.database.strip():
            found.append("the database name is empty")
        if not self.user.strip():
            found.append("the user name is empty")
        if not self.password:
            found.append("the password is empty")
        return found

    def url(self) -> URL:
        # URL.create escapes special characters in the password, so ! or @ are safe
        return URL.create(
            "mssql+pyodbc", username=self.user.strip(), password=self.password,
            host=self.host.strip(), port=int(self.port), database=self.database.strip(),
            query={"driver": DRIVER,
                   "TrustServerCertificate": "yes" if self.trust_server_certificate else "no"})

    @property
    def label(self) -> str:
        """A name for people to read. It never contains the password."""
        return f"{self.user.strip()}@{self.host.strip()}:{int(self.port)}/{self.database.strip()}"


def environment_available() -> bool:
    """True when this container has the demo settings (the .env file) loaded."""
    return all(os.environ.get(n) for n in
               ("MSSQL_HOST", "MSSQL_DB", "MSSQL_READER_USER", "MSSQL_READER_PASSWORD"))


def settings_from_environment(writer: bool = False) -> ConnectionSettings:
    """The demo login from the container's settings. Passwords never reach the browser."""
    who = "WRITER" if writer else "READER"
    missing = [n for n in ("MSSQL_HOST", "MSSQL_DB", f"MSSQL_{who}_USER", f"MSSQL_{who}_PASSWORD")
               if not os.environ.get(n)]
    if missing:
        raise ValueError("these settings are missing in the container: " + ", ".join(missing))
    return ConnectionSettings(
        host=os.environ["MSSQL_HOST"], port=int(os.environ.get("MSSQL_PORT", "1433")),
        database=os.environ["MSSQL_DB"], user=os.environ[f"MSSQL_{who}_USER"],
        password=os.environ[f"MSSQL_{who}_PASSWORD"])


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
    if "login failed" in low:
        return "The server refused the user name or password."
    if "cannot open database" in low:
        return "The login works, but it may not open that database (or the name is wrong)."
    if "certificate" in low:
        return "The server's certificate is not trusted. Tick 'Trust the server certificate' for a lab server."
    if "data source name not found" in low or "can't open lib" in low:
        return "The SQL Server driver is missing in this container."
    if any(w in low for w in ("could not open a connection", "tcp provider", "named pipes",
                              "08001", "timeout expired", "connection refused", "name or service not known")):
        return "Cannot reach the server. Check the host name, the port, and that SQL Server is running."
    return raw[:250]


def test_connection(engine: Engine, secret: str = "") -> tuple[bool, str]:
    """Return (True, "") if a trivial query works, otherwise (False, plain-words reason)."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, ""
    except Exception as exc:
        return False, friendly_error(exc, secret)
