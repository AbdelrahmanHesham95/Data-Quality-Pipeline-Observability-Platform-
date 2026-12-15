"""Phase 14.9: "Only some rows" in step 3 is now a filter builder: pick a column, a condition and a value.

Usage: python3 scripts/patch_phase14_filters.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)
Run it after you have made the two new files src/flow/filters.py and scripts/check_filters.py (the blocks before this one).

What changes for a person: in step 3, "Only some rows (optional)" no longer asks for SQL. You choose a column (its type is
shown), a condition that fits the type (a number offers "is between", a text offers "contains", a date offers "is
before"), type the value and press Add filter. Several filters can be added; all of them must be true. Each filter has a
Remove button. The value is always turned into a safe literal, so it can never add SQL. The old way (typing the
condition) is still there behind "Write the condition myself (advanced)", and an old job file that holds a typed
condition opens in that mode.
What changes inside: src/flow/selection.py (a pick can hold its filters; they are saved in the job file only when there
are some, and a filter on a column that is not in the scan is reported), src/ui/page_guided.py (the builder),
scripts/check_ui_guided.py (the tests of the page, 31 -> 43 checks) and scripts/checkpoint14.py (it now runs
check_filters as well).
It changes four files by replacing exact pieces of text, then checks each result against a fingerprint. Run it twice and
the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'src/flow/selection.py': [
        (r'''from src.inspector.model import DatabaseMeta, Table
''',
         r'''from src.flow.filters import filter_problems, new_filter
from src.inspector.model import DatabaseMeta, Table
'''),
        (r'''    TablePick.row_limit 0''',
         r'''    TablePick.filters   the same filter as clicked together on the page: [{"column", "op", "value", "value2"}, ...]
    TablePick.row_limit 0'''),
        (r'''    where: str = ""
    row_limit: int = 0

    def chosen''',
         r'''    where: str = ""
    row_limit: int = 0
    filters: list = field(default_factory=list)   # the row filter as clicked together (src/flow/filters.py); where is built from it

    def chosen'''),
        (r'''            found += [f"{name}: {why}" for why in validate_where(pick.where)]
            if pick.row_limit < 0:''',
         r'''            found += [f"{name}: {why}" for why in filter_problems(table, pick.filters)]
            found += [f"{name}: {why}" for why in validate_where(pick.where)]
            if pick.row_limit < 0:'''),
        (r'''        return {"tables": [asdict(p) for p in self.picks.values()]}''',
         r'''        tables = [asdict(p) for p in self.picks.values()]
        for item in tables:
            if not item["filters"]:
                del item["filters"]                  # a job file that uses no filter builder looks as it always did
        return {"tables": tables}'''),
        (r'''where=str(item.get("where") or ""), row_limit=int(item.get("row_limit") or 0))''',
         r'''where=str(item.get("where") or ""), row_limit=int(item.get("row_limit") or 0),
                             filters=[new_filter(f.get("column", ""), f.get("op", ""), f.get("value", ""), f.get("value2", ""))
                                      for f in (item.get("filters") or [])])'''),
    ],
    'src/ui/page_guided.py': [
        (r'''import pandas as pd
import streamlit as st
''',
         r'''from datetime import date

import pandas as pd
import streamlit as st
'''),
        (r'''from src.flow.dialects import SCHEMA_WORD, dba_script, explain, kind_of, write_test
''',
         r'''from src.flow.dialects import SCHEMA_WORD, dba_script, explain, kind_of, write_test
from src.flow.filters import build_where, describe, new_filter, operators_for, values_needed
from src.flow.filters import kind_of as column_kind
'''),
        (r'''    with st.expander("Only some rows (optional)"):
        a, b = st.columns([3, 1])
        pick.where = a.text_input("Only the rows where", key=old._init(f"gd_where_{focus}_{flow['version']}", pick.where),
                                  placeholder="for example  status = 'ACTIVE'")
        pick.row_limit = int(b.number_input("First N rows (0 = all)", min_value=0, step=1000,
                                            key=old._init(f"gd_limit_{focus}_{flow['version']}", int(pick.row_limit))))
        for why in validate_where(pick.where):
            st.error(why)
''',
         r'''    with st.expander("Only some rows (optional)", expanded=bool(pick.filters or pick.where or pick.row_limit)):
        _rows(flow, table, pick, focus)


def _rows(flow: dict, table, pick, focus: str) -> None:
    """Only some rows: pick a column, a condition and a value, press Add filter. The filters are joined with AND."""
    version = flow["version"]
    dialect = flow["src"]["engine"].dialect
    quote, name = dialect.identifier_preparer.quote, dialect.name
    by_hand = st.toggle("Write the condition myself (advanced)",
                        key=old._init(f"gd_adv_{focus}_{version}", bool(pick.where and not pick.filters)))
    if by_hand:
        pick.filters = []
        pick.where = st.text_input("Only the rows where", key=old._init(f"gd_where_{focus}_{version}", pick.where),
                                   placeholder="for example  status = 'ACTIVE'")
    else:
        _filter_builder(version, table, pick, focus, quote, name)
    pick.row_limit = int(st.number_input("First N rows (0 = all)", min_value=0, step=1000,
                                         key=old._init(f"gd_limit_{focus}_{version}", int(pick.row_limit))))


def _filter_builder(version: int, table, pick, focus: str, quote, dialect: str) -> None:
    for i, f in enumerate(list(pick.filters)):
        left, right = st.columns([6, 1])
        left.write(f"{i + 1}. only the rows where **{describe(f)}**")
        if right.button("Remove", key=f"gd_fdel_{focus}_{i}_{version}"):
            del pick.filters[i]
            st.rerun()
    types = {c.name: c.generic_type for c in table.columns}
    seq = st.session_state.setdefault("gd_fseq", 0)
    a, b, c = st.columns([2, 2, 3])
    column = a.selectbox("Column", list(types), key=f"gd_fcol_{focus}_{version}",
                         format_func=lambda n: f"{n}  ({types[n] or 'unknown'})")
    op = b.selectbox("Condition", operators_for(types[column]), key=f"gd_fop_{focus}_{column}_{version}")
    need, key = values_needed(op), f"gd_fval_{focus}_{column}_{op}_{seq}_{version}"
    value = value2 = ""
    if need:
        if column_kind(types[column]) == "date":
            value = c.date_input("Date" if need == 1 else "From", value=date.today(), key=key).isoformat()
            if need == 2:
                value2 = c.date_input("To", value=date.today(), key=key + "b").isoformat()
        else:
            value = c.text_input("Values, separated by commas" if need == "many" else "Value", key=key)
            if need == 2:
                value2 = c.text_input("and", key=key + "b")
    if st.button("Add filter", key=f"gd_fadd_{focus}_{version}"):
        new = new_filter(column, op, value, value2)
        try:
            why = validate_where(build_where(pick.filters + [new], table, quote, dialect))
        except ValueError as exc:
            why = [str(exc)]
        if why:
            st.error(why[0])
        else:
            pick.filters.append(new)
            st.session_state["gd_fseq"] = seq + 1
            st.rerun()
    if pick.filters:
        st.caption("All the filters must be true for a row to be copied. Upper and lower case may count as different "
                   "letters, it depends on the database.")
    try:
        pick.where = build_where(pick.filters, table, quote, dialect)
    except ValueError:
        pick.where = "1 = 0"            # a filter that cannot be built copies nothing, never everything; the page says why
'''),
    ],
    'scripts/check_ui_guided.py': [
        (r'''# an unsafe filter
widget(at.text_input, f"gd_where_core.customer_{flow_of(at)['version']}").set_value("status = 'ACTIVE'; drop table x")
at.run()
check("a filter that is not one plain condition is refused", "semicolon" in texts(at) and not [b for b in at.button if b.key == "gd_copy"], texts(at))
widget(at.text_input, f"gd_where_core.customer_{flow_of(at)['version']}").set_value("")
at.run()

''',
         r'''# only some rows: the filter is built from a column, a condition and a value
v = lambda: flow_of(at)["version"]
branch = lambda: widget(at.selectbox, f"gd_fcol_core.customer_{v()}")
check("the filter builder offers the columns of the table with their types and no free text",
      "branch_id  (integer)" in [o for o in branch().options] and not [t for t in at.text_input if t.key.startswith("gd_where_")],
      [o for o in branch().options])
branch().select("branch_id")
at.run()
check("the conditions fit the type: a number offers 'is between', not 'contains'",
      "is between" in widget(at.selectbox, f"gd_fop_core.customer_branch_id_{v()}").options
      and "contains" not in widget(at.selectbox, f"gd_fop_core.customer_branch_id_{v()}").options)
widget(at.selectbox, f"gd_fop_core.customer_branch_id_{v()}").select("equals")
at.run()
widget(at.text_input, f"gd_fval_core.customer_branch_id_equals_0_{v()}").set_value("not a number")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
check("a value that does not fit the type is refused and no filter is added",
      "is not a number" in texts(at) and not flow_of(at)["sel"].picks["core.customer"].filters, texts(at))
widget(at.text_input, f"gd_fval_core.customer_branch_id_equals_0_{v()}").set_value("1")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
pick = flow_of(at)["sel"].picks["core.customer"]
in_branch = count(SOURCE, "SELECT COUNT(*) FROM core.customer WHERE branch_id = 1")
check("Add filter adds it, shows it in words, and builds the condition the copy uses",
      [f["op"] for f in pick.filters] == ["equals"] and pick.where == "branch_id = 1"
      and "branch_id equals 1" in texts(at) and in_branch > 0, (pick, texts(at)))
check("the plan counts only the rows that match", [p.rows for p in flow_of(at)["plans"]["rows"] if p.table == "core.customer"] == [in_branch],
      [(p.table, p.rows) for p in flow_of(at)["plans"]["rows"]])
widget(at.selectbox, f"gd_fcol_core.customer_{v()}").select("full_name")
at.run()
widget(at.selectbox, f"gd_fop_core.customer_full_name_{v()}").select("contains")
at.run()
widget(at.text_input, f"gd_fval_core.customer_full_name_contains_1_{v()}").set_value("x; drop table y")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
check("a value that tries to add SQL is refused when it is added",
      "semicolon" in texts(at) and len(flow_of(at)["sel"].picks["core.customer"].filters) == 1, texts(at))
widget(at.text_input, f"gd_fval_core.customer_full_name_contains_1_{v()}").set_value("a:b'c")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
pick = flow_of(at)["sel"].picks["core.customer"]
check("a second filter is joined with AND, and quotes and colons in the value are escaped",
      len(pick.filters) == 2 and pick.where == "branch_id = 1 AND full_name LIKE '%a\\:b''c%' ESCAPE '!'", pick.where)
at = press(at, f"gd_fdel_core.customer_0_{v()}")
pick = flow_of(at)["sel"].picks["core.customer"]
check("Remove takes a filter away and the condition follows",
      [f["column"] for f in pick.filters] == ["full_name"] and pick.where.startswith("full_name LIKE"), pick.where)
at = press(at, f"gd_fdel_core.customer_0_{v()}")
check("with no filter left every row is copied again", not pick.filters and flow_of(at)["sel"].picks["core.customer"].where == "")
widget(at.toggle, f"gd_adv_core.customer_{v()}").set_value(True)
at.run()
widget(at.text_input, f"gd_where_core.customer_{v()}").set_value("status = 'ACTIVE'; drop table x")
at.run()
check("the advanced way (typing the condition) still refuses what is not one plain condition",
      "semicolon" in texts(at) and not [b for b in at.button if b.key == "gd_copy"], texts(at))
widget(at.text_input, f"gd_where_core.customer_{v()}").set_value("")
at.run()
widget(at.toggle, f"gd_adv_core.customer_{v()}").set_value(False)
at.run()

'''),
        (r'''def flow_of(at):''',
         r'''def st_seq(at):
    return at.session_state["gd_fseq"]


def flow_of(at):'''),
        (r'''at = press(at, "gd_continue_3")
check("Continue opens step 4, which suggests''',
         r'''# a filter made on the page really narrows the copy
widget(at.selectbox, f"gd_fcol_core.customer_{v()}").select("branch_id")
at.run()
widget(at.selectbox, f"gd_fop_core.customer_branch_id_{v()}").select("equals")
at.run()
widget(at.text_input, f"gd_fval_core.customer_branch_id_equals_{st_seq(at)}_{v()}").set_value("1")
at.run()
at = press(at, f"gd_fadd_core.customer_{v()}")
check("a new filter makes the copy old", "Copy again" in [b.label for b in at.button] or "Copy to staging" in [b.label for b in at.button])
at = press(at, "gd_copy")
check("the copy holds only the rows that match the filter",
      count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_customer") == in_branch
      and count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_customer WHERE branch_id <> 1") == 0, texts(at))
at = press(at, f"gd_fdel_core.customer_0_{v()}")
at = press(at, "gd_copy")
check("without the filter the copy holds every row again",
      count(STAGING, "SELECT COUNT(*) FROM stg_bankdemo.core_customer") == count(SOURCE, "SELECT COUNT(*) FROM core.customer"))
at = press(at, "gd_continue_3")
check("Continue opens step 4, which suggests'''),
    ],
    'scripts/checkpoint14.py': [
        (r'''PHASE14 = [("check_ui_guided", 31), ("check_ui_guided2", 24), ("check_ui_guided3", 38), ("check_ui_guided4", 22)]''',
         r'''PHASE14 = [("check_ui_guided", 43), ("check_ui_guided2", 24), ("check_ui_guided3", 38), ("check_ui_guided4", 22),
           ("check_filters", 44)]'''),
        (r''' 1. the self-tests of Phase 14 pass: steps 1 to 3 (14.1), the checks and the fixes (14.2), the move with names (14.3)
    and the results (14.4)''',
         r''' 1. the self-tests of Phase 14 pass: steps 1 to 3 (14.1), the checks and the fixes (14.2), the move with names (14.3),
    the results (14.4) and the row filter builder (14.9)'''),
    ],
}

EXPECTED = {
    "src/flow/selection.py": "e318cd0e6820c922ec7d48df83531fbb",
    "src/ui/page_guided.py": "abdd26d44e6bda0f44ba994446234fe9",
    "scripts/check_ui_guided.py": "35edac08d26708d99a4e1eefe487d9cc",
    "scripts/checkpoint14.py": "e9394280be2a412d40c1cbd2ab763c62",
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
