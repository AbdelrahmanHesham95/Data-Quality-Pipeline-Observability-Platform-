"""Where the clean rows go: the warehouse targets.

A target is a database the tool may write to. Three ways to name one:

    local   the PostgreSQL database "dwh" of the lab (settings DWH_* in the container)
    azure   an Azure SQL Database in the cloud (settings AZURE_SQL_* in the .env file)
    typed   details typed on the page; they live only while the browser tab is open

Rules this file follows (the same as src/ui/connection.py):
  - the password lives only in the settings object and the engine, never in a label or a message
  - a problem is reported in plain words, never as a raw driver message
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine

from src.ui.connection import ConnectionSettings, friendly_error

ENV_NAMES = {
    "local": ("DWH_HOST", "DWH_DB", "DWH_USER", "DWH_PASSWORD"),
    "azure": ("AZURE_SQL_HOST", "AZURE_SQL_DB", "AZURE_SQL_USER", "AZURE_SQL_PASSWORD"),
}
LABELS = {"local": "Local warehouse (PostgreSQL in Docker)", "azure": "Azure SQL Database (cloud)"}
TYPED_KINDS = {"Azure SQL Database": "azure", "SQL Server": "mssql", "PostgreSQL": "postgresql"}
DEFAULT_PORT = {"azure": 1433, "mssql": 1433, "postgresql": 5432}


class TargetError(RuntimeError):
    """The target cannot be used. The message is in plain words and holds no password."""


@dataclass
class Target:
    key: str                                  # "local", "azure" or "typed"
    label: str                                # for people to read, never holds the password
    engine: Engine = field(repr=False)
    cloud: bool                               # True: the data leaves this computer
    dialect: str = ""


def missing_settings(key: str) -> list[str]:
    return [n for n in ENV_NAMES[key] if not os.environ.get(n)]


def available_targets() -> list[tuple[str, str, list[str]]]:
    """[(key, label, missing settings)] for the targets that are named in the container's settings."""
    return [(key, LABELS[key], missing_settings(key)) for key in ENV_NAMES]


def settings_for(key: str) -> ConnectionSettings:
    """The connection settings of 'local' or 'azure', read from the container's settings."""
    missing = missing_settings(key)
    if missing:
        raise TargetError("these settings are missing in the container: " + ", ".join(missing)
                          + (" (add them to the .env file and run: docker compose up -d app)" if key == "azure" else
                             " (run scripts.create_warehouse first)"))
    host, database, user, password = (os.environ[n] for n in ENV_NAMES[key])
    if key == "local":
        port = int(os.environ.get("DWH_PORT", "5432"))
        return ConnectionSettings(host=host, port=port, database=database, user=user, password=password,
                                  kind="postgresql")
    port = int(os.environ.get("AZURE_SQL_PORT", "1433"))
    return ConnectionSettings(host=host, port=port, database=database, user=user, password=password,
                              kind="mssql", trust_server_certificate=False)


def make_url(settings: ConnectionSettings) -> URL:
    """The URL of a target. A SQL Server (and so an Azure SQL) target always asks for an encrypted connection."""
    url = settings.url()
    if settings.kind == "mssql":
        url = url.update_query_dict({"Encrypt": "yes"})
    return url


def make_engine(settings: ConnectionSettings) -> Engine:
    problems = settings.problems()
    if problems:
        raise TargetError("; ".join(problems))
    extra = {"fast_executemany": True} if settings.kind == "mssql" else {}    # one round trip per batch, not per row
    return create_engine(make_url(settings), pool_pre_ping=True, **extra)


def connection_problem(engine: Engine, secret: str = "") -> str:
    """"" when the target answers a trivial query, otherwise the problem in plain words."""
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
        return ""
    except Exception as exc:
        return explain(exc, secret)


def open_target(key: str, check: bool = True) -> Target:
    """Open 'local' or 'azure' from the container's settings. With check=True the connection is tested too."""
    settings = settings_for(key)
    engine = make_engine(settings)
    if check:
        why = connection_problem(engine, settings.password)
        if why:
            raise TargetError(why)
    return Target(key, f"{LABELS[key]}: {settings.label}", engine, cloud=(key == "azure"),
                  dialect=settings.kind)


def typed_target(kind_label: str, host: str, port: int, database: str, user: str, password: str,
                 check: bool = True) -> Target:
    """A target from details typed on the page. kind_label is a key of TYPED_KINDS."""
    kind = TYPED_KINDS.get(kind_label)
    if kind is None:
        raise TargetError(f"unknown type '{kind_label}' (choose from: {', '.join(TYPED_KINDS)})")
    engine_kind = "postgresql" if kind == "postgresql" else "mssql"
    settings = ConnectionSettings(host=host, port=int(port or DEFAULT_PORT[kind]), database=database, user=user,
                                  password=password, kind=engine_kind, trust_server_certificate=(kind == "mssql"))
    engine = make_engine(settings)
    if check:
        why = connection_problem(engine, settings.password)
        if why:
            raise TargetError(why)
    cloud = kind == "azure" or host.strip().lower().endswith((".windows.net", ".amazonaws.com", ".azure.com"))
    return Target("typed", f"{kind_label}: {settings.label}", engine, cloud=cloud, dialect=engine_kind)


def explain(exc: Exception, secret: str = "") -> str:
    """A target problem in plain words, with the Azure-specific hint that people need most."""
    text = friendly_error(exc, secret)
    low = " ".join(str(getattr(exc, "orig", exc)).split()).lower()
    if "libodbc" in low or "unixodbc" in low:
        return "The SQL Server driver is missing in this container."
    if "client with ip address" in low or "not allowed to access the server" in low:
        return ("Azure refused this computer's address. In the Azure portal open the SQL server, then Networking, "
                "and add your client IP address to the firewall rules.")
    return text
