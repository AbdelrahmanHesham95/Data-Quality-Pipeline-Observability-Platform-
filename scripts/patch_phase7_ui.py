"""Phase 7, the web page: update the two UI self-tests that said "only SQL Server".

Usage: python3 scripts/patch_phase7_ui.py       (from ~/dq-platform, on your computer; it needs only Python 3)

It changes two test files that already exist: one check is replaced by checks for the three
database types, and a block of new checks is added. Each file is compared with a fingerprint
afterwards. Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    "scripts/check_ui_logic.py": [
        ('''from src.ui.connection import (ConnectionSettings, build_engine,''',
         '''from src.ui.connection import (KINDS, ConnectionSettings, build_engine,'''),
        ('''check("only SQL Server for now",
      any("only SQL Server" in p for p in ConnectionSettings("h", 1, "d", "u", "p", kind="oracle").problems()))
''',
         '''check("an unknown database type is refused",
      any("unknown database type" in p for p in ConnectionSettings("h", 1, "d", "u", "p", kind="db2").problems()))
check("three database types are offered", list(KINDS.values()) == ["mssql", "postgresql", "oracle"])
pg = ConnectionSettings("pg", 5432, "bankdemo", "dq_reader", "p@ss!word#1", kind="postgresql")
check("PostgreSQL: the URL has the right driver, port and database, and keeps the password safely",
      pg.problems() == [] and pg.url().drivername == "postgresql+psycopg2" and pg.url().port == 5432
      and pg.url().database == "bankdemo" and pg.url().password == "p@ss!word#1")
ora = ConnectionSettings("oracle", 1521, "FREEPDB1", "dq_reader", "p@ss!word#1", kind="oracle")
check("Oracle: the database box is the service name, passed as service_name (no database in the URL)",
      ora.problems() == [] and ora.url().drivername == "oracle+oracledb"
      and ora.url().query["service_name"] == "FREEPDB1" and ora.url().database is None)
check("Oracle: an empty service name is called by its name",
      any("service name" in p for p in ConnectionSettings("h", 1, "", "u", "p", kind="oracle").problems()))
check("no label or repr shows a password, whatever the database", all("p@ss" not in x.label + repr(x) for x in (pg, ora)))
engines_ok = []
for each in (pg, ora):
    try:                               # needs the driver of that database (installed in the app container)
        engines_ok.append(build_engine(each).dialect.name == each.kind)
    except ImportError:
        engines_ok.append(True)
check("a complete form builds an engine for PostgreSQL and for Oracle", all(engines_ok))
'''),
        ('''# ---- 2. showing the scan
''',
         '''for message, expect in [('FATAL:  password authentication failed for user "dq_reader"', "user name or password"),
                        ("ORA-01017: invalid username/password; logon denied", "user name or password"),
                        ("ORA-28000: the account is locked", "locked"),
                        ('DPY-6001: cannot connect to database. Service "X" is not registered with the listener', "service name"),
                        ('FATAL:  database "nope" does not exist', "may not open that database"),
                        ('could not translate host name "nohost" to address: Name or service not known', "Cannot reach"),
                        ("DPY-6005: cannot connect to database. Connection refused", "Cannot reach")]:
    check(f"error '{message[:28]}...' is explained in plain words", expect in friendly_error(Exception(message)))

other = ("PG_HOST", "PG_DB", "PG_PORT", "PG_READER_USER", "PG_READER_PASSWORD", "PG_WRITER_USER", "PG_WRITER_PASSWORD",
         "ORACLE_HOST", "ORACLE_SERVICE", "ORACLE_PORT", "ORACLE_READER_USER", "ORACLE_READER_PASSWORD",
         "ORACLE_WRITER_USER", "ORACLE_WRITER_PASSWORD")
saved = {k: os.environ.pop(k, None) for k in other}
check("no PostgreSQL or Oracle demo settings: not available",
      not environment_available("postgresql") and not environment_available("oracle"))
try:
    settings_from_environment(kind="oracle")
    raised = False
except ValueError as exc:
    raised = "ORACLE_HOST" in str(exc) and "ORACLE_SERVICE" in str(exc)
check("missing Oracle demo settings are named", raised)
os.environ.update(PG_HOST="pg", PG_DB="bankdemo", PG_READER_USER="dq_reader", PG_READER_PASSWORD="r2",
                  PG_WRITER_USER="dq_writer", PG_WRITER_PASSWORD="w2",
                  ORACLE_HOST="ora", ORACLE_SERVICE="FREEPDB1", ORACLE_READER_USER="dq_reader",
                  ORACLE_READER_PASSWORD="r3", ORACLE_WRITER_USER="dq", ORACLE_WRITER_PASSWORD="w3")
pg_demo, pg_w = settings_from_environment(kind="postgresql"), settings_from_environment(writer=True, kind="postgresql")
ora_demo, ora_w = settings_from_environment(kind="oracle"), settings_from_environment(writer=True, kind="oracle")
check("PostgreSQL demo settings: database bankdemo, port 5432, the dq_writer login",
      environment_available("postgresql") and (pg_demo.database, pg_demo.port, pg_w.user, pg_demo.kind) == ("bankdemo", 5432, "dq_writer", "postgresql"))
check("Oracle demo settings: service FREEPDB1, port 1521, the DQ writer user",
      environment_available("oracle") and (ora_demo.database, ora_demo.port, ora_w.user, ora_demo.kind) == ("FREEPDB1", 1521, "dq", "oracle"))
for k in other:
    os.environ.pop(k, None)
    if saved[k] is not None:
        os.environ[k] = saved[k]

# ---- 2. showing the scan
'''),
    ],
    "scripts/check_ui_pages.py": [
        ('''at.selectbox[0].select("PostgreSQL (coming in Phase 7)").run()
check("PostgreSQL and Oracle say they come in Phase 7", "Phase 7" in texts(at) and not at.button)
''',
         '''for choice, port, name_box in (("PostgreSQL", 5432, "Database name"),
                               ("Oracle", 1521, "Service name (FREEPDB1 for Oracle Free)"),
                               ("SQL Server", 1433, "Database name")):
    at.selectbox[0].select(choice).run()
    check(f"{choice}: the form shows port {port} and the box '{name_box}'",
          no_crash(at) and at.number_input[0].value == port and name_box in {t.label for t in at.text_input})
    check(f"{choice}: the certificate box is shown for SQL Server only",
          ("Trust the server certificate" in {c.label for c in at.checkbox}) == (choice == "SQL Server"))
at.selectbox[0].select("Oracle").run()
at = press(at, "Connect and scan")
check("Oracle: an empty form is refused and asks for the service name", "the service name is empty" in texts(at))
'''),
    ],
}

EXPECTED = {
    "scripts/check_ui_logic.py": "779ab390d8bd77fea33e231a5a510503",
    "scripts/check_ui_pages.py": "50d066c16a92fbe62ab6cca0b8123acd",
}


def main() -> int:
    problems = 0
    for path, pairs in EDITS.items():
        with open(path, encoding="utf-8") as f:
            text = f.read()
        changed = False
        for old, new in pairs:
            if new in text:
                continue                                  # this piece is already done
            if text.count(old) != 1:
                print(f"PROBLEM {path}: the text to replace is not there exactly once:\n{old[:90]}...")
                problems += 1
                break
            text = text.replace(old, new)
            changed = True
        else:
            if changed:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            fingerprint = hashlib.md5(text.encode("utf-8")).hexdigest()
            state = "OK" if fingerprint == EXPECTED[path] else f"DIFFERENT (fingerprint {fingerprint})"
            print(f"{'changed' if changed else 'already done':<13} {path}  {state}")
            problems += state != "OK"
    print("\nPATCH OK" if not problems else "\nPATCH FAILED: a file with a PROBLEM or DIFFERENT line needs a look. Send me this output")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
