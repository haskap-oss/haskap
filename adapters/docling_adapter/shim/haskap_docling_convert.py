# adapters/docling_adapter/shim/haskap_docling_convert.py
# Purpose: Converts every document in a folder with Docling (unmodified, its pinned
#   installation) through its documented Python API (DocumentConverter): PDFs by its
#   model-free native pipeline (NativePdfFormatOption: the text the PDF holds, read by
#   docling-parse; no layout, table or OCR model), Word, PowerPoint, Excel, HTML, Markdown,
#   CSV and AsciiDoc by its declarative backends (no model). Each document is written as
#   Markdown and as Docling's own JSON (DoclingDocument), images as placeholders, beside a
#   summary of what was converted.
# Used by: adapters/docling_adapter/runner.py (started in Docling's jail as
#   `python -m haskap_docling_convert`).
#
# Exit codes: 0 every document converted; 2 some converted, some not; 3 none could be.

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# The formats it reads, by Docling's own InputFormat names: the ones its installed extras
# read with no model (format-pdf, format-office, format-web; CSV and AsciiDoc need none).
FORMATS = ("pdf", "docx", "pptx", "xlsx", "html", "md", "csv", "asciidoc")
SUMMARY = "conversion.json"
DOCUMENTS = "documents"


# Returns: The files under ``folder`` whose extension Docling reads as one of FORMATS,
#   sorted by their path relative to ``folder``.
def documents_in(folder: Path) -> list[Path]:
    from docling.datamodel.base_models import FormatToExtensions, InputFormat

    exts = {e.lower() for f in FORMATS for e in FormatToExtensions[InputFormat(f)]}
    return sorted((p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
                   and p.suffix.lower().lstrip(".") in exts),
                  key=lambda p: p.relative_to(folder).as_posix())


# Returns: Docling's DocumentConverter for FORMATS, PDFs on its native pipeline with no
#   page or picture images, nothing remote and no plugin from outside.
def converter():
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import NativePdfPipelineOptions
    from docling.document_converter import DocumentConverter, NativePdfFormatOption

    pdf = NativePdfPipelineOptions(enable_remote_services=False,
                                   allow_external_plugins=False,
                                   generate_page_images=False,
                                   generate_picture_images=False)
    return DocumentConverter(
        allowed_formats=[InputFormat(f) for f in FORMATS],
        format_options={InputFormat.PDF: NativePdfFormatOption(pipeline_options=pdf)})


# Converts each document under ``src`` into ``out``/documents/<its path>.md and .json and
# writes ``out``/conversion.json (each document: its path, status, pages, outputs, errors).
# Returns: The exit code (see the header).
def convert(src: Path, out: Path) -> int:
    from docling.datamodel.base_models import ConversionStatus
    from docling_core.types.doc import ImageRefMode

    found = documents_in(src)
    rows: list[dict] = []
    conv = converter() if found else None
    for path in found:
        rel = path.relative_to(src).as_posix()
        row: dict = {"document": rel, "status": "failure", "outputs": [], "errors": []}
        rows.append(row)
        try:
            res = conv.convert(path, raises_on_error=False)
        except Exception as exc:  # noqa: BLE001 - one unreadable document is reported, not fatal
            row["errors"].append(f"{type(exc).__name__}: {exc}"[:500])
            continue
        row["status"] = str(getattr(res.status, "value", res.status))
        row["errors"] = [str(getattr(e, "error_message", e))[:500] for e in res.errors]
        row["pages"] = len(res.pages) if res.pages else None
        if res.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
            continue
        target = out / DOCUMENTS / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        md, js = target.with_name(target.name + ".md"), target.with_name(target.name + ".json")
        res.document.save_as_markdown(md, image_mode=ImageRefMode.PLACEHOLDER)
        res.document.save_as_json(js, image_mode=ImageRefMode.PLACEHOLDER)
        row["outputs"] = [p.relative_to(out).as_posix() for p in (md, js)]
    done = [r for r in rows if r["outputs"]]
    summary = {"converted": len(done), "documents": len(rows), "formats": list(FORMATS),
               "pdf_pipeline": "native", "results": rows}
    (out / SUMMARY).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if not done:
        return 3
    return 0 if len(done) == len(rows) else 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="haskap_docling_convert")
    ap.add_argument("--documents", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    return convert(args.documents, args.out)


if __name__ == "__main__":
    sys.exit(main())
