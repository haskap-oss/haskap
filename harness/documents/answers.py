# harness/documents/answers.py
# Purpose: What an agent reads of a documents driver's answer: a document read (PDF, Word,
#   OpenDocument, text, spreadsheet, CSV), a read-only query's tables and rows, a failure; and
#   which data source a file is.
# Used by: harness.haskap_agents.tools (the Task Planner's read_document and query_data),
#   harness.agents.document_tools (which re-exports these for the earlier agents' tools).
#
# Moved from harness.agents.document_tools unchanged, so the host's agents read documents
# without the earlier agents' SDK tools. No model, network or SDK imports.

from __future__ import annotations

from pathlib import Path

SQLITE_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".db3")
CSV_SUFFIXES = (".csv", ".tsv", ".tab")


# Returns: How a failed answer reads: its error, and how the run ended when it was stopped.
def _failure(res: dict) -> str:
    return str(res.get("error") or "It gave no answer.")


# Returns: Every sheet's used size as one line; a sheet too large to count whole is given "at
#   least" the size of the part counted, with the size its file records when that is known.
def _sheets_line(sheets: list) -> str:
    out = []
    for s in sheets:
        size = f"{s['rows']} rows x {s['columns']} columns"
        if s.get("partial"):
            rec = s.get("recorded") or [0, 0]
            size = f"at least {size}" + (f" (the file records {rec[0]} rows x {rec[1]} "
                                         "columns)" if rec[0] and rec[1] else "")
        out.append(f"{s['name']!r} {size}")
    return "; ".join(out)


# Returns: Page numbers as spans ("1-3, 7").
def _spans(pages: list) -> str:
    out: list[list[int]] = []
    for n in pages:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(f"{a}-{b}" if b > a else str(a) for a, b in out)


# Returns: The text an agent reads for a read answer.
def read_text(path: str, res: dict) -> str:
    kind = res.get("kind")
    if kind in ("pdf", "docx", "odt", "text"):
        if kind == "pdf":
            pages = res.get("read_pages") or []
            head = f"{path}: PDF, {res.get('pages')} page(s)" + (
                f"; read pages {_spans(pages)}" if pages else "")
            if res.get("meta"):
                head += " (" + ", ".join(f"{k} {v!r}" for k, v in res["meta"].items()) + ")"
        elif kind == "text":
            head = f"{path}: text file"
        else:
            head = (f"{path}: {'Word document' if kind == 'docx' else 'OpenDocument text'}, "
                    f"{res.get('tables', 0)} table(s)")
        head += (f"; characters {res['offset']}-{res['offset'] + res['shown']} of "
                 f"{res['chars']}.")
        lines = [head]
        if kind == "pdf" and res.get("empty"):
            lines.append("No text was found on these pages: they may be scanned images, and "
                         "text in images is not read here.")
        lines.append(res.get("text") or "")
        if res.get("more"):
            lines.append(f"[more text: call again with offset={res['offset'] + res['shown']}]")
        return "\n".join(lines)
    label = {"xlsx": "Excel workbook", "ods": "OpenDocument spreadsheet", "csv": "CSV file"}.get(
        str(kind), str(kind))
    sheets = res.get("sheets") or []
    lines = [f"{path}: {label}. Sheets: {_sheets_line(sheets)}." if kind != "csv" else
             f"{path}: CSV file, {sheets[0]['rows']} rows x {sheets[0]['columns']} columns "
             f"(delimiter {sheets[0].get('delimiter')!r}).",
             f"Cells {res.get('range')}{_asked(res)} of {res.get('sheet')!r} (values as last "
             "calculated; formulas are not run):" if kind != "csv" else
             f"Cells {res.get('range')}{_asked(res)}:",
             res.get("text") or ""]
    return "\n".join(lines)


# Returns: " (A1:Z10 asked; the cells after these are empty)" when the cells shown are fewer
#   than the range asked for, else "".
def _asked(res: dict) -> str:
    return f" ({res['asked']} asked; the cells after these are empty)" if res.get("asked") else ""


# Returns: "sqlite" for a SQLite database (by its first bytes), "csv" for a .csv/.tsv/.tab
#   file, else "".
def source_kind(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            if fh.read(16) == b"SQLite format 3\x00":
                return "sqlite"
    except OSError:
        return ""
    return "csv" if path.suffix.lower() in CSV_SUFFIXES else ""


# Returns: The text an agent reads for a query answer.
def query_text(res: dict) -> str:
    lines = ["Tables:"]
    for src in res.get("sources") or []:
        if "table" in src and src.get("truncated"):
            lines.append(f"(only the first {src['rows']} rows of {src['file']} were loaded)")
    lines += [f"- {t}" for t in res.get("schema") or []]
    cols = res.get("columns") or []
    if not cols:
        return "\n".join(lines)
    rows = res.get("rows") or []
    lines += ["", f"Result: {len(rows)} row(s)" + (" (more rows exist: narrow the query, or "
                                                   "raise max_rows)" if res.get("more") else ""),
              " | ".join(cols), *(" | ".join(r) for r in rows)]
    return "\n".join(lines)
