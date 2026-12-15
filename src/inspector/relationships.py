"""Find links between tables that the database never declared as foreign keys.

Two signals are combined:
  1. the NAME  - orders.customer_id looks like it points at customer.customer_id
  2. the DATA  - almost every value in the column really exists in that key

A candidate is kept only when both signals agree. The confidence score is
0.4 * name score + 0.6 * share of values found in the other table.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.inspector.model import DatabaseMeta, Relationship, Table

NAME_SAME = 1.0        # same column name as the key, e.g. account_id = account_id
NAME_TABLE_SUFFIX = 0.7  # table name + suffix, e.g. customer_id -> customer.id
SUFFIXES = ("id", "code", "key", "no", "number")
MIN_OVERLAP = 0.90     # at least 90% of the values must exist in the key
MIN_CONFIDENCE = 0.80


@dataclass
class Candidate:
    child: Table
    child_column: str
    parent: Table
    parent_column: str
    name_score: float


def _keys(table: Table) -> list[str]:
    """Single-column keys of a table: its primary key and unique constraints."""
    keys = []
    if len(table.primary_key) == 1:
        keys.append(table.primary_key[0])
    keys += [u[0] for u in table.unique_constraints if len(u) == 1]
    return list(dict.fromkeys(keys))


def _col_type(table: Table, column: str) -> str:
    for c in table.columns:
        if c.name == column:
            return c.generic_type
    return "unknown"


def _name_score(child_col: str, parent: Table, key: str) -> float:
    child_col, key = child_col.lower(), key.lower()
    if child_col == key and key != "id":
        return NAME_SAME
    stems = {parent.name.lower(), parent.name.lower().rstrip("s")}
    for stem in stems:
        for suffix in SUFFIXES:
            if child_col in (f"{stem}_{suffix}", f"{stem}{suffix}") and key in (suffix, child_col):
                return NAME_TABLE_SUFFIX
    return 0.0


def find_candidates(meta: DatabaseMeta) -> list[Candidate]:
    """Pairs (child column, parent key) whose names and types fit. No data is read."""
    tables = [t for t in meta.tables if t.kind == "table"]
    declared = {(r.from_table, c) for r in meta.relationships if r.declared
                for c in r.from_columns}
    found = []
    for child in tables:
        for col in child.columns:
            if (child.full_name, col.name) in declared:
                continue                      # already a real foreign key
            for parent in tables:
                if parent is child:
                    continue
                for key in _keys(parent):
                    if col.generic_type != _col_type(parent, key) or col.generic_type == "unknown":
                        continue
                    score = _name_score(col.name, parent, key)
                    if score > 0:
                        found.append(Candidate(child, col.name, parent, key, score))
    return found


def measure_overlap(engine: Engine, c: Candidate) -> tuple[int, int]:
    """Return (non-null values in the child column, how many exist in the parent key)."""
    prep = engine.dialect.identifier_preparer
    q = prep.quote                                    # quotes only when the database needs it
    child = f"{prep.quote_schema(c.child.schema)}.{q(c.child.name)}"
    parent = f"{prep.quote_schema(c.parent.schema)}.{q(c.parent.name)}"
    cc, pc = q(c.child_column), q(c.parent_column)
    sql = (f"SELECT COUNT(*) AS n_values, COUNT(p.{pc}) AS n_found "
           f"FROM {child} c LEFT JOIN {parent} p ON p.{pc} = c.{cc} "
           f"WHERE c.{cc} IS NOT NULL")
    with engine.connect() as conn:
        row = conn.execute(text(sql)).one()
    return int(row[0]), int(row[1] or 0)


def infer_relationships(engine: Engine, meta: DatabaseMeta,
                        min_overlap: float = MIN_OVERLAP,
                        min_confidence: float = MIN_CONFIDENCE) -> list[Relationship]:
    """Return the relationships the database did not declare but the data shows."""
    result = []
    for c in find_candidates(meta):
        try:
            n_values, n_found = measure_overlap(engine, c)
        except Exception:
            continue                          # a table this login cannot read: leave that pair out, keep scanning
        if n_values == 0:
            continue
        overlap = n_found / n_values
        confidence = round(0.4 * c.name_score + 0.6 * overlap, 2)
        if overlap < min_overlap or confidence < min_confidence:
            continue
        result.append(Relationship(
            from_table=c.child.full_name, from_columns=[c.child_column],
            to_table=c.parent.full_name, to_columns=[c.parent_column],
            declared=False, confidence=confidence,
            evidence=(f"names match ({c.name_score:.1f}); {n_found} of {n_values} values "
                      f"({overlap:.1%}) exist in {c.parent.full_name}.{c.parent_column}"),
        ))
    result.sort(key=lambda r: (-r.confidence, r.from_table))
    return result
