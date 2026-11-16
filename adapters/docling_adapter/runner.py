# adapters/docling_adapter/runner.py
# Purpose: How Haskap starts Docling (unmodified, built from its pinned source into its
#   pinned installation, driven through its documented Python API by
#   shim/haskap_docling_convert.py) and reads how it ended. It calls no hosted model and is
#   given no grant token: PDFs go through its standard pipeline with its own small task
#   models (layout, TableFormer) from its installation's pinned models folder (its documented
#   DOCLING_ARTIFACTS_PATH) and the installation's command-line Tesseract for OCR (its
#   program and libraries first on PATH and LD_LIBRARY_PATH, its language data the pinned
#   tessdata_fast files), every other format through its declarative backends; the Hugging
#   Face hub is offline, so nothing is ever downloaded. The OCR language is the task's
#   ("language: deu"), else English.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SUMMARY = "conversion.json"
# The extensions it converts (Docling's own, for the formats the shim allows).
EXTENSIONS = frozenset({
    "pdf", "docx", "dotx", "docm", "dotm", "pptx", "potx", "ppsx", "pptm", "potm", "ppsm",
    "xlsx", "xlsm", "xltx", "xltm", "html", "htm", "xhtml", "md", "markdown", "txt", "text",
    "qmd", "rmd", "csv", "adoc", "asciidoc", "asc"})
# The shim's exit codes: 0 all converted, 2 some, 3 none.
SOME, NONE = 2, 3


# Returns: The folder of Tesseract's data in the installation ``inst``.
def tessdata(inst: Path) -> Path:
    return inst / "tesseract" / "usr" / "share" / "tesseract-ocr" / "5" / "tessdata"


# Returns: The OCR language the task names ("language: deu" or "deu+eng"), else "eng"; only
#   one the installation holds data for.
# Errors: ValueError for one it does not hold.
def language(ctx) -> str:
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*language:\s*([a-z_+]+)\s*$", text, re.MULTILINE)
    lang = m.group(1) if m else "eng"
    held = {p.stem for p in tessdata(ctx.install_dir).glob("*.traineddata")}
    if any(part not in held for part in lang.split("+")):
        raise ValueError(f"no OCR language data for {lang!r} is installed "
                         f"(installed: {', '.join(sorted(held - {'osd'}))})")
    return lang


# Returns: The paths of the documents under ``folder`` it converts, relative, sorted.
def documents_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                  if p.is_file() and not p.is_symlink()
                  and p.suffix.lower().lstrip(".") in EXTENSIONS)


# Returns: The folder of documents: the ``documents`` input, else the workspace.
# Errors: ValueError when it is not a folder or holds no document it reads.
def documents_dir(ctx) -> Path:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        raise ValueError(f"its documents must be a folder: {folder}")
    if not documents_in(folder):
        raise ValueError(f"{folder} holds no document it can read (PDF, Word, PowerPoint, "
                         "Excel, HTML, Markdown, text, CSV, AsciiDoc)")
    return folder


# Returns: The summary the shim wrote among ``outputs``, or None when there is none usable.
def _summary(outputs) -> dict | None:
    found = [o for o in outputs if o.path.name == SUMMARY]
    try:
        data = json.loads(found[0].path.read_text(encoding="utf-8")) if found else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("results"), list) else None


class _Runner:

    # Returns: The launch of the convert program over the documents folder.
    # Errors: ValueError without documents it can read.
    def prepare(self, ctx):
        docs = documents_dir(ctx)
        lang = language(ctx)
        inst = ctx.install_dir
        python = inst / "venv" / "bin" / "python"
        tess = inst / "tesseract"
        libs = next((str(p.parent) for p in tess.glob("usr/lib/*/libtesseract.so*")), "")
        cache = ctx.scratch / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        argv = (str(python), "-m", "haskap_docling_convert", "--documents", str(docs),
                "--out", str(ctx.outputs_dir))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1",
            # Its OCR engine: the pinned Tesseract first on PATH, its libraries and its
            # language data the installation's.
            "PATH": f"{tess / 'usr' / 'bin'}:/usr/bin:/bin", "LD_LIBRARY_PATH": libs,
            "TESSDATA_PREFIX": str(tessdata(inst)), "OMP_THREAD_LIMIT": "1",
            "HASKAP_DOCLING_OCR_LANG": lang,
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(HERE / "shim"), "XDG_CACHE_HOME": str(cache),
            # Its documented model folder: its pinned layout and table models; any other
            # model would fail to load, never be fetched.
            "DOCLING_ARTIFACTS_PATH": str(inst / "models"),
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, HERE / "shim", ctx.workspace,
              *((interpreter,) if interpreter else ())]
        if docs != ctx.workspace:
            ro.append(docs)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when every document was converted (or some, the rest named as
    #   problems) and its summary says so; failed when none could be, or it exited
    #   otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        summary = _summary(outputs)
        if returncode not in (0, SOME) or summary is None:
            why = ("Docling could not convert any of the documents" if returncode == NONE
                   else f"Docling exited with status {returncode}")
            return Outcome(status="failed", outputs=outputs,
                           problems=problems or ((f"{SUMMARY}: not usable",)
                                                 if summary is None else ()),
                           detail=why + ".")
        failed = tuple(f"{r.get('document')}: not converted"
                       + (f" ({'; '.join(r.get('errors') or [])})" if r.get("errors") else "")
                       for r in summary["results"] if not r.get("outputs"))
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems + failed,
                           detail="Docling ran but its outputs are not usable.")
        n, total = summary.get("converted", 0), summary.get("documents", 0)
        return Outcome(status="completed", outputs=outputs, problems=failed,
                       detail=f"Docling converted {n} of {total} documents to Markdown and "
                       "JSON.")


RUNNER = _Runner()
