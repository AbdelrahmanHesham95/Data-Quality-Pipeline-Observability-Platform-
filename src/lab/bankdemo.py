"""BankDemo for ANY database: the same tables, the same data, the same 15 planted defects.

On SQL Server the lab is built by the SQL files in mssql/seed. This module builds
the SAME lab through SQLAlchemy, so one definition creates it on PostgreSQL, on
Oracle (and on SQLite, for tests). Every value follows the same rule as the SQL
Server seed, so the answer key (lab.answer_key) holds the same numbers everywhere.

    make_bankdemo(engine)        create the tables and load the data
    ANSWER_KEY                   how many rows of each defect were planted

The engine must belong to a login that may create tables in the schemas core, ref
and lab (a database owner or administrator). The tool's own read-only login is
never used for this.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import (CHAR, TIMESTAMP, BigInteger, CheckConstraint, Column, Date, ForeignKey,
                        Index, Integer, MetaData, Numeric, Sequence, String, Table, Unicode,
                        insert, text)
from sqlalchemy.engine import Engine

TODAY = date(2026, 10, 1)
SCHEMAS = ("ref", "core", "lab")

ANSWER_KEY = [
    ("duplicate_national_id", "core.customer", 20), ("null_email", "core.customer", 40),
    ("invalid_email_format", "core.customer", 20), ("null_birth_date", "core.customer", 10),
    ("future_birth_date", "core.customer", 6), ("unknown_currency_code", "core.account", 12),
    ("unknown_status", "core.account", 10), ("negative_balance", "core.account", 7),
    ("orphan_account_id", "core.transaction", 40), ("negative_amount", "core.transaction", 28),
    ("zero_amount", "core.transaction", 18), ("future_txn_date", "core.transaction", 15),
    ("null_channel", "core.transaction", 206), ("orphan_customer_id", "core.loan", 7),
    ("end_before_start", "core.loan", 5),
]


# ---- the structure -------------------------------------------------------------------------

def define(metadata: MetaData | None = None) -> MetaData:
    """The lab's tables, with generic types that every database understands."""
    md = metadata or MetaData()
    now = text("CURRENT_TIMESTAMP")

    Table("branch", md, Column("branch_id", Integer, primary_key=True, autoincrement=False),
          Column("branch_name", Unicode(100), nullable=False), Column("city", Unicode(60), nullable=False),
          Column("opened_on", Date, nullable=False), schema="ref")
    Table("currency", md, Column("currency_code", CHAR(3), primary_key=True),
          Column("currency_name", Unicode(50), nullable=False), schema="ref")

    Table("customer", md, Column("customer_id", Integer, primary_key=True, autoincrement=False),
          Column("national_id", String(14)), Column("full_name", Unicode(120), nullable=False),
          Column("email", String(120)), Column("phone", String(20)), Column("birth_date", Date),
          Column("branch_id", Integer, ForeignKey("ref.branch.branch_id", name="fk_customer_branch"), nullable=False),
          Column("created_at", TIMESTAMP, nullable=False, server_default=now),
          comment="One row per bank customer", schema="core")
    md.tables["core.customer"].c.national_id.comment = "Government national ID, 14 digits"

    Table("account", md, Column("account_id", Integer, primary_key=True, autoincrement=False),
          Column("account_number", String(20), nullable=False, unique=True),
          Column("customer_id", Integer, ForeignKey("core.customer.customer_id", name="fk_account_customer"), nullable=False),
          Column("currency_code", CHAR(3), nullable=False),          # no foreign key on purpose
          Column("account_type", String(10), nullable=False),
          Column("status", String(10), nullable=False),
          Column("balance", Numeric(18, 2), nullable=False),
          Column("opened_on", Date, nullable=False),
          CheckConstraint("account_type IN ('SAVINGS', 'CURRENT', 'FIXED')", name="ck_account_type"),
          comment="One row per account", schema="core")

    Table("transaction", md, Column("transaction_id", BigInteger, primary_key=True, autoincrement=False),
          Column("account_id", Integer, nullable=False),             # no foreign key on purpose
          Column("txn_type", String(10), nullable=False), Column("amount", Numeric(18, 2), nullable=False),
          Column("txn_date", TIMESTAMP, nullable=False), Column("channel", String(10)), schema="core")

    Table("loan", md, Column("loan_id", Integer, primary_key=True, autoincrement=False),
          Column("customer_id", Integer, nullable=False),            # no foreign key on purpose
          Column("principal", Numeric(18, 2), nullable=False), Column("interest_rate", Numeric(5, 2), nullable=False),
          Column("start_date", Date, nullable=False), Column("end_date", Date),
          Column("status", String(10), nullable=False), schema="core")

    Table("answer_key", md, Column("check_name", String(40), nullable=False),
          Column("table_name", String(40), nullable=False), Column("expected_count", Integer, nullable=False),
          schema="lab")

    Index("ix_transaction_account_date", md.tables["core.transaction"].c.account_id,
          md.tables["core.transaction"].c.txn_date)
    Index("ix_account_customer", md.tables["core.account"].c.customer_id)
    Index("ix_loan_customer", md.tables["core.loan"].c.customer_id)
    Sequence("seq_reference", start=1000, increment=1, metadata=md, schema="core")
    return md


