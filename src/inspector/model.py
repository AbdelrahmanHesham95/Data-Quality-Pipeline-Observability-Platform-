"""The metadata model: a plain description of what a database contains.

Every other part of the tool (scanner, checks, web page) speaks in these
classes, so they work the same for SQL Server, PostgreSQL and Oracle.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field


@dataclass
class ColumnProfile:
    """What the data in one column looks like (filled in by Step 3.6)."""
    rows: int
    non_null: int
    null_count: int
    null_pct: float
    distinct: int | None = None
    min_value: str | None = None
    max_value: str | None = None
    top_values: list[list] = field(default_factory=list)   # [[value, count], ...]
    sampled: bool = False


@dataclass
class Column:
    name: str
    native_type: str                  # as the database writes it, e.g. "nvarchar(100)"
    generic_type: str = "unknown"     # filled in by Step 3.4 (string, integer, ...)
    nullable: bool = True
    default: str | None = None
    comment: str | None = None
    is_primary_key: bool = False
    profile: ColumnProfile | None = None


@dataclass
class Index:
    name: str
    columns: list[str]
    unique: bool = False


@dataclass
class ForeignKey:
    name: str | None
    columns: list[str]
    ref_schema: str
    ref_table: str
    ref_columns: list[str]


@dataclass
class CheckConstraint:
    name: str | None
    definition: str


@dataclass
class Table:
    schema: str
    name: str
    kind: str = "table"               # "table" or "view"
    columns: list[Column] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    unique_constraints: list[list[str]] = field(default_factory=list)
    indexes: list[Index] = field(default_factory=list)
    check_constraints: list[CheckConstraint] = field(default_factory=list)
    comment: str | None = None
    row_count: int | None = None
    definition: str | None = None     # the SQL text of a view

    @property
    def full_name(self) -> str:
        return f"{self.schema}.{self.name}"


@dataclass
class Routine:
    schema: str
    name: str
    kind: str                         # "procedure" or "function"


@dataclass
class Trigger:
    schema: str
    name: str
    table_schema: str
    table_name: str


@dataclass
class Sequence:
    schema: str
    name: str
    data_type: str | None = None
    start_value: int | None = None
    increment: int | None = None


@dataclass
class Relationship:
    """A link between two tables, declared by the database or inferred by the tool."""
    from_table: str                   # "core.account"
    from_columns: list[str]
    to_table: str                     # "core.customer"
    to_columns: list[str]
    declared: bool = True             # False means the tool inferred it
    confidence: float = 1.0           # 1.0 for declared, 0 to 1 for inferred
    evidence: str = ""                # why the tool thinks so


@dataclass
class DatabaseMeta:
    name: str
    dialect: str                      # "mssql", "postgresql", "oracle"
    version: str = ""
    scanned_at: str = ""
    schemas: list[str] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    routines: list[Routine] = field(default_factory=list)
    triggers: list[Trigger] = field(default_factory=list)
    sequences: list[Sequence] = field(default_factory=list)
    relationships: list[Relationship] = field(default_factory=list)

    def table(self, full_name: str) -> Table | None:
        for t in self.tables:
            if t.full_name.lower() == full_name.lower():
                return t
        return None

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)
