# adapters/ocrmypdf_adapter/runner.py
# Purpose: How Haskap starts OCRmyPDF (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. Everything is set through its documented options:
#   the one PDF given (read-only), the language (English unless the task names another the
#   installation holds), pages rotated and deskewed as it decides, its output as a plain PDF
#   with a text layer (searchable.pdf), or as PDF/A when the task asks ("output: pdfa", or
#   pdfa-1, pdfa-2, pdfa-3) through its own internal backend (pikepdf repairs the file, declares
#   PDF/A and validates the bytes written; Ghostscript, AGPL-3.0, is never installed or used,
#   so a file only Ghostscript's colour conversion or font embedding could make PDF/A fails
#   plainly), and the text as a sidecar file (text.txt). Its OCR
#   engine is the pinned Tesseract 5.5 (its program and libraries from the installation, its
#   language data the pinned tessdata_fast files); its pages are drawn by pypdfium2.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome

OUTPUT, SIDECAR = "searchable.pdf", "text.txt"


# Returns: The one PDF to make searchable: the pdf input (a file, or a folder holding exactly
#   one), else the one in the working copy.
# Errors: ValueError when there is none, or more than one.
def pdf(ctx) -> Path:
    given = ctx.inputs.get("pdf")
    if given is not None and Path(given).is_file():
        found = [Path(given)]
    else:
        folder = Path(given) if given is not None else ctx.workspace
        found = sorted(p for p in folder.rglob("*.pdf") if p.is_file() and not p.is_symlink())
    if len(found) != 1:
        raise ValueError("OCRmyPDF makes one PDF searchable; "
                         + (f"{len(found)} were given" if found else "none was given"))
    return found[0]


# Returns: The folder of Tesseract's data in the installation ``inst``: its package's own
#   (its configs), with the pinned language data put there.
def tessdata(inst: Path) -> Path:
    return inst / "tesseract" / "usr" / "share" / "tesseract-ocr" / "5" / "tessdata"


# Returns: The language the task names ("language: deu"), else "eng"; only one the
#   installation holds language data for.
def language(ctx) -> str:
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*language:\s*([a-z_+]+)\s*$", text, re.MULTILINE)
    lang = m.group(1) if m else "eng"
    held = {p.stem for p in tessdata(ctx.install_dir).glob("*.traineddata")}
    if any(part not in held for part in lang.split("+")):
        raise ValueError(f"no language data for {lang!r} is installed "
                         f"(installed: {', '.join(sorted(held - {'osd'}))})")
    return lang


# The PDF/A output types the task may ask for ("output: pdfa-2"), OCRmyPDF's own names.
PDFA = ("pdfa", "pdfa-1", "pdfa-2", "pdfa-3")


# Returns: The output type the task names ("output: pdfa"), else "pdf".
# Errors: ValueError for one that is not "pdf" or a PDF/A type.
def output_type(ctx) -> str:
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*output:\s*([a-z0-9-]+)\s*$", text, re.MULTILINE)
    kind = m.group(1) if m else "pdf"
    if kind != "pdf" and kind not in PDFA:
        raise ValueError(f"no output type {kind!r} (pdf, {', '.join(PDFA)})")
    return kind


class _Runner:

    def prepare(self, ctx):
        src = pdf(ctx)
        lang = language(ctx)
        inst = ctx.install_dir
        tess = inst / "tesseract"
        python = inst / "venv" / "bin" / "python"
        out = ctx.outputs_dir
        kind = output_type(ctx)
        # PDF/A only through its internal backend: no Ghostscript.
        pdfa = ["--pdfa-backend", "internal"] if kind in PDFA else []
        argv = [str(python), "-m", "ocrmypdf", "--language", lang, "--rotate-pages",
                "--deskew", "--output-type", kind, *pdfa, "--sidecar", str(out / SIDECAR),
                "--jobs", "2", str(src), str(out / OUTPUT)]
        libs = next((str(p.parent) for p in tess.glob("usr/lib/*/libtesseract.so*")), "")
        env = {"HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": str(ctx.entry.source_dir / "src"),
               # Its engine: the pinned Tesseract first on PATH, its libraries and its
               # language data the installation's.
               "PATH": f"{tess / 'usr' / 'bin'}:/usr/bin:/bin",
               "LD_LIBRARY_PATH": libs, "TESSDATA_PREFIX": str(tessdata(inst)),
               "OMP_THREAD_LIMIT": "1"}
        from harness.entries import install

        interpreter = install.interpreter_root(inst)
        ro = [inst, ctx.entry.source_dir, ctx.workspace,
              *((src,) if not src.is_relative_to(ctx.workspace) else ()),
              *((interpreter,) if interpreter else ())]
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(out, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        # Its own exit codes: 0 done, 6 the PDF already has text (nothing to do).
        if returncode == 6:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="The PDF already has text, so OCRmyPDF did nothing.")
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"OCRmyPDF exited with status {returncode}.")
        words = len((ctx.outputs_dir / SIDECAR).read_text(errors="replace").split())
        return Outcome(status="completed", outputs=outputs,
                       detail=f"OCRmyPDF made the PDF searchable: {words} words read.")


RUNNER = _Runner()
