# tests/support/documents_world.py
# Purpose: Small real document files made by the tests (PDF, Word, Excel, OpenDocument, SQLite) and the `readers` fixture: the installed document readers.
# Used by: tests/documents/test_document_tools.py, tests/documents/test_documents_runtime.py.
#
# Every file is written here byte by byte with the standard library, so the tests depend on no
# library to make them: a PDF with one Helvetica text line per page, a .docx with a heading, a
# list item and a table, an .xlsx with shared strings, numbers and a date, an .ods with repeated
# rows and columns. The readers (pypdf, openpyxl) are found where ./setup.sh installed them:
# the suite's toolchains folder, or a folder named in HASKAP_TEST_ISOLATED_TOOLCHAINS. Without
# them the tests that need them skip, saying so; with HASKAP_DOCUMENTS_TESTS set a missing
# installation fails them instead.

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

REQUIRED = os.environ.get("HASKAP_DOCUMENTS_TESTS", "")


# Writes a PDF of one text line per page (Helvetica, uncompressed content streams).
def make_pdf(path: Path, pages: list[str]) -> Path:
    objs: list[bytes] = []
    n = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    font = 3 + 2 * n
    for i, text in enumerate(pages):
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 14 Tf 72 720 Td ({safe}) Tj ET".encode()
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents "
                    f"{4 + 2 * i} 0 R /Resources << /Font << /F1 {font} 0 R >> >> >>".encode())
        objs.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream
                    + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
            .encode())
    path.write_bytes(bytes(out))
    return path


_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


# Returns: A Word paragraph's XML: text in one run, with a style and a list mark when given.
def _wp(text: str, style: str = "", listed: bool = False) -> str:
    ppr = ""
    if style or listed:
        ppr = ("<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "")
               + ('<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>' if listed else "")
               + "</w:pPr>")
    return f"<w:p>{ppr}<w:r><w:t xml:space=\"preserve\">{text}</w:t></w:r></w:p>"


# Writes a .docx: a heading, a paragraph, a list item and a two-row table (document_xml
# replaces the body when given).
def make_docx(path: Path, document_xml: str | bytes | None = None) -> Path:
    body = (_wp("Quarterly report", "Heading1") + _wp("Revenue grew in every region.")
            + _wp("North first", listed=True)
            + "<w:tbl><w:tr><w:tc>" + _wp("Region") + "</w:tc><w:tc>" + _wp("Revenue")
            + "</w:tc></w:tr><w:tr><w:tc>" + _wp("North") + "</w:tc><w:tc>" + _wp("1200")
            + "</w:tc></w:tr></w:tbl>" + _wp("End of report."))
    doc = document_xml if document_xml is not None else (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document {_W}>'
        f"<w:body>{body}</w:body></w:document>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", (
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
            'package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.wordprocessingml.document.main+xml"/></Types>'))
        z.writestr("word/document.xml", doc)
    return path


