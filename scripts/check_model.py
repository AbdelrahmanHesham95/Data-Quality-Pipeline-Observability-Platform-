"""Build a tiny metadata model by hand and print it as JSON.

Usage: python -m scripts.check_model
"""
import json

from src.inspector.model import (Column, DatabaseMeta, ForeignKey, Relationship,
                                 Table)

customer = Table(
    schema="core", name="customer",
    columns=[Column("customer_id", "int", nullable=False, is_primary_key=True),
             Column("email", "varchar(120)")],
    primary_key=["customer_id"],
)
account = Table(
    schema="core", name="account",
    columns=[Column("account_id", "int", nullable=False, is_primary_key=True),
             Column("customer_id", "int", nullable=False)],
    primary_key=["account_id"],
    foreign_keys=[ForeignKey("FK_account_customer", ["customer_id"],
                             "core", "customer", ["customer_id"])],
)
db = DatabaseMeta(
    name="Demo", dialect="mssql", schemas=["core"], tables=[customer, account],
    relationships=[Relationship("core.account", ["customer_id"],
                                "core.customer", ["customer_id"])],
)

text = db.to_json()
data = json.loads(text)                       # proves the JSON is valid
print(text)
print()
print(f"tables: {len(data['tables'])}, relationships: {len(data['relationships'])}")
print("lookup core.account ->", db.table("CORE.ACCOUNT").full_name)
