"""A connection to one of the four databases, as the guided flow sees it.

A Connection is what a person types (or what the container's settings hold): the database type, the server, the
login. It can be turned into an engine, described in words, and saved in a job file WITHOUT its password.

    Connection            the details; problems() says what is missing; engine() opens it; public() is safe to save
    presets()             the logins this container already knows (the lab databases, the local warehouse, Azure)
    connect(connection)   open it and test it: (engine, "") or (None, the problem in plain words)

Rules: the password lives only in the Connection object and the engine. It is never in a label, a message, a file.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine

from src.flow.dialects import DEFAULT_PORT, KIND_LABEL, KINDS, UNTESTED, explain
from src.ui.connection import ConnectionSettings

TERADATA_DEFAULT_PORT = DEFAULT_PORT["teradata"]


@dataclass
class Connection:
    kind: str = "postgresql"                 # postgresql, mssql, oracle or teradata
    host: str = ""
    port: int = 5432
    database: str = ""                       # Oracle: the service name. Teradata: the default database (optional)
    user: str = ""
    password: str = field(default="", repr=False)
    trust_certificate: bool = True           # SQL Server only
    encrypt: bool = False                    # SQL Server only (Azure SQL needs it)

    def problems(self) -> list[str]:
        found = []
        if self.kind not in KINDS.values():
            found.append(f"unknown database type '{self.kind}' (use PostgreSQL, SQL Server, Oracle or Teradata)")
            return found
        if not self.host.strip():
            found.append("the server name (host) is empty")
        if not 1 <= int(self.port or 0) <= 65535:
            found.append("the port must be a number between 1 and 65535")
        if not self.database.strip() and self.kind != "teradata":
            found.append("the service name is empty" if self.kind == "oracle" else "the database name is empty")
        if not self.user.strip():
            found.append("the user name is empty")
        if not self.password:
            found.append("the password is empty")
        return found

    def url(self) -> URL:
        if self.kind == "teradata":
            query = {}
            if int(self.port) != TERADATA_DEFAULT_PORT:
                query["DBS_PORT"] = str(int(self.port))
            if self.database.strip():
                query["database"] = self.database.strip()
            return URL.create("teradatasql", username=self.user.strip(), password=self.password,
                              host=self.host.strip(), query=query)
        settings = ConnectionSettings(self.host, int(self.port), self.database, self.user, self.password,
                                      self.trust_certificate, self.kind)
        url = settings.url()
        if self.kind == "mssql" and self.encrypt:
            url = url.update_query_dict({"Encrypt": "yes"})
        return url

    def engine(self) -> Engine:
        found = self.problems()
        if found:
            raise ValueError("; ".join(found))
        extra = {"fast_executemany": True} if self.kind == "mssql" else {}     # one round trip per batch
        return create_engine(self.url(), pool_pre_ping=True, **extra)

    @property
    def label(self) -> str:
        """A name for people to read. It never holds the password."""
        base = f"{self.user.strip()}@{self.host.strip()}:{int(self.port or 0)}"
        return f"{KIND_LABEL.get(self.kind, self.kind)}: {base}" + (f"/{self.database.strip()}" if self.database.strip() else "")

    @property
    def note(self) -> str:
        """A warning to show next to the connection ("" when there is none)."""
        return UNTESTED.get(self.kind, "")

    def public(self) -> dict:
        """Everything except the password: this is what a job file keeps."""
        return {"kind": self.kind, "host": self.host.strip(), "port": int(self.port or 0),
                "database": self.database.strip(), "user": self.user.strip(),
                "trust_certificate": self.trust_certificate, "encrypt": self.encrypt}

    @staticmethod
    def from_public(data: dict, password: str = "") -> "Connection":
        return Connection(kind=str(data.get("kind", "")), host=str(data.get("host", "")),
                          port=int(data.get("port") or 0), database=str(data.get("database", "")),
                          user=str(data.get("user", "")), password=password,
                          trust_certificate=bool(data.get("trust_certificate", True)),
                          encrypt=bool(data.get("encrypt", False)))


def connect(connection: Connection) -> tuple[Engine | None, str]:
    """Open the connection and run a trivial query. (the engine, "") when it works, else (None, plain words)."""
    found = connection.problems()
    if found:
        return None, "Please fix: " + "; ".join(found) + "."
    try:
        engine = connection.engine()
    except Exception as exc:
        return None, explain(exc, connection.kind, connection.password)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM DUAL" if connection.kind == "oracle" else "SELECT 1"))
    except Exception as exc:
        engine.dispose()
        return None, explain(exc, connection.kind, connection.password)
    return engine, ""


# ---- the logins the container already knows -------------------------------------------------------------

LAB = {"lab_mssql": ("mssql", "SQL Server lab (BankDemo, read-only login)"),
       "lab_postgresql": ("postgresql", "PostgreSQL lab (BankDemo, read-only login)"),
       "lab_oracle": ("oracle", "Oracle lab (BankDemo, read-only login)")}
WAREHOUSE = {"warehouse_local": "Local warehouse (PostgreSQL in Docker)",
             "warehouse_azure": "Azure SQL Database (cloud)"}


def _from_settings(settings: ConnectionSettings, encrypt: bool = False) -> Connection:
    return Connection(settings.kind, settings.host, settings.port, settings.database, settings.user,
                      settings.password, settings.trust_server_certificate, encrypt)


def preset(key: str, writer: bool = False) -> Connection:
    """A login from the container's settings. ValueError (plain words) when its settings are missing."""
    from src.ui.connection import settings_from_environment
    from src.warehouse import targets

    if key in LAB:
        return _from_settings(settings_from_environment(writer=writer, kind=LAB[key][0]))
    if key == "warehouse_local":
        return _from_settings(targets.settings_for("local"))
    if key == "warehouse_azure":
        return _from_settings(targets.settings_for("azure"), encrypt=True)
    raise ValueError(f"unknown preset '{key}'")


def preset_kind(key: str) -> str:
    """The database type of a preset: 'postgresql', 'mssql' or 'oracle'."""
    if key in LAB:
        return LAB[key][0]
    return {"warehouse_local": "postgresql", "warehouse_azure": "mssql"}[key]


def presets(for_target: bool = False) -> dict[str, str]:
    """{key: label} of the presets whose settings are present in this container."""
    from src.ui.connection import environment_available
    from src.warehouse import targets

    found = {}
    if not for_target:
        found.update({k: label for k, (kind, label) in LAB.items() if environment_available(kind)})
    for key, label in WAREHOUSE.items():
        if not targets.missing_settings(key.split("_")[1]):
            found[key] = label
    return found