# Returns: An Excel column's letters.
def _col(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


# Writes an .xlsx: sheets {name: rows}; a cell is a str (shared string), a number, or
# ("date", serial) (an Excel date serial shown with the date format).
def make_xlsx(path: Path, sheets: dict) -> Path:
    strings: list[str] = []
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rel = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    parts = {}
    for i, rows in enumerate(sheets.values(), 1):
        xml = []
        for r, row in enumerate(rows, 1):
            cells = []
            for c, v in enumerate(row, 1):
                ref = f"{_col(c)}{r}"
                if isinstance(v, str):
                    if v not in strings:
                        strings.append(v)
                    cells.append(f'<c r="{ref}" t="s"><v>{strings.index(v)}</v></c>')
                elif isinstance(v, tuple):
                    cells.append(f'<c r="{ref}" s="1"><v>{v[1]}</v></c>')
                else:
                    cells.append(f'<c r="{ref}"><v>{v}</v></c>')
            xml.append(f'<row r="{r}">{"".join(cells)}</row>')
        parts[f"xl/worksheets/sheet{i}.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?><worksheet {ns}><sheetData>{"".join(xml)}'
            "</sheetData></worksheet>")
    names = list(sheets)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", (
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
            'package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.'
            'openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType='
            '"application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/'
                      'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                      for i in range(1, len(names) + 1))
            + '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.spreadsheetml.styles+xml"/><Override PartName="/xl/sharedStrings.xml"'
            ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.'
            'sharedStrings+xml"/></Types>'))
        z.writestr("_rels/.rels", (
            '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.'
            'openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://'
            'schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>'))
        z.writestr("xl/workbook.xml", (
            f'<?xml version="1.0" encoding="UTF-8"?><workbook {ns} {rel}><sheets>'
            + "".join(f'<sheet name="{n}" sheetId="{i}" r:id="rId{i}"/>'
                      for i, n in enumerate(names, 1)) + "</sheets></workbook>"))
        k = len(names)
        z.writestr("xl/_rels/workbook.xml.rels", (
            '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.'
            'openxmlformats.org/package/2006/relationships">'
            + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/'
                      f'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.'
                      'xml"/>' for i in range(1, k + 1))
            + f'<Relationship Id="rId{k + 1}" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            f'<Relationship Id="rId{k + 2}" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
            "</Relationships>"))
        z.writestr("xl/styles.xml", (
            f'<?xml version="1.0" encoding="UTF-8"?><styleSheet {ns}><fonts count="1"><font><sz '
            'val="11"/><name val="Calibri"/></font></fonts><fills count="1"><fill><patternFill '
            'patternType="none"/></fill></fills><borders count="1"><border><left/><right/><top/>'
            '<bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0"/>'
            '<xf numFmtId="14" applyNumberFormat="1"/></cellXfs></styleSheet>'))
        z.writestr("xl/sharedStrings.xml", (
            f'<?xml version="1.0" encoding="UTF-8"?><sst {ns} count="{len(strings)}">'
            + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>"))
        for name, xml in parts.items():
            z.writestr(name, xml)
    return path


# Writes an .ods with one sheet "Stock": a header, two data rows, then an empty row repeated a
# million times and a cell repeated across 1000 columns (as office suites write them).
def make_ods(path: Path) -> Path:
    t = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
    o = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    x = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"

    def cell(v) -> str:
        if isinstance(v, str):
            return f'<table:table-cell office:value-type="string"><text:p>{v}</text:p></table:table-cell>'
        return (f'<table:table-cell office:value-type="float" office:value="{v}"><text:p>{v}'
                "</text:p></table:table-cell>")

    rows = [["item", "count"], ["bolts", 120], ["nuts  extra", 7.5]]
    body = "".join("<table:table-row>" + "".join(cell(v) for v in r)
                   + '<table:table-cell table:number-columns-repeated="1000"/></table:table-row>'
                   for r in rows)
    body += ('<table:table-row table:number-rows-repeated="1048000"><table:table-cell '
             'table:number-columns-repeated="1024"/></table:table-row>')
    content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content xmlns:office="{o}" '
               f'xmlns:table="{t}" xmlns:text="{x}"><office:body><office:spreadsheet>'
               f'<table:table table:name="Stock">{body}</table:table>'
               '<table:table table:name="Empty"/></office:spreadsheet></office:body>'
               "</office:document-content>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("content.xml", content)
    return path


# Returns: The toolchains folder holding the declared document readers (the suite's own first,
#   then the isolated folder), or None.
# Errors: RuntimeError when the folder found is not a pinned one (tests.support.pinned).
def readers_root() -> Path | None:
    from harness.documents import runtime
    from harness.runtime import toolchains
    from tests.support import pinned

    saved = os.environ.get("HASKAP_TOOLCHAINS")
    candidates = [toolchains.install_root()]
    isolated = (os.environ.get(pinned.ISOLATED_ENV) or "").strip()
    if isolated:
        candidates.append(Path(isolated))
    try:
        for root in candidates:
            os.environ["HASKAP_TOOLCHAINS"] = str(root)
            found = runtime.find()
            if found is not None:
                why = pinned.refusal(found.home, what="the document readers")
                if why:
                    raise RuntimeError(why)
                return root
    finally:
        if saved is None:
            os.environ.pop("HASKAP_TOOLCHAINS", None)
        else:
            os.environ["HASKAP_TOOLCHAINS"] = saved
    return None


# Fixture: the installed document readers for one test (HASKAP_TOOLCHAINS set to their folder).
# Returns: yields harness.documents.runtime.find()'s Runtime.
# Errors: skips without them (fails with HASKAP_DOCUMENTS_TESTS set).
@pytest.fixture(name="readers")
def readers_fixture(monkeypatch):
    root = readers_root()
    if root is None:
        if REQUIRED:
            pytest.fail(f"HASKAP_DOCUMENTS_TESTS={REQUIRED}: the document readers are not "
                        "installed (./setup.sh)")
        pytest.skip("the document readers are not installed (./setup.sh; "
                    "HASKAP_DOCUMENTS_TESTS=required makes this a failure)")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))
    from harness.documents import runtime

    return runtime.find()
