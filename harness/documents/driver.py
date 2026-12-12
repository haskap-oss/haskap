# harness/documents/driver.py
# Purpose: Haskap's documents driver: reads PDF, Word, OpenDocument, spreadsheet and plain text files, runs read-only SQL on CSV files and SQLite databases, and draws charts.
# Used by: run confined by harness.documents.confined (a copy, with charts.py beside it as
#   haskap_doc_charts.py: [python, -I, -S, haskap_doc_driver.py], the request as JSON on stdin).
#
# Runs on the interpreter Haskap runs on, with only its standard library (-I -S): it imports
# nothing of Haskap and no installed package, except the pinned document readers (pypdf,
# openpyxl) from the folder a read request names. Every file it opens is untrusted. It reads
# one request, lowers its own limits (CPU seconds, memory MB, largest file MB, no core files,
# no new processes), which nothing it runs can raise again, then answers it:
#   {"op": "read", "path": <file>, "pages": "1-3,7", "sheet": str, "range": "A1:D20",
#    "offset": int, "max_chars": int, "readers": <folder of the document readers>}
#   {"op": "query", "sql": str, "sources": [{"path", "name", "type": "csv"|"sqlite"}],
#    "max_rows": int, "seconds": float}
#   {"op": "chart", "spec": <charts.render's spec>, "out": <file to write>}
# The answer is the last line on stdout: RESULT_MARK followed by JSON ({"ok": bool,
# "error": str, ...}).

from __future__ import annotations

import contextlib
import csv
import datetime
import json
import math
import os
import re
import signal
import sys
import time
import traceback
import zipfile

RESULT_MARK = "HASKAP_DOC_RESULT "
MAX_FILE_BYTES = 200 * 1024 * 1024      # a file larger than this is not opened
MAX_PART_BYTES = 64 * 1024 * 1024       # the largest XML part of a Word or ODS file read
MAX_ZIP_TOTAL = 512 * 1024 * 1024       # what all entries of a document may declare together
MAX_ZIP_ENTRIES = 20_000
MAX_RATIO = 200                         # declared / compressed size of a large entry
MAX_PAGES = 50                          # PDF pages read in one call
MAX_CHARS = 100_000
DEFAULT_CHARS = 20_000
MAX_ROWS_SHOWN = 1000
MAX_COLS_SHOWN = 100
DEFAULT_RANGE = (1, 1, 100, 30)         # first row, first column, last row, last column
MAX_SCAN_CELLS = 2_000_000              # cells read to count a workbook's used sizes
CELL_CHARS = 200
MAX_CSV_ROWS = 500_000                  # rows of one CSV loaded for a query
MAX_QUERY_ROWS = 5000
DEFAULT_QUERY_ROWS = 200
DEFAULT_QUERY_SECONDS = 20.0


