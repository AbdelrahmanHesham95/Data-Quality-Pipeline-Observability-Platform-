"""A job: the whole flow written down in one file, without any password.

A job file (YAML) holds everything a person chose on the guided page: where the data comes from, which tables and
columns are copied, where the staging copy and the final tables go, the checks, the transformations and how the move
is done. It can be read by the page, by `python -m scripts.run_flow job.yml`, and by a scheduler such as Airflow.

Passwords are NEVER in the file. A connection names the setting that holds its password:

    source:
      kind: mssql
      host: mssql
      port: 1433
      database: BankDemo
      user: dq_reader
      password_env: DQ_SOURCE_PASSWORD     # the password is read from this environment variable when the job runs

or it names a login the container already knows:  {preset: lab_mssql}.

    Job.to_yaml() / Job.from_yaml(text)    write and read the file; a mistake is explained in words
    Job.problems()                         what is missing or wrong, without connecting to anything
    resolve(spec, env)                     the Connection for a source, staging or warehouse entry
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import yaml

from src.checks.definition import CheckConfigError, CheckDef, parse_checks
from src.flow.connections import Connection, preset
from src.flow.fixes import FixChoice
from src.flow.selection import Selection, validate_where
from src.results.masking import MODES
from src.staging.mover import MoveOptions
from src.staging.stage import StageOptions
from src.staging.transform import TableTransform, TransformError, parse_transforms

VERSION = 1
SAME = "same"                                    # the warehouse is the staging database
NAME = re.compile(r"[A-Za-z0-9_.-]+$")
SCHEMA_KEYS = ("staging", "clean", "reject", "log")
DEFAULT_SCHEMAS = {"staging": "stg", "clean": "curated", "reject": "curated_reject", "log": "dq_load"}
MOVE_KEYS = ("scope", "severities", "max_reject_pct", "cascade", "copy_rejects")


class JobError(ValueError):
    """The job file cannot be used. The message lists the mistakes in plain words."""


def connection_spec(connection: Connection, password_env: str) -> dict:
    """The entry of a job for a connection typed on the page: everything except the password."""
    return {**connection.public(), "password_env": password_env}


def resolve(spec, env: dict) -> Connection:
    """The Connection for a source, staging or warehouse entry. ValueError (plain words) when it cannot be made."""
    if not isinstance(spec, dict):
        raise ValueError("the connection must be a block of key: value lines")
    if spec.get("preset"):
        return preset(str(spec["preset"]), writer=bool(spec.get("writer", False)))
    name = spec.get("password_env")
    if not name:
        raise ValueError("the connection must name the setting that holds its password (password_env)")
    if name not in env or not env[name]:
        raise ValueError(f"the setting {name} (the password of {spec.get('user', '?')}@{spec.get('host', '?')}) is not set")
    return Connection.from_public(spec, password=env[name])


def _spec_problems(label: str, spec) -> list[str]:
    if not isinstance(spec, dict):
        return [f"{label}: must be a block of key: value lines"]
    if spec.get("preset"):
        return []
    found = [f"{label}: {p}" for p in Connection.from_public(spec, "x").problems() if p != "the password is empty"]
    if not spec.get("password_env"):
        found.append(f"{label}: password_env is missing (the name of the setting that holds the password)")
    if "password" in spec:
        found.append(f"{label}: a job file never holds a password; use password_env")
    return found


@dataclass
class Job:
    name: str = "my_job"
    source: dict = field(default_factory=dict)
    staging: dict = field(default_factory=dict)
    warehouse: object = SAME                     # a connection entry, or "same"
    schemas: dict = field(default_factory=lambda: dict(DEFAULT_SCHEMAS))
    selection: Selection = field(default_factory=Selection)
    checks: list[CheckDef] = field(default_factory=list)
    transforms: dict[str, TableTransform] = field(default_factory=dict)
    fixes: list[FixChoice] = field(default_factory=list)          # one fix per failing check, made on the staging copy
    move: dict = field(default_factory=lambda: {"scope": "clean", "severities": ["error", "warning"],
                                                "max_reject_pct": 50.0, "cascade": True, "copy_rejects": True})

    # ---- the options of the two steps -----------------------------------------------------------------

    def stage_options(self) -> StageOptions:
        return StageOptions(stage_schema=self.schemas.get("staging", "stg"))

    def move_options(self) -> MoveOptions:
        move = self.move
        return MoveOptions(severities=tuple(move.get("severities", ("error", "warning"))),
                           max_reject_pct=float(move.get("max_reject_pct", 50.0)),
                           copy_rejects=bool(move.get("copy_rejects", True)), cascade=bool(move.get("cascade", True)),
                           clean_schema=self.schemas.get("clean", "curated"),
                           reject_schema=self.schemas.get("reject", "curated_reject"),
                           log_schema=self.schemas.get("log", "dq_load"), scope=str(move.get("scope", "clean")),
                           table_names=dict(move.get("tables") or {}))

    # ---- looking at it --------------------------------------------------------------------------------

    def problems(self) -> list[str]:
        found = []
        if not NAME.match(self.name or ""):
            found.append("the job name must be letters, digits, _ . or -")
        found += _spec_problems("source", self.source)
        found += _spec_problems("staging", self.staging)
        if self.warehouse != SAME:
            found += _spec_problems("warehouse", self.warehouse)
        unknown = sorted(set(self.schemas) - set(SCHEMA_KEYS))
        if unknown:
            found.append("schemas: unknown name(s) " + ", ".join(unknown) + f" (use {', '.join(SCHEMA_KEYS)})")
        found += self.stage_options().problems() + self.move_options().problems()
        if self.stage_options().stage_schema in (self.schemas.get("clean"), self.schemas.get("reject"), self.schemas.get("log")) \
                and (self.warehouse == SAME):
            found.append("schemas: the staging schema must have a name of its own when staging and the warehouse are the same database")
        found += self._selection_problems()
        ids = [c.id for c in self.checks]
        found += [f"checks: the id {i} is used twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
        for name in self.transforms:
            if name not in self.selection.picks:
                found.append(f"transforms: {name} is not one of the selected tables")
        found += self._fix_problems(ids)
        return found

    def _fix_problems(self, check_ids: list[str]) -> list[str]:
        found, seen = [], set()
        for fix in self.fixes:
            if fix.check not in check_ids:
                found.append(f"fixes: {fix.check} is not one of the checks")
            if fix.check in seen:
                found.append(f"fixes: {fix.check} has more than one fix (choose one)")
            seen.add(fix.check)
            if fix.option == "set_value" and fix.value in (None, ""):
                found.append(f"fixes: {fix.check}: 'set_value' needs a value")
        return found

    def _selection_problems(self) -> list[str]:
        """What can be said about the selection without a scan: a filter that is refused, a bad way to hide, a limit."""
        found = [] if self.selection.picks else ["select: no table is selected"]
        for name, pick in self.selection.picks.items():
            found += [f"select: {name}: {why}" for why in validate_where(pick.where)]
            found += [f"select: {name}: '{mode}' is not a way to hide {column} (use {', '.join(MODES)})"
                      for column, mode in pick.hide.items() if mode not in MODES]
            if pick.row_limit < 0:
                found.append(f"select: {name}: the row limit cannot be negative")
        return found

    # ---- writing and reading --------------------------------------------------------------------------

    def to_yaml(self) -> str:
        data = {"job": self.name, "version": VERSION, "source": self.source, "staging": self.staging,
                "warehouse": self.warehouse, "schemas": self.schemas, "select": self.selection.to_dict(),
                "checks": [_check_dict(c) for c in self.checks]}
        if any(not t.empty for t in self.transforms.values()):
            from src.flow.transform_pick import transforms_yaml
            data["transforms"] = yaml.safe_load(transforms_yaml(self.transforms))["tables"]
        if self.fixes:
            data["fixes"] = [f.to_dict() for f in self.fixes]
        data["move"] = self.move
        header = "# A job of the guided flow. It holds no password: each connection names the setting that does.\n"
        return header + yaml.safe_dump(data, sort_keys=False, default_flow_style=None, width=120, allow_unicode=True)

    @staticmethod
    def from_yaml(text: str) -> "Job":
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            raise JobError("the job file is not valid YAML") from None
        if not isinstance(data, dict) or "job" not in data:
            raise JobError("the file must start with 'job: <name>'")
        if data.get("version", VERSION) != VERSION:
            raise JobError(f"this job file has version {data.get('version')}; this tool reads version {VERSION}")
        errors = []
        job = Job(name=str(data["job"]), source=data.get("source") or {}, staging=data.get("staging") or {},
                  warehouse=data.get("warehouse", SAME))
        job.schemas = {**DEFAULT_SCHEMAS, **(data.get("schemas") or {})}
        try:
            job.selection = Selection.from_dict(data.get("select") or {})
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"select: {exc}")
        try:
            job.checks = parse_checks({"checks": data.get("checks") or []}) if data.get("checks") else []
        except CheckConfigError as exc:
            errors.append("checks: " + str(exc).replace("\n", "; "))
        if data.get("transforms"):
            try:
                job.transforms = parse_transforms({"tables": data["transforms"]})
            except TransformError as exc:
                errors.append("transforms: " + str(exc))
        try:
            job.fixes = [FixChoice.from_dict(f) for f in (data.get("fixes") or [])]
        except ValueError as exc:
            errors.append("fixes: " + str(exc))
        job.move = {**Job().move, **(data.get("move") or {})}
        if errors:
            raise JobError("; ".join(errors))
        return job


def _check_dict(check: CheckDef) -> dict:
    body = {"id": check.id, "type": check.type}
    if check.table:
        body["table"] = check.table
    if check.columns:
        body["columns"] = list(check.columns)
    if check.params:
        body["params"] = dict(check.params)
    body.update(severity=check.severity, threshold_pct=check.threshold_pct)
    if check.description:
        body["description"] = check.description
    if not check.enabled:
        body["enabled"] = False
    return body