VIEW_SQL = ("CREATE VIEW core.v_account_summary AS "
            "SELECT a.account_id, a.account_number, c.full_name, a.currency_code, a.balance, a.status "
            "FROM core.account a JOIN core.customer c ON c.customer_id = a.customer_id")

# One small procedure and one trigger, written in each database's own language.
# They exist so the scanner has routines and triggers to find. They are optional:
# a database that refuses them still gets the rest of the lab.
EXTRA_OBJECTS = {
    "postgresql": [
        ("procedure core.usp_close_account",
         "CREATE FUNCTION core.usp_close_account(p_account_id integer) RETURNS void LANGUAGE sql AS "
         "$$ UPDATE core.account SET status = 'CLOSED' WHERE account_id = p_account_id $$"),
        ("trigger function core.trg_account_update_fn",
         "CREATE FUNCTION core.trg_account_update_fn() RETURNS trigger LANGUAGE plpgsql AS "
         "$$ BEGIN RETURN NEW; END $$"),
        ("trigger core.trg_account_update",
         "CREATE TRIGGER trg_account_update AFTER UPDATE ON core.account "
         "FOR EACH ROW EXECUTE FUNCTION core.trg_account_update_fn()"),
    ],
    "oracle": [
        ("procedure core.usp_close_account",
         "CREATE OR REPLACE PROCEDURE core.usp_close_account (p_account_id IN NUMBER) AS BEGIN "
         "UPDATE core.account SET status = 'CLOSED' WHERE account_id = p_account_id; END;"),
        ("trigger core.trg_account_update",
         "CREATE OR REPLACE TRIGGER core.trg_account_update AFTER UPDATE ON core.account "
         "FOR EACH ROW BEGIN NULL; END;"),
    ],
}


# ---- the data ------------------------------------------------------------------------------

def _day(offset: int) -> date:
    return TODAY + timedelta(days=offset)


def _money(value: int, divisor: int = 1) -> Decimal:
    return (Decimal(value) / divisor).quantize(Decimal("0.01"))


