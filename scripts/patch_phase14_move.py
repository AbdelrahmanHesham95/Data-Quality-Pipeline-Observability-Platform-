"""Phase 14.3: the move can give each table a name of your choice in the warehouse, and step 6 of the new page uses it.

Usage: python3 scripts/patch_phase14_move.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)
Run it after scripts/patch_phase14_menu.py, and after the new files of this step are written (src/flow/guided_move.py and
src/ui/guided_move.py): it adds step 6 to the page.

Until now a table core.account always became core_account in the warehouse. Now the options of the move can hold a
list "source table -> name in the warehouse" (MoveOptions.table_names), and the job file can hold it too:

    move:
      tables:
        core.account: customer_accounts

A table that is not in the list keeps its usual name, so every older job file works as before. The names must start with
a letter or _, use only letters, digits and _, and two tables must not get the same name. It changes four files
(src/staging/mover.py, src/flow/job.py, src/ui/page_guided.py and the test scripts/check_ui_guided2.py, whose last check
now expects step 6 to be the move) by replacing exact pieces of text, then checks the result against a fingerprint.
Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'src/staging/mover.py': [
        ('''from src.staging.transform import Prepared, TableTransform, now_utc, prepare
''',
         '''from src.staging.transform import NAME, Prepared, TableTransform, now_utc, prepare
'''),
        ('''    scope: str = "clean"

    def problems(self) -> list[str]:
        found = super().problems()
        if self.scope not in SCOPES:
            found.append(f"scope '{self.scope}' must be one of: {', '.join(SCOPES)}")
        return found

    def signature(self) -> tuple:
        return super().signature() + (self.scope,)
''',
         '''    scope: str = "clean"
    table_names: dict = field(default_factory=dict)       # source table -> its name in the warehouse (default: core_account)

    def problems(self) -> list[str]:
        found = super().problems()
        if self.scope not in SCOPES:
            found.append(f"scope '{self.scope}' must be one of: {', '.join(SCOPES)}")
        for source, new in sorted(self.table_names.items()):
            if not NAME.match(str(new)):
                found.append(f"the name '{new}' for {source} must start with a letter or _ and use only letters, digits and _")
        used: dict[str, str] = {}
        for source in sorted(self.table_names):
            other = used.setdefault(str(self.table_names[source]).lower(), source)
            if other != source:
                found.append(f"{source} and {other} would both be called {self.table_names[source]}")
        return found

    def signature(self) -> tuple:
        return super().signature() + (self.scope, tuple(sorted((k, str(v)) for k, v in self.table_names.items())))


def moved_name(options: MoveOptions, source_table: str) -> str:
    """The name a table has in the warehouse: the one chosen in the options, else the usual one (core.account -> core_account)."""
    return str(options.table_names.get(source_table) or target_name(source_table))
'''),
        ('''    schema, name = options.clean_schema, target_name(original)
''',
         '''    schema, name = options.clean_schema, moved_name(options, original)
'''),
        ('''    result = TableResult(source_table, f"{options.clean_schema}.{target_name(source_table)}")
''',
         '''    result = TableResult(source_table, f"{options.clean_schema}.{moved_name(options, source_table)}")
'''),
        ('''            t = table(target_name(source_table), column(FLAG), schema=options.clean_schema)
''',
         '''            t = table(moved_name(options, source_table), column(FLAG), schema=options.clean_schema)
'''),
        ('''                params["ref_table"] = f"{options.clean_schema}.{target_name(parent_table)}"
''',
         '''                params["ref_table"] = f"{options.clean_schema}.{moved_name(options, parent_table)}"
'''),
        ('''            rewritten.append(replace(check, table=f"{options.clean_schema}.{target_name(source_table)}",
''',
         '''            rewritten.append(replace(check, table=f"{options.clean_schema}.{moved_name(options, source_table)}",
'''),
    ],
    'src/flow/job.py': [
        ('''                           log_schema=self.schemas.get("log", "dq_load"), scope=str(move.get("scope", "clean")))
''',
         '''                           log_schema=self.schemas.get("log", "dq_load"), scope=str(move.get("scope", "clean")),
                           table_names=dict(move.get("tables") or {}))
'''),
    ],
    'src/ui/page_guided.py': [
        ('''from src.ui import guided_checks, page_flow as old
''',
         '''from src.ui import guided_checks, guided_move, page_flow as old
'''),
        ('''             "5 Fixes": lambda f: guided_checks.fixes_step(f, _continue)}
''',
         '''             "5 Fixes": lambda f: guided_checks.fixes_step(f, _continue),
             "6 Move": lambda f: guided_move.move_step(f, _continue)}
'''),
    ],
    'scripts/check_ui_guided2.py': [
        ('''check("Continue opens step 6, which is not built yet and says so", at.radio[0].value == "6 Move" and "next parts" in texts(at), texts(at))
''',
         '''check("Continue opens step 6, the move", at.radio[0].value == "6 Move" and "Move the data into the warehouse" in texts(at), texts(at))
'''),
    ],
}

EXPECTED = {
    "src/staging/mover.py": "341f209beaa9e0712900397eae1bb511",
    "src/flow/job.py": "2fcd6c4223f40aa787586c83d5ad480f",
    "src/ui/page_guided.py": "2d632dcb686189eb0c181f81c26bc74e",
    "scripts/check_ui_guided2.py": "17c2a7f9a04e165349fcb8d381dbd333",
}


def main() -> int:
    problems = 0
    for path, pairs in EDITS.items():
        with open(path, encoding="utf-8") as f:
            text = f.read()
        changed = False
        for old, new in pairs:
            if new in text:
                continue                                  # this piece is already done
            if text.count(old) != 1:
                print(f"PROBLEM {path}: the text to replace is not there exactly once:\n{old[:90]}...")
                problems += 1
                break
            text = text.replace(old, new)
            changed = True
        else:
            if changed:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            fingerprint = hashlib.md5(text.encode("utf-8")).hexdigest()
            state = "OK" if fingerprint == EXPECTED[path] else f"DIFFERENT (fingerprint {fingerprint})"
            print(f"{'changed' if changed else 'already done':<13} {path}  {state}")
            problems += state != "OK"
    print("\nPATCH OK" if not problems else "\nPATCH FAILED: a file with a PROBLEM or DIFFERENT line needs a look. Send me this output")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