# Lowers this process's limits to limits ([cpu seconds, memory MB, largest file MB]); no
# core files and no new processes. Applied to itself, so they hold for every library it
# runs.
def _limit(limits) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 60, 2048, 64
    signal.signal(signal.SIGXCPU, lambda *_: os._exit(128 + signal.SIGXCPU))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024), (resource.RLIMIT_CORE, 0),
                         (resource.RLIMIT_NPROC, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass


# A request this driver refuses; the message is said to the agent.
class Refused(Exception):
    pass


# ------------------------------------------------------------------ helpers

# Returns: The 1-based column number of letters ("A" -> 1, "AA" -> 27).
def col_number(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


# Returns: The letters of a 1-based column number.
def col_letters(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


# Returns: (first row, first column, last row, last column) of a range "A1:D20", "B:D" (whole
#   columns, rows from the default), "3:10" (whole rows, columns from the default) or "C5"
#   (one cell); DEFAULT_RANGE when empty.
# Errors: Refused for another shape, or a range larger than MAX_ROWS_SHOWN x MAX_COLS_SHOWN.
def parse_range(text: str) -> tuple[int, int, int, int]:
    text = (text or "").strip().upper().replace("$", "")
    if not text:
        return DEFAULT_RANGE
    m = re.fullmatch(r"([A-Z]{1,3})(\d{1,7})(?::([A-Z]{1,3})(\d{1,7}))?", text)
    if m:
        r0, c0 = int(m.group(2)), col_number(m.group(1))
        r1, c1 = (int(m.group(4)), col_number(m.group(3))) if m.group(3) else (r0, c0)
    elif re.fullmatch(r"[A-Z]{1,3}:[A-Z]{1,3}", text):
        a, b = text.split(":")
        r0, c0, r1, c1 = 1, col_number(a), DEFAULT_RANGE[2], col_number(b)
    elif re.fullmatch(r"\d{1,7}:\d{1,7}", text):
        a, b = text.split(":")
        r0, c0, r1, c1 = int(a), 1, int(b), DEFAULT_RANGE[3]
    else:
        raise Refused(f"The range {text!r} is not a cell range such as A1:D20, B:D or 3:10.")
    r0, r1 = sorted((max(1, r0), max(1, r1)))
    c0, c1 = sorted((max(1, c0), max(1, c1)))
    if r1 - r0 + 1 > MAX_ROWS_SHOWN or c1 - c0 + 1 > MAX_COLS_SHOWN:
        raise Refused(f"A range may hold at most {MAX_ROWS_SHOWN} rows and {MAX_COLS_SHOWN} "
                      "columns; read a large sheet in parts, or query it with SQL.")
    return r0, c0, r1, c1


# Returns: The 1-based page numbers of "1-3,7" within 1..count (all pages, up to MAX_PAGES,
#   when empty).
# Errors: Refused for another shape, a page outside the document, or more than MAX_PAGES.
def parse_pages(text: str, count: int) -> list[int]:
    text = (text or "").replace(" ", "")
    if not text:
        return list(range(1, min(count, MAX_PAGES) + 1))
    out: list[int] = []
    for part in text.split(","):
        m = re.fullmatch(r"(\d{1,6})(?:-(\d{1,6}))?", part)
        if not m:
            raise Refused(f"The pages {text!r} are not page numbers such as 1-3,7.")
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        if a < 1 or b < a or b > count:
            raise Refused(f"The document has {count} page(s); {part} is not among them.")
        out.extend(range(a, b + 1))
        if len(out) > MAX_PAGES:
            raise Refused(f"At most {MAX_PAGES} pages in one call; ask for the rest next.")
    return list(dict.fromkeys(out))


# Returns: A cell value as text (dates ISO, whole floats without ".0", at most CELL_CHARS
#   characters, line breaks shown as \n).
def cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if math.isfinite(v) and v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return f"{v:.15g}"
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    s = str(v).replace("\r\n", "\n").replace("\n", "\\n")
    return s if len(s) <= CELL_CHARS else s[:CELL_CHARS] + "..."


# Returns: rows (lists of cell texts, the first row's number r0, first column c0) as a table:
#   a header of column letters, then each row with its number.
def grid_text(rows: list, r0: int, c0: int) -> str:
    width = max((len(r) for r in rows), default=0)
    if not width:
        return "(no cells in this range)"
    lines = ["row | " + " | ".join(col_letters(c0 + i) for i in range(width))]
    for i, r in enumerate(rows):
        lines.append(f"{r0 + i} | " + " | ".join([*r, *[""] * (width - len(r))]))
    return "\n".join(lines)


# Checks a document's ZIP container before anything parses it.
# Errors: Refused when it is not a ZIP, has too many entries, declares too much, or holds a
#   large entry compressed suspiciously far (a zip bomb).
def check_zip(path: str) -> zipfile.ZipFile:
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise Refused(f"It is not a readable document container ({exc}).") from None
    infos = z.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise Refused(f"It holds more than {MAX_ZIP_ENTRIES} parts.")
    if sum(i.file_size for i in infos) > MAX_ZIP_TOTAL:
        raise Refused("Its parts unpack to more than "
                      f"{MAX_ZIP_TOTAL // (1024 * 1024)} MB.")
    for i in infos:
        if i.file_size > 1024 * 1024 and i.file_size > MAX_RATIO * max(1, i.compress_size):
            raise Refused(f"Its part {i.filename} is compressed suspiciously far (a possible "
                          "zip bomb); it is not read.")
    return z


# Returns: One XML part of a ZIP container, parsed.
# Errors: Refused when the part is missing, too large or holds a document type declaration
#   (none is needed; entity tricks are refused rather than parsed).
def xml_part(z: zipfile.ZipFile, name: str):
    import xml.etree.ElementTree as ET

    try:
        info = z.getinfo(name)
    except KeyError:
        raise Refused(f"It has no {name}, so it is not a document of this kind.") from None
    if info.file_size > MAX_PART_BYTES:
        raise Refused(f"Its {name} is larger than {MAX_PART_BYTES // (1024 * 1024)} MB.")
    with z.open(info) as fh:
        data = fh.read(MAX_PART_BYTES + 1)
    if len(data) > MAX_PART_BYTES:
        raise Refused(f"Its {name} is larger than {MAX_PART_BYTES // (1024 * 1024)} MB.")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise Refused(f"Its {name} declares a document type, which a document does not need; "
                      "it is not read.")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise Refused(f"Its {name} is not well-formed XML ({exc}).") from None


# Returns: text cut to max_chars from offset, with a note saying what was left out.
def window(text: str, offset: int, max_chars: int) -> tuple[str, dict]:
    total = len(text)
    offset = max(0, min(offset, total))
    part = text[offset:offset + max_chars]
    return part, {"chars": total, "offset": offset, "shown": len(part),
                  "more": offset + len(part) < total}


# ------------------------------------------------------------------ PDF

# Returns: The PDF's text, page by page, of the pages asked for.
def read_pdf(path: str, req: dict) -> dict:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError:
        raise Refused("The PDF reader is not installed here (run ./setup.sh to repair the "
                      "installation).") from None
    try:
        reader = PdfReader(path, strict=False)
        if reader.is_encrypted:
            try:
                ok = reader.decrypt("")
            except Exception:  # noqa: BLE001 - an unsupported cipher is a refusal
                ok = 0
            if not ok:
                raise Refused("The PDF is encrypted with a password; it cannot be read.")
        count = len(reader.pages)
    except PdfReadError as exc:
        raise Refused(f"It is not a readable PDF ({exc}).") from None
    pages = parse_pages(str(req.get("pages") or ""), count)
    parts = []
    for n in pages:
        try:
            text = reader.pages[n - 1].extract_text() or ""
        except Exception as exc:  # noqa: BLE001 - one broken page does not end the read
            text = f"[this page could not be read: {type(exc).__name__}]"
        parts.append(f"--- page {n} of {count} ---\n{text.strip()}")
    text, shown = window("\n\n".join(parts), int(req.get("offset") or 0),
                         int(req.get("max_chars") or DEFAULT_CHARS))
    meta = {}
    try:
        info = reader.metadata or {}
        meta = {k: str(info.get(f"/{k.title()}") or "")[:200] for k in ("title", "author")}
    except Exception:  # noqa: BLE001 - metadata is optional
        meta = {}
    return {"kind": "pdf", "pages": count, "read_pages": pages, "text": text, **shown,
            "meta": {k: v for k, v in meta.items() if v},
            "empty": not any(p.split("\n", 1)[-1].strip() for p in parts)}


# ------------------------------------------------------------------ Word

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


# Returns: The text of one Word paragraph element (tabs and breaks kept).
def _w_para(p) -> str:
    out = []
    for el in p.iter():
        tag = el.tag
        if tag == _W + "t":
            out.append(el.text or "")
        elif tag == _W + "tab":
            out.append("\t")
        elif tag in (_W + "br", _W + "cr"):
            out.append("\n")
    return "".join(out)


# Returns: A paragraph's prefix: "#" marks for a heading style, "- " for a list item.
def _w_prefix(p) -> str:
    ppr = p.find(_W + "pPr")
    if ppr is None:
        return ""
    style = ppr.find(_W + "pStyle")
    val = (style.get(_W + "val") or "") if style is not None else ""
    m = re.fullmatch(r"(?i)heading(\d)", val)
    if m:
        return "#" * int(m.group(1)) + " "
    if val.lower() == "title":
        return "# "
    return "- " if ppr.find(_W + "numPr") is not None else ""


# Returns: The lines of a Word body (paragraphs, and tables as rows of cells).
def _w_blocks(parent) -> list[str]:
    lines = []
    for el in parent:
        if el.tag == _W + "p":
            text = _w_para(el)
            lines.append(_w_prefix(el) + text if text.strip() else "")
        elif el.tag == _W + "tbl":
            for tr in el.iter(_W + "tr"):
                cells = [" ".join(_w_para(p) for p in tc.iter(_W + "p")).strip()
                         for tc in tr.findall(_W + "tc")]
                lines.append("| " + " | ".join(c.replace("\n", " ") for c in cells) + " |")
            lines.append("")
        elif el.tag == _W + "sdt":
            content = el.find(_W + "sdtContent")
            if content is not None:
                lines.extend(_w_blocks(content))
    return lines


# Returns: The text of a Word .docx file: headings marked with #, list items with "- ",
#   tables as rows of cells; headers, footers, notes and comments are not read.
def read_docx(path: str, req: dict) -> dict:
    z = check_zip(path)
    root = xml_part(z, "word/document.xml")
    body = root.find(_W + "body")
    lines = _w_blocks(body if body is not None else root)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    shown_text, shown = window(text, int(req.get("offset") or 0),
                               int(req.get("max_chars") or DEFAULT_CHARS))
    return {"kind": "docx", "text": shown_text, **shown,
            "tables": len(body.findall(_W + "tbl")) if body is not None else 0}


# ------------------------------------------------------------------ spreadsheets

# Returns: The sheet asked for by name or 1-based number ("" = the first) among names.
# Errors: Refused when there is no such sheet.
def pick_sheet(names: list[str], want: str) -> int:
    want = (want or "").strip()
    if not want:
        return 0
    if want in names:
        return names.index(want)
    if want.isdigit() and 1 <= int(want) <= len(names):
        return int(want) - 1
    raise Refused(f"There is no sheet {want!r}; the sheets are: "
                  + ", ".join(repr(n) for n in names[:50]) + ".")


# Returns: The range text of the cells r0..r1, c0..c1 ("C5" for one cell).
def range_text(r0: int, c0: int, r1: int, c1: int) -> str:
    first, last = f"{col_letters(c0)}{r0}", f"{col_letters(c1)}{r1}"
    return first if first == last else f"{first}:{last}"


# Returns: A spreadsheet answer: every sheet's size, and the cells of the range read (rng),
#   without its trailing empty rows and columns. "range" names the cells shown; "asked" is
#   added when the person named a range (asked) and the cells shown are fewer.
def sheet_answer(kind: str, sheets: list[dict], index: int, rows: list, rng: tuple,
                 asked: str = "") -> dict:
    r0, c0, r1, c1 = rng
    rows = [list(r) for r in rows]
    while rows and not any(rows[-1]):
        rows.pop()
    width = max((len(r) for r in rows), default=0)
    while width and not any(len(r) >= width and r[width - 1] for r in rows):
        width -= 1
    rows = [r[:width] for r in rows]
    shown = (range_text(r0, c0, r0 + len(rows) - 1, c0 + width - 1) if rows
             else range_text(r0, c0, r1, c1))
    out = {"kind": kind, "sheets": sheets, "sheet": sheets[index]["name"], "range": shown,
           "text": grid_text(rows, r0, c0)}
    if asked and shown != range_text(r0, c0, r1, c1):
        out["asked"] = range_text(r0, c0, r1, c1)
    return out


# Returns: (rows, columns, all counted, budget left): the last row and the last column of a
#   worksheet that hold a value, counted from its cells until budget cells were read (all
#   counted False: the sizes of the part read). Styled empty cells, which make the size the
#   file records too large, are not counted.
def _xlsx_used(ws, budget: int) -> tuple[int, int, bool, int]:
    ws.reset_dimensions()
    rows = cols = 0
    for i, row in enumerate(ws.iter_rows(values_only=True), 1):
        budget -= len(row) + 1
        if budget < 0:
            return rows, cols, False, 0
        for j in range(len(row) - 1, -1, -1):
            if row[j] is not None and row[j] != "":
                rows, cols = i, max(cols, j + 1)
                break
    return rows, cols, True, budget


# Returns: The sheets and a range of cells of an .xlsx or .xlsm workbook (the values Excel
#   last calculated; formulas are not run).
def read_xlsx(path: str, req: dict) -> dict:
    check_zip(path)
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise Refused("The spreadsheet reader is not installed here (run ./setup.sh to repair "
                      "the installation).") from None
    try:
        wb = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except Exception as exc:  # noqa: BLE001 - any parse failure is a refusal
        raise Refused(f"It is not a readable workbook ({type(exc).__name__}: "
                      f"{str(exc)[:200]}).") from None
    names = list(wb.sheetnames)
    index = pick_sheet(names, str(req.get("sheet") or ""))
    # Each sheet's used size, counted from its cells (the size the file records may be wrong
    # or too large). Past MAX_SCAN_CELLS cells read in all, a size is that of the part read,
    # marked "partial" with the size the file records.
    sheets, used, budget = [], [], MAX_SCAN_CELLS
    for ws in wb.worksheets:
        recorded = [ws.max_row or 0, ws.max_column or 0]
        rows_n = cols_n = 0
        whole = False
        if budget > 0:
            with contextlib.suppress(Exception):  # unreadable: nothing counted, partial
                rows_n, cols_n, whole, budget = _xlsx_used(ws, budget)
        used.append((rows_n, cols_n) if whole else None)
        sheets.append({"name": ws.title, "rows": rows_n, "columns": cols_n,
                       **({} if whole else {"partial": True, "recorded": recorded})})
    text = str(req.get("range") or "")
    rng = parse_range(text)
    if not text.strip() and used[index] is not None:
        # The default range, no larger than the cells the sheet uses.
        rng = (1, 1, max(1, min(DEFAULT_RANGE[2], used[index][0])),
               max(1, min(DEFAULT_RANGE[3], used[index][1])))
    r0, c0, r1, c1 = rng
    ws = wb.worksheets[index]
    rows = []
    for row in ws.iter_rows(min_row=r0, max_row=r1, min_col=c0, max_col=c1, values_only=True):
        rows.append([cell_text(v) for v in row])
    wb.close()
    return sheet_answer("xlsx", sheets, index, rows, rng, asked=text.strip())


_T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_X = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"


# Adds the text of an ODS element to out: its text, spaces (text:s), tabs and line breaks,
# its children's text and their tails.
def _ods_walk(el, out: list) -> None:
    if el.text:
        out.append(el.text)
    for child in el:
        if child.tag == _X + "s":
            out.append(" " * min(int(child.get(_X + "c") or 1), 1000))
        elif child.tag == _X + "tab":
            out.append("\t")
        elif child.tag == _X + "line-break":
            out.append("\n")
        else:
            _ods_walk(child, out)
        if child.tail:
            out.append(child.tail)


# Returns: The text of an ODS cell's paragraphs, one line each.
def _ods_text(cell) -> str:
    paras = []
    for p in cell.iter(_X + "p"):
        out: list = []
        _ods_walk(p, out)
        paras.append("".join(out))
    return "\n".join(paras)


# Returns: An ODS cell's value as text (numbers as stored, dates ISO, booleans TRUE/FALSE).
def _ods_value(cell) -> str:
    kind = cell.get(_O + "value-type")
    if kind in ("float", "percentage", "currency"):
        try:
            return cell_text(float(cell.get(_O + "value")))
        except (TypeError, ValueError):
            return cell_text(_ods_text(cell))
    if kind == "date":
        return cell.get(_O + "date-value") or ""
    if kind == "time":
        return cell.get(_O + "time-value") or ""
    if kind == "boolean":
        return "TRUE" if (cell.get(_O + "boolean-value") or "") == "true" else "FALSE"
    return cell_text(_ods_text(cell))


# Returns: (rows of the range, used rows, used columns) of one ODS table, expanding repeated
#   rows and cells only as far as needed (a sheet may repeat an empty row a million times).
def _ods_grid(table, rng: tuple) -> tuple[list, int, int]:
    r0, c0, r1, c1 = rng
    rows: list = []
    used_r = used_c = r = 0
    for row in table.iter(_T + "table-row"):
        reps = min(int(row.get(_T + "number-rows-repeated") or 1), 1_048_576)
        cells: list = []
        c, filled = 0, False
        for cell in row:
            if cell.tag not in (_T + "table-cell", _T + "covered-table-cell"):
                continue
            n = min(int(cell.get(_T + "number-columns-repeated") or 1), 16_384)
            value = _ods_value(cell)
            if value:
                filled, used_c = True, max(used_c, c + n)
            take = max(0, min(c + n, c1) - max(c, c0 - 1))
            cells.extend([value] * take)
            c += n
        if filled:
            used_r = max(used_r, r + reps)
        for _ in range(max(0, min(r + reps, r1) - max(r + 1, r0) + 1)):
            rows.append(list(cells))
        r += reps
    return rows[:max(0, min(r1, used_r) - r0 + 1)], used_r, used_c


# Returns: The sheets and a range of cells of an OpenDocument spreadsheet (.ods).
def read_ods(path: str, req: dict) -> dict:
    z = check_zip(path)
    root = xml_part(z, "content.xml")
    tables = list(root.iter(_T + "table"))
    if not tables:
        raise Refused("It holds no sheet.")
    names = [t.get(_T + "name") or f"Sheet{i}" for i, t in enumerate(tables, 1)]
    index = pick_sheet(names, str(req.get("sheet") or ""))
    rng = parse_range(str(req.get("range") or ""))
    sheets = []
    rows: list = []
    for i, t in enumerate(tables):
        got, used_r, used_c = _ods_grid(t, rng if i == index else (1, 1, 1, 1))
        sheets.append({"name": names[i], "rows": used_r, "columns": used_c})
        if i == index:
            rows = got
    return sheet_answer("ods", sheets, index, rows, rng,
                        asked=str(req.get("range") or "").strip())


# Returns: The delimiter of a CSV sample (",", ";", tab or "|"; "," when unsure).
def sniff(sample: str, path: str) -> str:
    if path.lower().endswith((".tsv", ".tab")):
        return "\t"
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


# Yields: An open CSV file's reader (UTF-8, a BOM removed, undecodable bytes replaced) and its
#   delimiter; the file is closed after.
@contextlib.contextmanager
def csv_reader(path: str):
    csv.field_size_limit(1024 * 1024)
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        sample = fh.read(65536)
        fh.seek(0)
        delim = sniff(sample, path)
        yield csv.reader(fh, delimiter=delim), delim


# Returns: The size and a range of cells of a CSV or TSV file.
def read_csv(path: str, req: dict) -> dict:
    rng = parse_range(str(req.get("range") or ""))
    r0, c0, r1, c1 = rng
    rows, total, width = [], 0, 0
    with csv_reader(path) as (reader, delim):
        try:
            for i, row in enumerate(reader, 1):
                total = i
                width = max(width, len(row))
                if r0 <= i <= r1:
                    rows.append([cell_text(v) for v in row[c0 - 1:c1]])
        except csv.Error as exc:
            raise Refused(f"It is not a readable CSV file (line {total + 1}: {exc}).") from None
    sheets = [{"name": os.path.basename(path), "rows": total, "columns": width,
               "delimiter": {"\t": "tab"}.get(delim, delim)}]
    return sheet_answer("csv", sheets, 0, rows, rng, asked=str(req.get("range") or "").strip())


# ------------------------------------------------------------------ OpenDocument text

# Returns: The lines of an OpenDocument text body: headings marked with # by outline level,
#   list items with "- ", tables as rows of cells, sections and frames read through.
def _odt_blocks(parent, listed: bool = False) -> list[str]:
    lines = []
    for el in parent:
        if el.tag in (_X + "p", _X + "h"):
            out: list = []
            _ods_walk(el, out)
            text = "".join(out)
            prefix = ("#" * max(1, min(int(el.get(_X + "outline-level") or 1), 6)) + " "
                      if el.tag == _X + "h" else "- " if listed else "")
            lines.append(prefix + text if text.strip() else "")
        elif el.tag == _X + "list":
            for item in el:
                lines.extend(_odt_blocks(item, listed=True))
        elif el.tag == _T + "table":
            for tr in el.iter(_T + "table-row"):
                cells = [_ods_text(c).replace("\n", " ").strip() for c in tr
                         if c.tag in (_T + "table-cell", _T + "covered-table-cell")]
                lines.append("| " + " | ".join(cells) + " |")
            lines.append("")
        elif el.tag in (_X + "section", _X + "list-item", _X + "list-header"):
            lines.extend(_odt_blocks(el, listed))
    return lines


# Returns: The text of an OpenDocument text file (.odt), as read_docx gives a Word file's.
def read_odt(path: str, req: dict) -> dict:
    z = check_zip(path)
    root = xml_part(z, "content.xml")
    body = next(root.iter("{urn:oasis:names:tc:opendocument:xmlns:office:1.0}text"), None)
    lines = _odt_blocks(body if body is not None else root)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    shown_text, shown = window(text, int(req.get("offset") or 0),
                               int(req.get("max_chars") or DEFAULT_CHARS))
    return {"kind": "odt", "text": shown_text, **shown,
            "tables": len(list(body.iter(_T + "table"))) if body is not None else 0}


# Returns: The text of a plain text file (UTF-8; bytes that are not are replaced), in parts
#   as read_docx gives them.
# Errors: Refused for a file that holds NUL bytes in its first 64 KiB (not text).
def read_plain(path: str, req: dict) -> dict:
    with open(path, "rb") as fh:
        data = fh.read(MAX_TEXT_BYTES + 1)
    if b"\x00" in data[:65536]:
        raise Refused("It is not a text file, and not a document kind this tool reads "
                      f"({', '.join(sorted(READERS))}).")
    text = data[:MAX_TEXT_BYTES].decode("utf-8", errors="replace")
    shown_text, shown = window(text, int(req.get("offset") or 0),
                               int(req.get("max_chars") or DEFAULT_CHARS))
    return {"kind": "text", "text": shown_text, **shown}


READERS = {".pdf": read_pdf, ".docx": read_docx, ".odt": read_odt, ".xlsx": read_xlsx,
           ".xlsm": read_xlsx, ".ods": read_ods, ".csv": read_csv, ".tsv": read_csv,
           ".tab": read_csv}
# A plain text file is read up to this many bytes.
MAX_TEXT_BYTES = 20 * 1024 * 1024


# Answers a read request.
def do_read(req: dict) -> dict:
    path = str(req.get("path") or "")
    ext = os.path.splitext(path)[1].lower()
    # Any other file is read as plain text when it is text (read_plain refuses one that is not).
    fn = READERS.get(ext, read_plain)
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        raise Refused(f"The file is {size // (1024 * 1024)} MB; at most "
                      f"{MAX_FILE_BYTES // (1024 * 1024)} MB is read.")
    readers = str(req.get("readers") or "")
    if readers and os.path.isdir(readers):
        sys.path.append(readers)
    req = {**req, "max_chars": max(1, min(int(req.get("max_chars") or DEFAULT_CHARS),
                                          MAX_CHARS))}
    return {"ok": True, "bytes": size, **fn(path, req)}


# ------------------------------------------------------------------ queries

# Returns: name made into an SQL identifier (letters, digits, _; not starting with a digit).
def ident(name: str) -> str:
    out = re.sub(r"\W", "_", name.strip(), flags=re.ASCII).strip("_") or "t"
    return ("t_" + out if out[0].isdigit() else out)[:60]


# Returns: name quoted as an SQL identifier.
def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# Returns: The SQL type of a column's values: INTEGER, REAL or TEXT (empty cells ignored).
def column_type(values) -> str:
    kind = "INTEGER"
    seen = False
    for v in values:
        if v == "":
            continue
        seen = True
        if kind == "INTEGER":
            if re.fullmatch(r"[+-]?\d{1,18}", v):
                continue
            kind = "REAL"
        try:
            if math.isfinite(float(v)) and v.strip().lower() not in ("nan", "inf", "infinity"):
                continue
        except ValueError:
            pass
        return "TEXT"
    return kind if seen else "TEXT"


# Turns a csv.Error inside it into a refusal naming the file.
@contextlib.contextmanager
def _csv_errors(path: str):
    try:
        yield
    except csv.Error as exc:
        raise Refused(f"{os.path.basename(path)} is not a readable CSV file ({exc}).") from None


# Loads a CSV file into the table name of conn (column names from its first row, types
# from its values).
# Returns: {"table", "rows", "columns", "truncated"}.
def load_csv(conn, path: str, name: str) -> dict:
    with csv_reader(path) as (reader, _), _csv_errors(path):
        header = next(reader, None)
        if not header:
            raise Refused(f"{os.path.basename(path)} is empty.")
        cols, seen = [], set()
        for i, h in enumerate(header, 1):
            c = (h.strip() or f"column{i}")[:100]
            base, k = c, 2
            while c.lower() in seen:
                c, k = f"{base}_{k}", k + 1
            seen.add(c.lower())
            cols.append(c)
        rows, truncated = [], False
        for row in reader:
            if len(rows) >= MAX_CSV_ROWS:
                truncated = True
                break
            rows.append((row + [""] * len(cols))[:len(cols)])
    types = [column_type(r[i] for r in rows) for i in range(len(cols))]
    conn.execute(f"CREATE TABLE {quote(name)} ("
                 + ", ".join(f"{quote(c)} {t}" for c, t in zip(cols, types)) + ")")

    def conv(v: str, t: str):
        if v == "":
            return None
        if t == "INTEGER":
            return int(v)
        if t == "REAL":
            return float(v)
        return v

    conn.executemany(f"INSERT INTO {quote(name)} VALUES ({', '.join('?' * len(cols))})",
                     ([conv(v, t) for v, t in zip(r, types)] for r in rows))
    return {"table": name, "rows": len(rows), "columns": [f"{c} {t}" for c, t in zip(cols, types)],
            "truncated": truncated}


# The authorizer actions a query may take: reading, selecting, calling functions, recursion.
_READ_ACTIONS = ("SQLITE_SELECT", "SQLITE_READ", "SQLITE_FUNCTION", "SQLITE_RECURSIVE")
# Functions refused even when the build has them.
_DENIED_FUNCTIONS = frozenset({"load_extension", "readfile", "writefile", "edit",
                               "fts3_tokenizer", "sqlite_dbpage"})


# Returns: The authorizer that lets a statement read and nothing else.
def read_only_authorizer(sqlite3):
    allowed = {getattr(sqlite3, a) for a in _READ_ACTIONS if hasattr(sqlite3, a)}
    func = getattr(sqlite3, "SQLITE_FUNCTION", None)

    def authorize(action, arg1, arg2, db, trigger):
        if action == func and str(arg2 or "").lower() in _DENIED_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY
    return authorize


# Returns: The tables and columns the query can use, as lines.
def schema_lines(conn) -> list[str]:
    lines = []
    dbs = [r[1] for r in conn.execute("PRAGMA database_list") if r[1] != "temp"]
    for db in dbs:
        for (name,) in conn.execute(f"SELECT name FROM {quote(db)}.sqlite_master WHERE type IN "
                                    "('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            cols = [f"{r[1]} {r[2]}".strip() for r in
                    conn.execute(f"PRAGMA {quote(db)}.table_info({quote(name)})")]
            where = "" if db == "main" else f"{db}."
            lines.append(f"{where}{name}({', '.join(cols)})")
    return lines


# Answers a query request: loads the CSV sources, attaches the SQLite sources read-only, then
# runs one statement that may only read, within the time and row limits.
def do_query(req: dict) -> dict:
    import sqlite3

    sources = req.get("sources") or []
    max_rows = max(1, min(int(req.get("max_rows") or DEFAULT_QUERY_ROWS), MAX_QUERY_ROWS))
    seconds = max(0.1, min(float(req.get("seconds") or DEFAULT_QUERY_SECONDS), 120.0))
    conn = sqlite3.connect(":memory:", uri=True, isolation_level=None)
    loaded, names = [], set()
    for src in sources:
        path, kind = str(src.get("path") or ""), str(src.get("type") or "")
        name = ident(str(src.get("name") or os.path.splitext(os.path.basename(path))[0]))
        if name.lower() in names or name.lower() in ("main", "temp"):
            raise Refused(f"Two sources would both be called {name}; give each a name.")
        names.add(name.lower())
        if kind == "sqlite":
            with open(path, "rb") as fh:
                if fh.read(16) != b"SQLite format 3\x00":
                    raise Refused(f"{os.path.basename(path)} is not a SQLite database.")
            from urllib.parse import quote as urlquote

            uri = f"file:{urlquote(path)}?mode=ro&immutable=1"
            conn.execute("ATTACH DATABASE ? AS " + quote(name), (uri,))
            loaded.append({"database": name, "file": os.path.basename(path)})
        else:
            loaded.append({**load_csv(conn, path, name), "file": os.path.basename(path)})
    # From here on the connection only reads: no more attachments, query_only, and an
    # authorizer that refuses every action but reading.
    if hasattr(conn, "setlimit"):
        conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, len([s for s in loaded if "database" in s]))
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 50_000_000)
    conn.execute("PRAGMA query_only = ON")
    schema = schema_lines(conn)
    sql = str(req.get("sql") or "").strip()
    if not sql:
        return {"ok": True, "sources": loaded, "schema": schema, "columns": [], "rows": []}
    conn.set_authorizer(read_only_authorizer(sqlite3))
    deadline = time.monotonic() + seconds
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 2000)
    started = time.monotonic()
    try:
        cur = conn.execute(sql)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(max_rows + 1)
    except sqlite3.Warning as exc:
        raise Refused(f"The query was refused: {exc}.") from None
    except sqlite3.DatabaseError as exc:
        text = str(exc)
        if "interrupted" in text:
            raise Refused(f"The query was stopped at its time limit of {seconds:g} s.") from None
        if "not authorized" in text or "authorization denied" in text or "prohibited" in text or "readonly" in text \
                or "read-only" in text or "query_only" in text:
            raise Refused("The query was refused: queries here may only read (SELECT, WITH); "
                          f"nothing is changed, attached or loaded ({text}).") from None
        raise Refused(f"The query failed: {text}.") from None
    more = len(rows) > max_rows
    out = [[cell_text(f"<blob of {len(v)} bytes>" if isinstance(v, (bytes, bytearray)) else v)
            for v in r] for r in rows[:max_rows]]
    return {"ok": True, "sources": loaded, "schema": schema, "columns": cols, "rows": out,
            "more": more, "seconds": round(time.monotonic() - started, 3)}


