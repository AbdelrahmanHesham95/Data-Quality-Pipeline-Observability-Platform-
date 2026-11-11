"""CHECKPOINT 4: the whole check engine, proved against the answer key.

 1. the hand-written pack finds all 15 planted defects exactly
 2. the SUGGESTED checks cover all 15 and find them exactly too
 3. nothing else fails, nothing errors
 4. one run is saved to three places and every place holds the same results
 5. no national id is in clear text in any place, yet duplicates are still visible as pairs
 6. an Excel file lists every bad row, with national ids hidden

Usage: python -m scripts.checkpoint4
"""
import os
import re
import sys
from collections import Counter

from openpyxl import load_workbook
from sqlalchemy import text

from scripts.verify_masking import inspect_place
from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.checks.suggest import signature, suggest_checks
from src.inspector.scan import scan
from src.results.export import export_bad_rows
from src.results.locations import build_store, parse_location, save_everywhere
from src.results.masking import default_policy, mask_sample
from src.results.store import RunInfo

PACK = "src/checks/packs/bankdemo.yml"


def run(reader, writer, specs, database, xlsx_path) -> bool:
    checks_done = []

    def check(label, ok, detail=""):
        checks_done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    meta = scan(reader, database, profile=True)
    check(f"the scan finds the tables ({len(meta.tables)})", len(meta.tables) >= 7)
    with reader.connect() as conn:
        planted = dict(conn.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())
        ids = {r[0] for r in conn.execute(text("SELECT national_id FROM core.customer WHERE national_id IS NOT NULL"))}

    pack = load_checks(PACK)
    by_pack = {c.id: c for c in pack}
    hand = {r.check_id: r for r in run_checks(reader, pack, meta)}
    suggestions = suggest_checks(meta)
    suggested = run_checks(reader, [s.check for s in suggestions], meta)
    by_sig = {signature(s.check): r for s, r in zip(suggestions, suggested)}

    print(f"\n{'planted defect':<26}{'planted':>8}{'hand pack':>11}{'suggested':>11}")
    exact_hand = exact_sug = covered = 0
    for cid, n in planted.items():
        h = hand[cid].failed_rows
        s_res = by_sig.get(signature(by_pack[cid]))
        s = s_res.failed_rows if s_res else None
        exact_hand += h == n
        exact_sug += s == n
        covered += s_res is not None
        print(f"{cid:<26}{n:>8}{h:>11}{('-' if s is None else s):>11}{'' if h == n and s == n else '   <-- differs'}")
    print()
    check(f"hand-written pack: {exact_hand} of {len(planted)} counts exact", exact_hand == len(planted))
    check(f"suggested checks cover {covered} of {len(planted)} planted defects", covered == len(planted))
    check(f"suggested checks: {exact_sug} of {len(planted)} counts exact", exact_sug == len(planted))
    planted_sigs = {signature(by_pack[c]) for c in planted}
    extra = [s.check.id for s, r in zip(suggestions, suggested) if r.status == "fail" and signature(s.check) not in planted_sigs]
    check("no other suggested check fails", not extra, ", ".join(extra))
    check("no check ended in an error", all(r.status != "error" for r in suggested + list(hand.values())),
          "; ".join(f"{r.check_id}: {r.error}" for r in suggested if r.status == "error"))

    # ---- save the suggested run to every place
    policy = default_policy()
    stores = {}
    for spec in specs:
        location = parse_location(spec)
        stores[location.label] = build_store(location, checked_engine=writer, sample_filter=mask_sample(policy))
    run_info = RunInfo(database_name=database, dialect=reader.dialect.name, pack_name="bankdemo_suggested")
    outcome = save_everywhere(stores, run_info, suggested)
    check(f"the run was saved in {len(stores)} places", all(v == "" for v in outcome.values()),
          "; ".join(f"{k}: {v}" for k, v in outcome.items() if v))

    memory = {r.check_id: (r.status, r.total_rows, r.failed_rows, r.failed_pct) for r in suggested}
    same = True
    for label, store in stores.items():
        saved = {r["check_id"]: (r["status"], r["total_rows"], r["failed_rows"], r["failed_pct"]) for r in store.get_results(run_info.run_id)}
        same &= saved.keys() == memory.keys() and all(
            saved[k][:3] == memory[k][:3] and abs((saved[k][3] or 0) - (memory[k][3] or 0)) < 0.005 for k in memory)
    check("every place holds exactly the results that were computed", same)

    # ---- privacy
    leaks, rows, pairs_ok = 0, 0, True
    for label, store in stores.items():
        info = inspect_place(store, ids)
        leaks += info["leaked"]
        rows += info["rows"]
        sample = info["results"].get("core_customer_national_id_unique", {}).get("sample_rows", [])
        pairs_ok &= bool(sample) and all(n == 2 for n in Counter(r[1] for r in sample).values())
    check(f"samples were saved ({rows} rows over {len(stores)} places)", rows > 0)
    check("no national id in clear text in any place", leaks == 0, f"{leaks} cells leaked")
    check("duplicate national ids still show as pairs of the same fingerprint", pairs_ok)

    # ---- the Excel file
    info = export_bad_rows(reader, [s.check for s in suggestions], suggested, xlsx_path, policy, run_info)
    wb = load_workbook(xlsx_path)
    listed_ok = True
    for cid, n in planted.items():
        s_check = next(s.check for s in suggestions if signature(s.check) == signature(by_pack[cid]))
        want = n * 2 if by_pack[cid].type == "unique" else n          # a duplicate group lists both rows
        listed_ok &= info["listed"].get(s_check.id) == want
    check(f"Excel: every planted defect has a sheet with all its bad rows ({len(info['listed'])} sheets)", listed_ok)
    cells = " ".join(str(c.value) for n in wb.sheetnames for row in wb[n].iter_rows() for c in row if c.value is not None)
    check("Excel: no national id in clear text", not any(i in cells for i in ids) and not re.search(r"\d{14}", cells))

    ok = all(checks_done)
    print(f"\n{sum(checks_done)} of {len(checks_done)} passed")
    print("CHECKPOINT 4 PASSED" if ok else "CHECKPOINT 4 FAILED")
    print(f"Excel file: {xlsx_path}")
    return ok


if __name__ == "__main__":
    from src.connectors.mssql import make_engine, make_writer_engine
    sys.exit(0 if run(make_engine(), make_writer_engine(), ["checked", "local", "url:sqlite:////app/output/dq_results.db"],
                      os.environ["MSSQL_DB"], "output/bankdemo_bad_rows.xlsx") else 1)
