"""The small rules behind step 7 of the second guided page (src/ui/guided_results.py), kept out of the page so they can
be tested. Step 7 tells what this run did, from the numbers the earlier steps already hold:

    table_quality(first, now, staged)         the score of each table before the fixes and after them
    moved_rows(results, options)              for each table: rows read, rows moved, rows rejected, where it went
    headline(first, now, results)             the four numbers at the top of the page
    earlier_moves(engine, options, limit)     the moves written in the load log of the warehouse, newest first, one line each
    move_trend(moves)                         the same moves, oldest first, for a chart

The score is the one of src/analytics/scores.py (the weight of the checks that passed, over the weight of all checks that ran).
The checks ran on the staging copy, so "after" is the score of the data that was moved, not of the source.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from src.analytics.scores import from_check_results, rating, score_of, table_scores
from src.staging.mover import MoveOptions, moved_name
from src.warehouse.loader import log_table


def _source_name(table: str, staged: dict[str, str]) -> str:
    back = {v: k for k, v in staged.items()}
    return back.get(table, table)


def table_quality(first: list | None, now: list, staged: dict[str, str]) -> list[dict]:
    """One line per table: the score before the fixes and now, and how many checks failed then and now."""
    after = _by_table(now, staged)
    before = _by_table(first if first is not None else now, staged)
    rows = []
    for table in sorted(set(after) | set(before)):
        was, is_ = before.get(table, {}), after.get(table, {})
        s0, s1 = was.get("score"), is_.get("score")
        rows.append({"table": table, "score before": s0, "score now": s1,
                     "change": None if s0 is None or s1 is None else round(s1 - s0, 1),
                     "rating now": rating(s1), "checks failed before": was.get("failed", 0),
                     "checks failed now": is_.get("failed", 0)})
    rows.sort(key=lambda r: (r["score now"] is None, r["score now"] if r["score now"] is not None else 0, r["table"]))
    return rows


def _by_table(results: list, staged: dict[str, str]) -> dict[str, dict]:
    rows = from_check_results(results)
    for row in rows:
        row["table_name"] = _source_name(row["table_name"], staged)
    return {line["table"]: line for line in table_scores(rows)}


def moved_rows(results: list, options: MoveOptions) -> list[dict]:
    """What the move did with every table. The rejected share is of the rows read."""
    rows = []
    for r in sorted(results, key=lambda r: r.table):
        read = r.source_rows or 0
        rows.append({"table": r.table, "goes to": r.target_table or f"{options.clean_schema}.{moved_name(options, r.table)}",
                     "status": r.status, "rows read": read, "rows moved": r.loaded_rows, "rows rejected": r.rejected_rows,
                     "rejected %": round(r.rejected_rows * 100.0 / read, 1) if read else 0.0,
                     "in the warehouse": r.target_rows if r.target_rows is not None else "-",
                     "verified": "yes" if r.verified else ("no" if r.status == "loaded" else "-"), "note": r.message})
    return rows


def headline(first: list | None, now: list, results: list, staged: dict[str, str]) -> dict:
    """The numbers at the top: tables moved of all, rows moved, rows rejected, and the score before and after."""
    s0 = score_of(from_check_results(first if first is not None else now))
    s1 = score_of(from_check_results(now))
    return {"tables moved": sum(r.status == "loaded" for r in results), "tables": len(results),
            "rows moved": sum(r.loaded_rows for r in results), "rows rejected": sum(r.rejected_rows for r in results),
            "score before": s0, "score now": s1,
            "change": None if s0 is None or s1 is None else round(s1 - s0, 1)}


def earlier_moves(engine: Engine, options: MoveOptions, limit: int = 10) -> list[dict]:
    """The latest `limit` moves in the load log of the warehouse, newest first. No log yet (or none readable) is an empty list."""
    log = log_table(options)
    try:
        with engine.connect() as conn:
            query = (select(log.c.load_id, func.min(log.c.loaded_at).label("when"), func.count().label("tables"),
                            func.sum(log.c.source_rows).label("rows read"), func.sum(log.c.loaded_rows).label("rows moved"),
                            func.sum(log.c.rejected_rows).label("rows rejected"))
                     .group_by(log.c.load_id).order_by(func.min(log.c.loaded_at).desc()).limit(limit))
            found = [dict(r._mapping) for r in conn.execute(query)]
    except Exception:
        return []
    moves = []
    for row in found:
        read = int(row["rows read"] or 0)
        moves.append({"load_id": row["load_id"], "when": row["when"], "tables": int(row["tables"]), "rows read": read,
                      "rows moved": int(row["rows moved"] or 0), "rows rejected": int(row["rows rejected"] or 0),
                      "rejected %": round(int(row["rows rejected"] or 0) * 100.0 / read, 1) if read else 0.0})
    return moves


def move_trend(moves: list[dict]) -> list[dict]:
    """The same moves, oldest first, numbered 1, 2, 3 ... for a chart."""
    ordered = list(reversed(moves))
    return [{"move": i + 1, "when": m["when"], "rows moved": m["rows moved"], "rows rejected": m["rows rejected"],
             "rejected %": m["rejected %"]} for i, m in enumerate(ordered)]
