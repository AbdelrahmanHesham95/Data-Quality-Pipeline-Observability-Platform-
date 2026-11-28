"""Create the local warehouse: a PostgreSQL database called dwh and a login that owns it.

Usage: python -m scripts.create_warehouse

Runs as the PostgreSQL administrator of the container (the login inside OPS_DSN) and uses the settings
DWH_DB, DWH_USER and DWH_PASSWORD. It can be run again at any time: the login and the database stay,
the password is set again. The loader login owns only this database, so it cannot touch BankDemo or the tool's data.
"""
from __future__ import annotations

import os
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def main() -> int:
    needed = ["OPS_DSN", "DWH_DB", "DWH_USER", "DWH_PASSWORD"]
    missing = [n for n in needed if not os.environ.get(n)]
    if missing:
        print("These settings are missing in the container: " + ", ".join(missing))
        print("Run the Phase 9 settings step first, then: docker compose up -d app")
        return 2
    database, user, password = os.environ["DWH_DB"], os.environ["DWH_USER"], os.environ["DWH_PASSWORD"]
    for name, value in (("DWH_DB", database), ("DWH_USER", user)):
        if not value.replace("_", "").isalnum():
            print(f"{name} may hold only letters, digits and _ (it is '{value}').")
            return 2
    admin = create_engine(make_url(os.environ["OPS_DSN"]).set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": user}).first()
            conn.exec_driver_sql(f'{"ALTER" if exists else "CREATE"} ROLE "{user}" LOGIN PASSWORD %s', (password,))
            if not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": database}).first():
                conn.execute(text(f'CREATE DATABASE "{database}" OWNER "{user}"'))
                print(f"created database {database}")
            else:
                print(f"database {database} already exists")
    except Exception as exc:
        print("Could not create the warehouse: " + " ".join(str(getattr(exc, "orig", exc)).split())[:200])
        return 1
    finally:
        admin.dispose()
    print(f"login {user} owns {database}; it can create the schemas and tables of the warehouse and nothing else")
    print("warehouse ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
