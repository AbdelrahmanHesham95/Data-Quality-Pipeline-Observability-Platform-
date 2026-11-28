"""Can the tool reach a warehouse target, and may it write there?

Usage: python -m scripts.ping_warehouse            (every target named in the container's settings)
       python -m scripts.ping_warehouse local
       python -m scripts.ping_warehouse azure

For each target it says which settings are missing, or whether the connection works, or the reason in plain
words (a wrong password, an Azure firewall that does not know this computer yet, a database that is not there).
It then proves the login may create, fill and drop a table (in a schema called dq_load) and leaves nothing behind.
Passwords are never printed.
"""
from __future__ import annotations

import sys

from src.warehouse.loader import Options, prepare_target
from src.warehouse.targets import ENV_NAMES, LABELS, TargetError, open_target


def ping(key: str) -> bool:
    print(f"{LABELS[key]}")
    try:
        target = open_target(key)
    except TargetError as exc:
        print(f"  cannot use it: {exc}")
        return False
    print(f"  connected: {target.label}")
    why = prepare_target(target.engine, Options())
    if why:
        print(f"  but it cannot be written to: {why}")
        return False
    print("  write test passed (a table was created, filled and dropped in dq_load)")
    print(f"  OK {key}")
    return True


def main(argv: list[str]) -> int:
    keys = argv or list(ENV_NAMES)
    unknown = [k for k in keys if k not in ENV_NAMES]
    if unknown:
        print(f"unknown target '{unknown[0]}' (choose from: {', '.join(ENV_NAMES)})")
        return 2
    outcomes = [ping(k) for k in keys]
    return 0 if all(outcomes) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
