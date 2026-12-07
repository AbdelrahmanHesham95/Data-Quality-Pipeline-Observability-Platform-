"""The guided flow: connect to any database, pick what to copy, stage it, check it, transform it, move it.

Importing anything from this package installs the type rules of src/flow/dialects.py, so a table is created
correctly on all four databases (PostgreSQL, SQL Server, Oracle, Teradata), whichever page or script makes it.
"""
from src.flow import dialects

__all__ = ["dialects"]