def rows() -> dict[str, list[dict]]:
    """Every row of every table, built by the same rules as mssql/seed/03_data.sql."""
    out: dict[str, list[dict]] = {}
    out["ref.currency"] = [dict(currency_code=c, currency_name=n) for c, n in
                           [("EGP", "Egyptian Pound"), ("USD", "US Dollar"), ("EUR", "Euro"), ("SAR", "Saudi Riyal")]]
    out["ref.branch"] = [dict(branch_id=i, branch_name=n, city=c, opened_on=date.fromisoformat(d)) for i, n, c, d in [
        (1, "Cairo Main", "Cairo", "2005-03-01"), (2, "Alexandria", "Alexandria", "2008-06-15"),
        (3, "Giza", "Giza", "2012-09-01"), (4, "Mansoura", "Mansoura", "2015-01-20"),
        (5, "Aswan", "Aswan", "2018-11-05")]]

    customers = []
    for i in range(1, 2001):
        key = (i - 1 if i % 100 == 0 else i) * 7919
        if i % 50 == 0:
            email = None
        elif i % 97 == 0:
            email = f"customer{i}.example.com"
        else:
            email = f"customer{i}@example.com"
        if i % 200 == 0:
            born = None
        elif i % 333 == 0:
            born = date(2031, 1, 1)
        else:
            born = _day(-(7300 + (i * 17) % 18000))
        customers.append(dict(
            customer_id=i, national_id="29" + str(key).zfill(12)[-12:], full_name=f"Customer {i}", email=email,
            phone="01" + str(i * 104729).zfill(9)[-9:], birth_date=born, branch_id=(i % 5) + 1,
            created_at=datetime.combine(_day(-(i % 2000)), datetime.min.time())))
    out["core.customer"] = customers

    accounts = []
    for i in range(1, 3001):
        amount = _money((i * 37) % 100000, 10)
        accounts.append(dict(
            account_id=i, account_number=f"ACC{i:010d}", customer_id=((i - 1) % 2000) + 1,
            currency_code="XXX" if i % 250 == 0 else ["EGP", "EGP", "USD", "EUR"][i % 4],
            account_type=["SAVINGS", "CURRENT", "FIXED"][i % 3],
            status="UNKNOWN" if i % 300 == 0 else ["ACTIVE", "ACTIVE", "DORMANT"][i % 3],
            balance=-amount if i % 400 == 0 else amount, opened_on=_day(-(i % 3000))))
    out["core.account"] = accounts

    midnight = datetime.combine(TODAY, datetime.min.time())
    transactions = []
    for i in range(1, 20001):
        base = _money(((i * 13) % 5000) + 1)
        amount = -base if i % 701 == 0 else (Decimal("0.00") if i % 1103 == 0 else base)
        when = datetime(2030, 1, 1) if i % 1301 == 0 else midnight - timedelta(minutes=(i * 37) % 525600)
        transactions.append(dict(
            transaction_id=i, account_id=900000 + i if i % 499 == 0 else ((i - 1) % 3000) + 1,
            txn_type=["DEPOSIT", "WITHDRAW", "TRANSFER"][i % 3], amount=amount, txn_date=when,
            channel=None if i % 97 == 0 else ["ATM", "BRANCH", "ONLINE", "MOBILE"][i % 4]))
    out["core.transaction"] = transactions

    loans = []
    for i in range(1, 801):
        start = -(i % 1500)
        loans.append(dict(
            loan_id=i, customer_id=500000 + i if i % 101 == 0 else i,
            principal=_money(((i * 1237) % 90000) + 10000), interest_rate=_money(8 + (i % 11)),
            start_date=_day(start), end_date=_day(start - 30) if i % 151 == 0 else _day(1825 + start),
            status=["ACTIVE", "CLOSED", "DEFAULT"][i % 3]))
    out["core.loan"] = loans

    out["lab.answer_key"] = [dict(check_name=n, table_name=t, expected_count=c) for n, t, c in ANSWER_KEY]
    return out


# ---- building it ---------------------------------------------------------------------------

def _ordered(md: MetaData):
    return list(md.sorted_tables)


def drop(engine: Engine) -> None:
    """Remove the lab's tables, view and sequence (nothing else is touched)."""
    md = define()
    with engine.begin() as conn:
        try:
            conn.execute(text("DROP VIEW core.v_account_summary"))
        except Exception:
            pass
    md.drop_all(engine, checkfirst=True)


def create(engine: Engine) -> None:
    """Create the tables, the view and the sequence (without any rows)."""
    md = define()
    reference = [t for t in _ordered(md) if t.schema == "ref"]
    md.create_all(engine, tables=reference, checkfirst=True)
    if engine.dialect.name == "oracle":
        # Oracle: a table in one schema may point at a table in another only if its owner was allowed to
        with engine.begin() as conn:
            for t in reference:
                conn.execute(text(f"GRANT REFERENCES ON ref.{t.name} TO core"))
    md.create_all(engine, checkfirst=True)
    with engine.begin() as conn:
        conn.execute(text(VIEW_SQL))


def load(engine: Engine, chunk: int = 2000) -> dict[str, int]:
    """Insert every row. Returns how many rows each table now has."""
    md = define()
    data = rows()
    counts = {}
    with engine.begin() as conn:
        for table in _ordered(md):
            full = f"{table.schema}.{table.name}"
            batch = data.get(full, [])
            for start in range(0, len(batch), chunk):
                conn.execute(insert(table), batch[start:start + chunk])
            counts[full] = len(batch)
    return counts


def extra_objects(engine: Engine) -> list[tuple[str, str]]:
    """Procedures and triggers for this database type, as (label, sql)."""
    return EXTRA_OBJECTS.get(engine.dialect.name, [])


def make_bankdemo(engine: Engine, drop_first: bool = True) -> dict[str, int]:
    """Create and fill the lab. Returns the row count of each table."""
    if drop_first:
        drop(engine)
    create(engine)
    return load(engine)