# ------------------------------------------------------------------ charts

# Answers a chart request: draws the chart and writes it to out.
def do_chart(req: dict) -> dict:
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import haskap_doc_charts as charts

    chart = req.get("spec")
    problems = charts.check(chart)
    if problems:
        raise Refused(" ".join(problems))
    try:
        fmt, data = charts.render(chart)
    except ValueError as exc:
        raise Refused(str(exc)) from None
    out = str(req.get("out") or "")
    with open(out, "wb") as fh:
        fh.write(data)
    import hashlib

    return {"ok": True, "format": fmt, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "width": chart.get("width", 960), "height": chart.get("height", 540)}


# Answers one request.
# Returns: The answer dict ({"ok": False, "error"} for a refusal or a failure).
def handle(req: dict) -> dict:
    op = req.get("op")
    fn = {"read": do_read, "query": do_query, "chart": do_chart}.get(op)
    if fn is None:
        return {"ok": False, "error": f"unknown op {op!r}"}
    try:
        return fn(req)
    except Refused as exc:
        return {"ok": False, "error": str(exc)}
    except MemoryError:
        return {"ok": False, "error": "It needed more memory than its limit."}
    except RecursionError:
        return {"ok": False, "error": "It is nested too deeply to read."}
    except OSError as exc:
        return {"ok": False, "error": f"It could not be opened ({exc.strerror or exc})."}
    except Exception as exc:  # noqa: BLE001 - an untrusted file may break any library
        return {"ok": False, "error": f"It could not be read ({type(exc).__name__}: "
                                      f"{str(exc)[:300]}).",
                "trace": traceback.format_exc().splitlines()[-4:]}


# Reads the request from stdin, sets the limits and prints the answer.
# Returns: The exit code (0 whenever an answer was printed).
def main() -> int:
    req = json.loads(sys.stdin.read() or "{}")
    _limit(req.get("limits"))
    sys.setrecursionlimit(5000)
    answer = handle(req)
    sys.stdout.write(RESULT_MARK + json.dumps(answer, default=str) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
