"""Hide sensitive values before a sample of bad rows is saved.

A sample of bad rows is only useful if you can tell WHICH rows are bad, so we
keep the key columns readable and hide the personal data:

    hash    national_id, passport, iban ...   a short fingerprint such as h:3fa9c1d2e4b7.
                                              The same value always gives the same
                                              fingerprint, so two rows with the same
                                              national id are still visibly the same
                                              row pair, but nobody can read the id.
    shape   email, phone, mobile ...          letters and digits become *, punctuation
                                              stays, so "customer97.example.com" still
                                              shows that the @ is missing.
    redact  password, secret, token ...       replaced by [REDACTED].

How a column is found:
    1. you flagged it (policy.extra) or cleared it (policy.safe)
    2. its name says it is sensitive
    3. its values look like emails or long digit strings, whatever the name

Empty values (NULL) are never hidden: knowing a value is missing is the point
of a not-null check. Hashes use a secret salt, because national ids have a
known structure and would be easy to guess without one.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from src.checks.runner import CheckResult

MODES = ("hash", "shape", "redact")
SALT_FILE = "output/.mask_salt"

REDACT_WORDS = {"password", "passwd", "pwd", "secret", "token"}
HASH_WORDS = {"national", "nid", "ssn", "passport", "iban", "cvv", "taxid"}
SHAPE_WORDS = {"email", "mail", "phone", "mobile", "msisdn"}
LONG_NAMES = ("nationalid", "passport", "password", "creditcard", "cardnumber", "taxid", "socialsecurity")

EMAIL_VALUE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DIGITS_VALUE = re.compile(r"^\+?\d{10,}$")


def get_salt(path: str = SALT_FILE) -> str:
    """The secret salt: DQ_MASK_SALT if set, otherwise a random one kept in a private file."""
    if os.environ.get("DQ_MASK_SALT"):
        return os.environ["DQ_MASK_SALT"]
    file = Path(path)
    if file.exists() and file.read_text().strip():
        return file.read_text().strip()
    file.parent.mkdir(parents=True, exist_ok=True)
    salt = secrets.token_hex(16)
    file.write_text(salt)
    file.chmod(0o600)
    return salt


def mode_from_name(column: str) -> str | None:
    """What the column's name says: 'redact', 'hash', 'shape' or None."""
    name = column.lower()
    tokens = set(re.split(r"[^a-z0-9]+", name)) - {""}
    compact = re.sub(r"[^a-z0-9]", "", name)
    if tokens & REDACT_WORDS or "password" in compact:
        return "redact"
    if (tokens & HASH_WORDS or ("tax" in tokens and "id" in tokens)
            or ("card" in tokens and tokens & {"number", "no", "num"})
            or any(word in compact for word in LONG_NAMES)):
        return "hash"
    if tokens & SHAPE_WORDS:
        return "shape"
    return None


@dataclass
class MaskPolicy:
    salt: str
    extra: dict[str, str] = field(default_factory=dict)   # flagged columns -> mode
    safe: set[str] = field(default_factory=set)           # columns that must NOT be hidden
    detect_values: bool = True

    def __post_init__(self):
        if not self.salt:
            raise ValueError("a salt is required: hashes without one are easy to guess")
        self.extra = {k.lower(): v for k, v in self.extra.items()}
        self.safe = {s.lower() for s in self.safe}
        for spec, mode in self.extra.items():
            if mode not in MODES:
                raise ValueError(f"mode '{mode}' for {spec} must be one of: {', '.join(MODES)}")

    # ---- deciding -----------------------------------------------------

    def mode_for(self, table: str, column: str, values: list) -> str | None:
        keys = (f"{table}.{column}".lower(), column.lower())
        if any(k in self.safe for k in keys):
            return None
        for k in keys:
            if k in self.extra:
                return self.extra[k]
        by_name = mode_from_name(column)
        if by_name:
            return by_name
        if self.detect_values:
            for v in values:
                if isinstance(v, str) and (EMAIL_VALUE.match(v.strip()) or DIGITS_VALUE.match(v.strip())):
                    return "hash"
        return None

    # ---- hiding -------------------------------------------------------

    def hide(self, value, mode: str):
        if value is None:
            return None                                  # a missing value is not sensitive
        text = str(value)
        if mode == "redact":
            return "[REDACTED]"
        if mode == "shape":
            return "".join("*" if ch.isalnum() else ch for ch in text)
        digest = hmac.new(self.salt.encode("utf-8"), text.strip().encode("utf-8"), hashlib.sha256)
        return "h:" + digest.hexdigest()[:12]

    def apply(self, table: str, columns: list[str], rows: list[list]) -> tuple[list[str], list[list]]:
        """Return (columns, rows) with sensitive columns hidden. The input is not changed."""
        modes = [self.mode_for(table, c, [r[i] for r in rows if i < len(r)]) for i, c in enumerate(columns)]
        masked = [[v if modes[i] is None else self.hide(v, modes[i]) for i, v in enumerate(row)] for row in rows]
        return list(columns), masked

    def sensitive_columns(self, result: CheckResult) -> dict[str, str]:
        """Which columns of this result's sample would be hidden, and how."""
        out = {}
        for i, c in enumerate(result.sample_columns):
            mode = self.mode_for(result.table, c, [r[i] for r in result.sample_rows if i < len(r)])
            if mode:
                out[c] = mode
        return out


def mask_sample(policy: MaskPolicy):
    """A sample filter for ResultStore: hides sensitive columns before saving."""
    def sample_filter(result: CheckResult):
        return policy.apply(result.table, result.sample_columns, result.sample_rows)
    return sample_filter


def default_policy(extra: dict[str, str] | None = None, safe: set[str] | None = None) -> MaskPolicy:
    return MaskPolicy(salt=get_salt(), extra=extra or {}, safe=safe or set())
