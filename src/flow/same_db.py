"""Staging in the same database as the source.

Sometimes there is only one database: the data is read from it, and the staging copy, the checks and the warehouse
schemas should live in it too, in new schemas. The rules do not change:

    * The source login stays read-only. The staging copy is written by a SECOND login, one that may create tables
      (and, on Oracle, users) in this database. A job file names both logins, each with its own password setting.
    * The staging schema is new. A name that is already a schema of the source is refused, so the copy can never
      land in the tables you read from. (A schema that starts with stg_ is a staging area made by this tool, and
      may be used again.)
    * Everything else works as for any other staging database: the same copy, the same checks, the same fixes.

    is_same_database(a, b)                                  are two connections the same server and database?
    login_for_same_database(source, user, password, ...)    the write login for the source's own database
    same_database_problems(source, staging, schema, meta)   (what stops the copy, what to be careful about)
"""
from __future__ import annotations

from src.flow.connections import Connection
from src.inspector.model import DatabaseMeta

STAGING_PREFIX = "stg_"


def _key(connection: Connection) -> tuple:
    return (connection.kind, connection.host.strip().lower(), int(connection.port or 0),
            connection.database.strip().lower())


def is_same_database(first: Connection, second: Connection) -> bool:
    """True when both connections reach the same server, port and database (the user does not matter)."""
    return _key(first) == _key(second)


def login_for_same_database(source: Connection, user: str, password: str) -> Connection:
    """The source's server and database with another login (the one that may write)."""
    return Connection(kind=source.kind, host=source.host, port=source.port, database=source.database, user=user,
                      password=password, trust_certificate=source.trust_certificate, encrypt=source.encrypt)


def same_database_problems(source: Connection, staging: Connection, schema: str,
                           meta: DatabaseMeta | None) -> tuple[list[str], list[str]]:
    """(problems that stop the copy, warnings). Both are empty when staging is another database."""
    if not is_same_database(source, staging):
        return [], []
    wrong, careful = [], []
    name = schema.strip().lower()
    if meta is not None and name and not name.startswith(STAGING_PREFIX):
        taken = {t.schema.lower() for t in meta.tables if t.schema}
        if name in taken:
            wrong.append(f"The source already has a schema called {schema.strip()}. Choose a new name for the staging "
                         f"schema (for example {STAGING_PREFIX}{name}), so the copy never lands among the tables you read from.")
    if source.user.strip().lower() == staging.user.strip().lower():
        careful.append("The staging login is the same as the source login. The source login is meant to be read-only: "
                       "use a second login that may create tables, and keep the first one for reading.")
    return wrong, careful
