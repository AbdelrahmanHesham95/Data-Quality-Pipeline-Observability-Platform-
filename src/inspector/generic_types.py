"""Turn each database's own type names into a small set of generic types.

Every database spells types differently (nvarchar, varchar2, text, ...).
The checks only need to know the family, so we map them to seven:

    string  integer  decimal  date  timestamp  boolean  binary

plus "time" and "unknown" for the rare leftovers.
"""
from __future__ import annotations

import re

from src.inspector.model import DatabaseMeta

GENERIC_TYPES = ("string", "integer", "decimal", "date", "timestamp",
                 "time", "boolean", "binary", "unknown")

_FAMILIES = {
    "string": [
        "char", "varchar", "nchar", "nvarchar", "text", "ntext", "character",
        "character varying", "bpchar", "varchar2", "nvarchar2", "clob", "nclob",
        "uuid", "uniqueidentifier", "xml", "json", "jsonb", "sysname", "name",
    ],
    "integer": [
        "int", "integer", "bigint", "smallint", "tinyint", "int2", "int4",
        "int8", "serial", "bigserial", "smallserial",
    ],
    "decimal": [
        "decimal", "numeric", "money", "smallmoney", "float", "real",
        "double precision", "double", "float4", "float8", "binary_float",
        "binary_double",
    ],
    "date": ["date"],
    "timestamp": [
        "datetime", "datetime2", "smalldatetime", "datetimeoffset", "timestamp",
        "timestamp without time zone", "timestamp with time zone", "timestamptz",
        "timestamp with local time zone",
    ],
    "time": ["time", "time without time zone", "time with time zone", "timetz"],
    "boolean": ["bit", "boolean", "bool"],
    "binary": ["binary", "varbinary", "image", "bytea", "blob", "raw", "long raw"],
}
_LOOKUP = {name: family for family, names in _FAMILIES.items() for name in names}


def generic_type(native_type: str, dialect: str = "") -> str:
    """Return the generic family for a native type such as 'nvarchar(100)'."""
    t = (native_type or "").lower().strip()
    t = re.split(r"\s+collate\s", t)[0]   # drop a trailing COLLATE "..." part
    base = re.sub(r"\s+", " ", re.sub(r"\(.*?\)", "", t)).strip()

    # Oracle: DATE holds a time too, and NUMBER(p,0) is a whole number.
    if dialect == "oracle":
        if base == "date":
            return "timestamp"
        if base in ("number", "numeric"):
            args = re.search(r"\((.*?)\)", t)
            if args:
                parts = [p.strip() for p in args.group(1).split(",")]
                if len(parts) == 1 or parts[1] == "0":
                    return "integer"
            return "decimal"

    return _LOOKUP.get(base, "unknown")


def apply_generic_types(meta: DatabaseMeta) -> None:
    """Fill in Column.generic_type for every column in the scan."""
    for table in meta.tables:
        for column in table.columns:
            column.generic_type = generic_type(column.native_type, meta.dialect)
