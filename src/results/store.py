"""Save check results into any database, through a small class.

    store = ResultStore(engine, schema="dq")
    store.create()                           # creates the tables if they are missing
    run = RunInfo(database_name="BankDemo", dialect="mssql", pack_name="bankdemo")
    store.save(run, results)                 # one transaction: the run and all its results

The class does not know which database it talks to: the engine decides.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import desc, inspect, select, text
from sqlalchemy.engine import Engine

from src.checks.runner import CheckResult, _plain, summarize
from src.results.schema import build_tables

# A sample filter decides what part of a result's sample is allowed to be saved.
# It receives the result and returns (columns, rows). Step 4.7 uses it to mask
# sensitive columns before anything is written.
SampleFilter = Callable[[CheckResult], "tuple[list[str], list[list]]"]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


@dataclass
class RunInfo:
    database_name: str
    dialect: str
    pack_name: str = ""
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    started_at: datetime = field(default_factory=_now)
    finished_at: datetime | None = None


class ResultStore:
    def __init__(self, engine: Engine, schema: str | None = None,
                 max_sample_rows: int = 100, sample_filter: SampleFilter | None = None):
        self.engine = engine
        self.schema = schema or None
        self.max_sample_rows = max_sample_rows
        self.sample_filter = sample_filter
        self.runs, self.results = build_tables(self.schema)

    # ---- setup -----------------------------------------------------------

    def create(self) -> None:
        """Create the schema (if allowed) and the two tables (if missing)."""
        if self.schema and not inspect(self.engine).has_schema(self.schema):
            if self.engine.dialect.name == "oracle":
                raise RuntimeError(
                    f"the Oracle user '{self.schema}' does not exist. In Oracle a schema is a user, and the "
                    f"tool's login may not create users: ask the administrator to create it (or save elsewhere)")
            try:
                with self.engine.begin() as conn:
                    conn.execute(text(f'CREATE SCHEMA "{self.schema}"'
                                      if self.engine.dialect.name != "mssql" else f"CREATE SCHEMA [{self.schema}]"))
            except Exception as exc:
                raise RuntimeError(
                    f"schema '{self.schema}' does not exist and could not be created: "
                    f"{' '.join(str(getattr(exc, 'orig', exc)).split())[:200]}") from exc
        self.runs.metadata.create_all(self.engine, checkfirst=True)

    # ---- writing ---------------------------------------------------------

    def save_run(self, run: RunInfo, results: list[CheckResult], conn=None) -> None:
        """Save one row that summarises a whole run."""
        s = summarize(results)
        row = dict(run_id=run.run_id, database_name=run.database_name, dialect=run.dialect,
                   pack_name=run.pack_name or None, started_at=run.started_at,
                   finished_at=run.finished_at or _now(),
                   checks_total=s["checks"], checks_passed=s["pass"], checks_failed=s["fail"],
                   checks_error=s["error"], checks_skipped=s["skipped"],
                   failed_rows_total=s["failed_rows"])
        self._execute(conn, self.runs.insert(), row)

    def save_check_result(self, run_id: str, result: CheckResult, conn=None) -> None:
        """Save one check's result, with its (limited, possibly masked) sample."""
        if self.sample_filter:
            columns, rows = self.sample_filter(result)
        else:
            columns, rows = result.sample_columns, result.sample_rows
        rows = [[_plain(v) for v in r] for r in rows[: self.max_sample_rows]]
        row = dict(run_id=run_id, check_id=result.check_id, check_type=result.check_type,
                   table_name=result.table or None, column_names=", ".join(result.columns) or None,
                   severity=result.severity, description=result.description or None,
                   status=result.status, total_rows=result.total_rows,
                   failed_rows=result.failed_rows, failed_pct=result.failed_pct,
                   threshold_pct=result.threshold_pct, duration_ms=result.duration_ms,
                   error_message=result.error or None,
                   sample_columns=json.dumps(list(columns), ensure_ascii=False) if rows else None,
                   sample_rows=json.dumps(rows, ensure_ascii=False) if rows else None)
        self._execute(conn, self.results.insert(), row)

    def save(self, run: RunInfo, results: list[CheckResult]) -> str:
        """Save the run and all its results in ONE transaction: all or nothing."""
        with self.engine.begin() as conn:
            self.save_run(run, results, conn)
            for result in results:
                self.save_check_result(run.run_id, result, conn)
        return run.run_id

    def _execute(self, conn, statement, row: dict) -> None:
        if conn is not None:
            conn.execute(statement, row)
        else:
            with self.engine.begin() as own:
                own.execute(statement, row)

    # ---- reading ---------------------------------------------------------

    def list_runs(self, limit: int = 20) -> list[dict]:
        query = select(self.runs).order_by(desc(self.runs.c.started_at), desc(self.runs.c.run_id)).limit(limit)
        with self.engine.connect() as conn:
            return [_clean(dict(r._mapping)) for r in conn.execute(query)]

    def get_run(self, run_id: str) -> dict | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(self.runs).where(self.runs.c.run_id == run_id)).first()
        return _clean(dict(row._mapping)) if row else None

    def get_results(self, run_id: str) -> list[dict]:
        query = select(self.results).where(self.results.c.run_id == run_id).order_by(self.results.c.check_id)
        with self.engine.connect() as conn:
            rows = [_clean(dict(r._mapping)) for r in conn.execute(query)]
        for r in rows:
            r["sample_columns"] = json.loads(r["sample_columns"]) if r["sample_columns"] else []
            r["sample_rows"] = json.loads(r["sample_rows"]) if r["sample_rows"] else []
        return rows


def _clean(row: dict) -> dict:
    """Decimals become floats so results look the same on every database."""
    return {k: (float(v) if hasattr(v, "as_tuple") else v) for k, v in row.items()}
