"""Turn a scan into things people can use: a JSON file, a text report, an Excel file."""
from __future__ import annotations

import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from src.inspector.model import DatabaseMeta


def save_json(meta: DatabaseMeta, path: str | Path) -> Path:
    """Save the whole scan. This file can be loaded again later without a database."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(meta.to_json(), encoding="utf-8")
    return path


def format_report(meta: DatabaseMeta) -> str:
    """A readable text summary of the scan."""
    tables = [t for t in meta.tables if t.kind == "table"]
    views = [t for t in meta.tables if t.kind == "view"]
    declared = [r for r in meta.relationships if r.declared]
    inferred = [r for r in meta.relationships if not r.declared]
    lines = [
        f"DATABASE {meta.name}  ({meta.dialect})",
        meta.version,
        f"scanned at {meta.scanned_at}",
        "",
        f"schemas: {', '.join(meta.schemas)}",
        f"{len(tables)} tables, {len(views)} views, {len(meta.routines)} routines, "
        f"{len(meta.triggers)} triggers, {len(meta.sequences)} sequences",
        f"{len(declared)} declared relationships, {len(inferred)} inferred",
    ]
    for t in meta.tables:
        rows = "" if t.row_count is None else f", {t.row_count:,} rows"
        lines += ["", f"{t.kind.upper()} {t.full_name}{rows}"]
        if t.comment:
            lines.append(f"  comment: {t.comment}")
        for c in t.columns:
            flags = []
            if c.is_primary_key:
                flags.append("PK")
            if not c.nullable:
                flags.append("not null")
            extra = ""
            if c.profile:
                extra = f"  nulls {c.profile.null_pct:.2f}%, distinct {c.profile.distinct}"
            lines.append(f"  {c.name:<20} {c.generic_type:<10} {c.native_type:<28}"
                         f" {', '.join(flags):<12}{extra}")
        for u in t.unique_constraints:
            lines.append(f"  unique ({', '.join(u)})")
        for ck in t.check_constraints:
            lines.append(f"  check {ck.name}: {ck.definition}")
    if meta.relationships:
        lines += ["", "RELATIONSHIPS"]
        for r in meta.relationships:
            kind = "declared" if r.declared else f"inferred {r.confidence:.2f}"
            lines.append(f"  [{kind}] {r.from_table}.{', '.join(r.from_columns)} -> "
                         f"{r.to_table}.{', '.join(r.to_columns)}")
    objects = ([f"  {r.kind} {r.schema}.{r.name}" for r in meta.routines]
               + [f"  trigger {t.schema}.{t.name} on {t.table_schema}.{t.table_name}"
                  for t in meta.triggers]
               + [f"  sequence {s.schema}.{s.name}" for s in meta.sequences])
    if objects:
        lines += ["", "OTHER OBJECTS"] + objects
    return "\n".join(lines) + "\n"


_HEADER_FILL = PatternFill("solid", fgColor="1F3864")
_HEADER_FONT = Font(name="Arial", bold=True, color="FFFFFF")
_BODY_FONT = Font(name="Arial")


def _sheet(wb: Workbook, title: str, header: list[str], rows: list[list]) -> None:
    ws = wb.create_sheet(title)
    ws.append(header)
    for row in rows:
        ws.append(row)
    for cell in ws[1]:
        cell.fill, cell.font = _HEADER_FILL, _HEADER_FONT
        cell.alignment = Alignment(vertical="center")
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.font = _BODY_FONT
    for i, name in enumerate(header, start=1):
        longest = max([len(str(name))] + [len(str(r[i - 1])) for r in rows if r[i - 1] is not None])
        ws.column_dimensions[get_column_letter(i)].width = min(max(longest + 2, 10), 60)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def save_excel(meta: DatabaseMeta, path: str | Path) -> Path:
    """One workbook with sheets: Tables, Columns, Relationships, Objects."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)

    _sheet(wb, "Tables",
           ["Schema", "Name", "Kind", "Rows", "Columns", "Primary key", "Comment"],
           [[t.schema, t.name, t.kind, t.row_count, len(t.columns),
             ", ".join(t.primary_key), t.comment] for t in meta.tables])

    col_rows = []
    for t in meta.tables:
        for c in t.columns:
            p = c.profile
            col_rows.append([
                t.schema, t.name, c.name, c.generic_type, c.native_type,
                "no" if not c.nullable else "yes", "yes" if c.is_primary_key else "",
                p.null_count if p else None, p.null_pct if p else None,
                p.distinct if p else None, p.min_value if p else None,
                p.max_value if p else None,
                "; ".join(f"{v} ({n})" for v, n in p.top_values) if p else None,
                c.comment])
    _sheet(wb, "Columns",
           ["Schema", "Table", "Column", "Generic type", "Native type", "Nullable",
            "Primary key", "Nulls", "Null %", "Distinct", "Min", "Max", "Top values",
            "Comment"], col_rows)

    _sheet(wb, "Relationships",
           ["From table", "From columns", "To table", "To columns", "Declared",
            "Confidence", "Evidence"],
           [[r.from_table, ", ".join(r.from_columns), r.to_table, ", ".join(r.to_columns),
             "yes" if r.declared else "inferred", r.confidence, r.evidence]
            for r in meta.relationships])

    objects = ([[r.kind, f"{r.schema}.{r.name}", ""] for r in meta.routines]
               + [["trigger", f"{t.schema}.{t.name}", f"on {t.table_schema}.{t.table_name}"]
                  for t in meta.triggers]
               + [["sequence", f"{s.schema}.{s.name}", s.data_type] for s in meta.sequences]
               + [["check constraint", f"{t.full_name}.{ck.name}", ck.definition]
                  for t in meta.tables for ck in t.check_constraints])
    _sheet(wb, "Objects", ["Kind", "Name", "Detail"], objects)

    wb.save(path)
    return path
