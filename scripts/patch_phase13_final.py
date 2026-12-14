"""Phase 13.4: the tool's own staging schemas are not part of the source.

Usage: python3 scripts/patch_phase13_final.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes three files: src/inspector/portable.py, src/inspector/scan.py and src/staging/stage.py. A schema whose name starts with stg_ is a staging area made by this
tool (the guided flow names it stg_<database>). From now on a scan skips such schemas, the same way it already skips
the tool's dq schema and the schemas of the database engine itself. So the copy you made yesterday never shows up as
"a table of the source" today, and the Phase 7 comparison of the three databases does not break on it any more.
It replaces a few exact pieces of text, then checks the result against a fingerprint. Run it twice and the second run
changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'src/inspector/portable.py': [
        ('''# Schemas that hold this tool's own result tables. They are never scanned.
TOOL_SCHEMAS = {"dq"}


def is_excluded(schema: str, dialect: str, extra: tuple[str, ...] = ()) -> bool:
    """True if a schema should be skipped (case does not matter)."""
    skip = SYSTEM_SCHEMAS.get(dialect, set()) | TOOL_SCHEMAS | set(extra)
    return schema.lower() in {s.lower() for s in skip}
''',
         '''# Schemas that hold this tool's own result tables. They are never scanned.
TOOL_SCHEMAS = {"dq"}

# A schema that starts like this is a staging area made by the guided flow (stg_<database>). A scan of a source skips
# it too, so a copy made earlier is not mistaken for part of the source. (The tool's own scan of a staging copy names
# the schema in keep_schemas, and then it is read.)
TOOL_PREFIXES = ("stg_",)


def is_excluded(schema: str, dialect: str, extra: tuple[str, ...] = (), keep: tuple[str, ...] = ()) -> bool:
    """True if a schema should be skipped (case does not matter). A schema named in keep is never skipped."""
    name = schema.lower()
    if name in {k.lower() for k in keep}:
        return False
    if name.startswith(TOOL_PREFIXES):
        return True
    skip = SYSTEM_SCHEMAS.get(dialect, set()) | TOOL_SCHEMAS | set(extra)
    return name in {s.lower() for s in skip}
'''),
        ('''def read_portable(engine: Engine, name: str,
                  exclude_schemas: tuple[str, ...] = ()) -> DatabaseMeta:
''',
         '''def read_portable(engine: Engine, name: str,
                  exclude_schemas: tuple[str, ...] = (), keep_schemas: tuple[str, ...] = ()) -> DatabaseMeta:
'''),
        ('''        if is_excluded(schema, dialect, exclude_schemas):
''',
         '''        if is_excluded(schema, dialect, exclude_schemas, keep_schemas):
'''),
    ],
    'src/inspector/scan.py': [
        ('''         exclude_schemas: tuple[str, ...] = (),
         profile: bool = False, sample_rows: int | None = None) -> DatabaseMeta:
    meta = read_portable(engine, name, exclude_schemas)
''',
         '''         exclude_schemas: tuple[str, ...] = (),
         profile: bool = False, sample_rows: int | None = None,
         keep_schemas: tuple[str, ...] = ()) -> DatabaseMeta:
    meta = read_portable(engine, name, exclude_schemas, keep_schemas)
'''),
    ],
    'src/staging/stage.py': [
        ('''        meta = scan(staging, "staging")
''',
         '''        meta = scan(staging, "staging", keep_schemas=tuple(t.split(".")[0] for t in staged.values() if "." in t))
'''),
    ],
}

EXPECTED = {
    "src/inspector/portable.py": "28ec9486495642829ca73c4b2668a387",
    "src/inspector/scan.py": "7beb13629f441d957344934db136089f",
    "src/staging/stage.py": "ae713239079730488797e733ca8ac14f",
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
