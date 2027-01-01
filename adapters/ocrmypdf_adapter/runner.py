# adapters/ocrmypdf_adapter/runner.py
# Purpose: How Haskap starts OCRmyPDF (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. Everything is set through its documented options:
#   the one PDF given (read-only), the language (English unless the task names another:
#   installed, or fetched once from the pinned tessdata_fast commit), pages rotated and
#   deskewed as it decides, its output as a plain PDF with a text layer (searchable.pdf), or
#   as PDF/A when the task asks ("output: pdfa", or pdfa-1, pdfa-2, pdfa-3, or auto, its own
#   best effort) through its own internal backend by default (pikepdf repairs the file,
#   declares PDF/A and validates the bytes written), or through the pinned Ghostscript when
#   the task's "ocrmypdf:" line names --pdfa-backend or a Ghostscript-only option; or no PDF
#   at all ("output: none", the text only); and the text as a sidecar file (text.txt). A PDF
#   that already has text is handled as the task's "mode:" line says (its --mode: force,
#   skip, redo, strip...); an image (JPEG, PNG, TIFF, HEIC...) is given as its input as it
#   takes one (made a PDF by img2pdf); "engine: rapidocr" (or none) picks its other OCR
#   engines (its --ocr-engine); and "ocrmypdf: <its options>" lines give any other of its
#   options (--pages, --clean, --clean-final, --optimize 3, --rasterizer ghostscript,
#   --oversample, --title, --tesseract-timeout...), each as it takes them; its input,
#   output, sidecar, plugins and model folder are the run's (refused). Its OCR engine is the
#   pinned Tesseract 5.5 (its program and libraries from the installation, its language data
#   the pinned tessdata_fast files) or RapidOCR (its bundled models, with the orientation and
#   language models fetched once); its pages are drawn by pypdfium2 (or Ghostscript); its
#   helper programs (unpaper, jbig2, pngquant, gs) are the installation's tools/, first on
#   its PATH after Tesseract.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import file_lock

OUTPUT, SIDECAR = "searchable.pdf", "text.txt"
# What it takes as its input: a PDF, or an image it makes a PDF of first (img2pdf's formats,
# and HEIC/HEIF photos through its heic extra, pillow-heif).
INPUTS = frozenset({".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".jp2", ".gif", ".bmp",
                    ".heic", ".heif"})
# Its processing modes for pages that already have text (its --mode).
MODES = ("default", "force", "force-ocr-no-links", "skip", "redo", "strip")
# Its options an "ocrmypdf:" line may not give: the run's input, output and sidecar, its
# plugins (Python code it would load), and RapidOCR's model folder (the run's, of pinned
# models).
REFUSED = frozenset({"--sidecar", "--plugin", "--version", "-h", "--help", "--output-type",
                     "--rapidocr-model-dir"})
# Its options that make PDF/A through Ghostscript (its builtin_plugins/ghostscript.py): one of
# them given, the run leaves its --pdfa-backend to it (its default, auto, uses Ghostscript
# when an option needs it or its internal backend cannot make the file PDF/A).
GHOSTSCRIPT_OPTIONS = ("--pdfa-backend", "--pdfa-image-compression", "--color-conversion-strategy",
                       "--ghostscript-jpeg-quality", "--ghostscript-jpeg-maxdpi")
# Its OCR engines a task's "engine:" line may pick (its --ocr-engine).
ENGINES = ("tesseract", "rapidocr", "none")
# The recognition model its RapidOCR engine reads a language with when its bundled
# multilingual one does not (rapidocr_ocr.py _OTHER_LANGUAGES): each an optional data set
# rapidocr-<its lang_type>.
RAPIDOCR_MODELS = {
    "kor": "korean", "rus": "eslav", "ukr": "eslav", "bel": "eslav", "bul": "cyrillic",
    "mkd": "cyrillic", "srp": "cyrillic", "kaz": "cyrillic", "kir": "cyrillic",
    "mon": "cyrillic", "tgk": "cyrillic", "tat": "cyrillic", "uzb_cyrl": "cyrillic",
    "ara": "arabic", "fas": "arabic", "urd": "arabic", "uig": "arabic", "hin": "devanagari",
    "mar": "devanagari", "nep": "devanagari", "san": "devanagari", "tha": "th", "ell": "el",
    "tam": "ta", "tel": "te", "kat": "ka"}


# Returns: The files to make searchable, with their paths in their folder: the pdf input (a
#   file, or a folder's PDFs, else its images), else the working copy's.
# Errors: ValueError when there is none.
def pdfs(ctx) -> list[tuple[Path, str]]:
    given = ctx.inputs.get("pdf")
    if given is not None and Path(given).is_file():
        if Path(given).suffix.lower() not in INPUTS:
            raise ValueError(f"{Path(given).name} is not a PDF or an image it reads")
        return [(Path(given), Path(given).name)]
    folder = Path(given) if given is not None else ctx.workspace
    found = sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
                   and p.suffix.lower() in INPUTS)
    found = [p for p in found if p.suffix.lower() == ".pdf"] or found
    if not found:
        raise ValueError("OCRmyPDF makes PDFs or images searchable; none was given")
    return [(p, p.relative_to(folder).as_posix()) for p in found]


# Returns: The one file to make searchable: the pdf input (a file, or a folder holding exactly
#   one PDF or image), else the one in the working copy.
# Errors: ValueError when there is none, or more than one.
def pdf(ctx) -> Path:
    given = ctx.inputs.get("pdf")
    if given is not None and Path(given).is_file():
        found = [Path(given)]
    else:
        folder = Path(given) if given is not None else ctx.workspace
        found = sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
                       and p.suffix.lower() in INPUTS)
        pdfs = [p for p in found if p.suffix.lower() == ".pdf"]
        found = pdfs or found
    if len(found) != 1:
        raise ValueError("OCRmyPDF makes one PDF or image searchable; "
                         + (f"{len(found)} were given" if found else "none was given"))
    if found[0].suffix.lower() not in INPUTS:
        raise ValueError(f"{found[0].name} is not a PDF or an image it reads")
    return found[0]


# Returns: (its mode from the task's "mode:" line, or "", its options from "ocrmypdf:" lines).
# Errors: ValueError for a mode it does not have, or a refused or unreadable option line.
def task_options(ctx) -> tuple[str, list[str]]:
    import shlex

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*mode:\s*([a-z-]+)\s*$", text, re.MULTILINE)
    mode = m.group(1) if m else ""
    if mode and mode not in MODES:
        raise ValueError(f"no mode {mode!r} ({', '.join(MODES)})")
    options: list[str] = []
    for line in re.finditer(r"^\s*ocrmypdf:\s*(.+?)\s*$", text, re.MULTILINE):
        try:
            args = shlex.split(line.group(1))
        except ValueError as exc:
            raise ValueError(f"the task's ocrmypdf: line cannot be read: {exc}") from None
        for a in args:
            if a.split("=", 1)[0] in REFUSED:
                raise ValueError(f"the task's ocrmypdf: line gives {a.split('=', 1)[0]}, which "
                                 "Haskap sets for the run")
        options += args
    return mode, options


# OCRmyPDF options that name a file of the working copy (a word list, a pattern list).
FILE_OPTIONS = ("--user-words", "--user-patterns")


# Returns: ``options`` with each FILE_OPTIONS value resolved to its absolute path in the working
#   copy, so OCRmyPDF (which runs from the scratch) finds a file given by a relative name; in
#   either "--opt value" or "--opt=value" form. The working copy is already read-only to the run.
# Errors: ValueError for such a file outside the working copy.
def resolve_files(options: list[str], workspace: Path) -> list[str]:
    ws = workspace.resolve()

    def abs_in(value: str) -> str:
        p = (ws / value).resolve() if not Path(value).is_absolute() else Path(value)
        if not p.is_relative_to(ws):
            raise ValueError(f"an ocrmypdf: {FILE_OPTIONS} file must be in the working copy")
        return str(p)

    out = list(options)
    i = 0
    while i < len(out):
        key, eq, value = out[i].partition("=")
        if key in FILE_OPTIONS and eq:
            out[i] = f"{key}={abs_in(value)}"
        elif out[i] in FILE_OPTIONS and i + 1 < len(out):
            out[i + 1] = abs_in(out[i + 1])
            i += 1
        i += 1
    return out


# Returns: The folder of Tesseract's data in the installation ``inst``: its package's own
#   (its configs), with the pinned language data put there.
def tessdata(inst: Path) -> Path:
    return inst / "tesseract" / "usr" / "share" / "tesseract-ocr" / "5" / "tessdata"


# Returns: The name of the optional data set (install.optional_data) holding Tesseract's data
#   for language ``code`` ("afr": tessdata-afr; "script/Latin": tessdata-script-Latin).
def language_set(code: str) -> str:
    return "tessdata-" + code.replace("/", "-")


# Returns: The text of the task, or "".
def _task(ctx) -> str:
    task = ctx.inputs.get("task")
    return Path(task).read_text(encoding="utf-8") if task is not None else ""


# Returns: The language the task names ("language: deu", "deu+eng", "script/Latin"), else
#   "eng"; for Tesseract, only one whose data is installed or is an optional data set of the
#   entry (fetched by language_data); RapidOCR's languages are its own to check.
# Errors: ValueError for a language Tesseract has no data for.
def language(ctx, engine: str = "tesseract") -> str:
    m = re.search(r"^\s*language:\s*([A-Za-z_/+]+)\s*$", _task(ctx), re.MULTILINE)
    lang = m.group(1) if m else "eng"
    if engine != "tesseract":
        return lang
    data = tessdata(ctx.install_dir)
    held = {p.relative_to(data).with_suffix("").as_posix() for p in data.rglob("*.traineddata")}
    entry = getattr(ctx, "entry", None)
    sets = set(getattr(getattr(getattr(entry, "manifest", None), "install", None),
                       "optional_data", None) or {})
    more = [n for n in sets if n.startswith("tessdata-")]
    if any(part not in held and language_set(part) not in sets for part in lang.split("+")):
        raise ValueError(f"no language data for {lang!r} is installed"
                         + (" or can be fetched" if more else "")
                         + f" (installed: {', '.join(sorted(held - {'osd'}))}"
                         + (f"; {len(more)} more fetched on request)" if more else ")"))
    return lang


# Returns: (the tessdata folder Tesseract is given, the optional data folders it reads): the
#   installation's own when it holds every part of ``lang``; else a folder in the run's
#   scratch of links to the installation's data and configs and to each other language's
#   file, its optional data set fetched into Haskap's data store the first time.
def language_data(ctx, lang: str) -> tuple[Path, list[Path]]:
    from harness.entries import install

    data = tessdata(ctx.install_dir)
    missing = [part for part in dict.fromkeys(lang.split("+"))
               if not (data / f"{part}.traineddata").is_file()]
    if not missing:
        return data, []
    farm = ctx.scratch / "tessdata"
    farm.mkdir(parents=True, exist_ok=True)
    for item in data.iterdir():
        _link(farm / item.name, item)
    folders = []
    for part in missing:
        name = language_set(part)
        folder = install.optional_ready(ctx.entry, name) or install.fetch_optional(ctx.entry,
                                                                                    name)
        _link(farm / f"{part}.traineddata", folder / f"{part}.traineddata")
        folders.append(folder)
    return farm, folders


# Returns: (the model folder its RapidOCR engine is given, the optional data folders it
#   reads): a folder in the run's scratch of links to the models the rapidocr wheel bundles
#   (its detection, multilingual recognition and line classifier), the page orientation
#   model, and the recognition model lang needs when the bundled one does not read it (the
#   general Cyrillic one over the East Slavic one when both are named, as its plugin
#   chooses), each fetched into Haskap's data store the first time.
def rapidocr_models(ctx, lang: str) -> tuple[Path, list[Path]]:
    from harness.entries import install

    farm = ctx.scratch / "rapidocr-models"
    farm.mkdir(parents=True, exist_ok=True)
    bundled = [m for site in install.venv_site_packages(ctx.install_dir / "venv")
               for m in site.glob("rapidocr/models/*.onnx")]
    for model in bundled:
        _link(farm / model.name, model)
    kinds = {RAPIDOCR_MODELS[p] for p in lang.split("+") if p in RAPIDOCR_MODELS}
    if {"eslav", "cyrillic"} <= kinds:
        kinds.discard("eslav")
    folders = []
    for name in ("rapidocr-orientation", *(f"rapidocr-{k}" for k in sorted(kinds))):
        folder = install.optional_ready(ctx.entry, name) or install.fetch_optional(ctx.entry,
                                                                                    name)
        for model in folder.glob("*.onnx"):
            _link(farm / model.name, model)
        folders.append(folder)
    return farm, folders


# Makes ``link`` a symbolic link to ``target`` (replacing one already there). On Windows, where a
# symbolic link needs an administrator or Developer Mode, a folder is a junction to it and a file
# a copy of it (never a hard link: the access list the jail is given on the run's scratch folder
# would then be the installation's file's too).
def _link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import shutil

        if link.is_dir() and not link.is_junction():
            file_lock.rmtree(link)
        elif link.is_junction():
            link.rmdir()
        elif link.exists():
            link.unlink()
        if target.is_dir():
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            shutil.copyfile(target, link)
        return
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(target)


# Returns: The OCR engine the task picks: the one an "ocrmypdf:" line gives as --ocr-engine,
#   else its "engine:" line's, else "tesseract" (its default, auto, is Tesseract).
# Errors: ValueError for an engine it does not have.
def engine(ctx, options: list[str]) -> str:
    m = re.search(r"^\s*engine:\s*([a-z]+)\s*$", _task(ctx), re.MULTILINE)
    picked = m.group(1) if m else ""
    for i, a in enumerate(options):
        if a == "--ocr-engine" and i + 1 < len(options):
            picked = options[i + 1]
        elif a.startswith("--ocr-engine="):
            picked = a.split("=", 1)[1]
    picked = "tesseract" if picked in ("", "auto") else picked
    if picked not in ENGINES:
        raise ValueError(f"no OCR engine {picked!r} ({', '.join(ENGINES)})")
    return picked


# The PDF/A output types the task may ask for ("output: pdfa-2"), OCRmyPDF's own names, and
# its others: auto (PDF/A when it can make one, else a plain PDF) and none (the text only).
PDFA = ("pdfa", "pdfa-1", "pdfa-2", "pdfa-3")
OUTPUT_TYPES = ("pdf", *PDFA, "auto", "none")
# Its output file when it makes no PDF ("none"): the null device, or on Windows "-" (stdout, to
# which "none" writes nothing), as its own message says: there its report compares the output
# file's name, a string, with Path(os.devnull), which never match, so it checks NUL as a PDF
# and says the generated PDF is invalid (_pipelines/_common.py report_output_pdf).
NO_PDF = "-" if sys.platform == "win32" else os.devnull


# Returns: The output type the task names ("output: pdfa"), else "pdf".
# Errors: ValueError for one it does not have.
def output_type(ctx) -> str:
    m = re.search(r"^\s*output:\s*([a-z0-9-]+)\s*$", _task(ctx), re.MULTILINE)
    kind = m.group(1) if m else "pdf"
    if kind not in OUTPUT_TYPES:
        raise ValueError(f"no output type {kind!r} ({', '.join(OUTPUT_TYPES)})")
    return kind


# Returns: The folder, in the run's scratch, of what Ubuntu's Ghostscript packages find in
#   /var/lib/ghostscript (made there by their maintainer scripts, which are never run), made
#   for the installation's tools/: CMap/, a copy of each of poppler-data's CMaps by its name;
#   Fontmap, the URW fonts' entries (their fontmap.d file, at their paths in tools/); cidfmap,
#   poppler-data's CJK font entries (its cidfmap.d files). None when it has no Ghostscript.
def ghostscript_files(scratch: Path, tools: Path) -> Path | None:
    if next(tools.glob("usr/share/ghostscript/*/Resource/Init"), None) is None:
        return None
    here = scratch / "ghostscript"
    here.mkdir(parents=True, exist_ok=True)
    # (Copied, a few megabytes, not linked: the run's folders are brought back from a machine
    # with no link to an absolute path in them.)
    import shutil

    (here / "CMap").mkdir(exist_ok=True)
    for cmap in sorted((tools / "usr" / "share" / "poppler" / "cMap").rglob("*")):
        if cmap.is_file() and not (here / "CMap" / cmap.name).exists():
            shutil.copyfile(cmap, here / "CMap" / cmap.name)
    etc = tools / "etc" / "ghostscript"
    fonts = "".join(f.read_text(encoding="utf-8", errors="replace")
                    for f in sorted((etc / "fontmap.d").glob("*.conf")))
    (here / "Fontmap").write_text(fonts.replace("(/usr/share/fonts/",
                                                f"({tools / 'usr' / 'share' / 'fonts'}/"),
                                  encoding="utf-8")
    (here / "cidfmap").write_text("".join(
        f.read_text(encoding="utf-8", errors="replace")
        for f in sorted((etc / "cidfmap.d").glob("*.conf"))), encoding="utf-8")
    return here


# Returns: The environment that makes the installation's Ghostscript (tools/: Ubuntu's
#   package, built to look in /usr/share/ghostscript and /var/lib/ghostscript) find its own
#   initialization files, resources, fonts and ICC profiles: GS_LIB, its search path in
#   Ubuntu's order (with ``files``, ghostscript_files, where /var/lib/ghostscript would be),
#   and GS_OPTIONS, the resource and profile folders it is started with. Where it is
#   conda-forge's (tools/bin/gs, on x86-64 Linux), whose resources and fonts are in the program,
#   only GS_FONTPATH: the system's fonts, which it looks through for a font a PDF names but does
#   not carry. {} when the installation has none.
def ghostscript_env(tools: Path, files: Path | None) -> dict[str, str]:
    init = next(tools.glob("usr/share/ghostscript/*/Resource/Init"), None)
    if init is None:
        return {"GS_FONTPATH": "/usr/share/fonts"} if (tools / "bin" / "gs").is_file() else {}
    home = init.parent.parent
    path = (init, home / "lib", home / "Resource" / "Font", *((files,) if files else ()),
            tools / "usr" / "share" / "fonts")
    return {"GS_LIB": os.pathsep.join(str(p) for p in path),
            "GS_OPTIONS": f"-sGenericResourceDir={home / 'Resource'}/ "
                          f"-sICCProfilesDir={home / 'iccprofiles'}/"}


SHIM = Path(__file__).resolve().parent / "shim"


# Returns: Windows' own program folder (%SYSTEMROOT%\System32), for PATH there.
def _system32() -> list[str]:
    root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or ""
    return [os.path.join(root, "System32")] if root else []


class _Runner:

    def prepare(self, ctx):
        files = pdfs(ctx)
        src = files[0][0]
        inst = ctx.install_dir
        tess, tools = inst / "tesseract", inst / "tools"
        from harness.entries import install

        python = install.venv_python(inst / "venv")
        out = ctx.outputs_dir
        kind = output_type(ctx)
        mode, options = task_options(ctx)
        # A word or pattern list named by a relative path is in the working copy; make it
        # absolute so OCRmyPDF finds it from the scratch it runs in.
        options = resolve_files(options, ctx.workspace)
        ocr = engine(ctx, options)
        lang = language(ctx, ocr)
        data, fetched = language_data(ctx, lang) if ocr == "tesseract" else (tessdata(inst), [])
        picks = [] if any(a.split("=", 1)[0] == "--ocr-engine" for a in options) \
            or ocr == "tesseract" else ["--ocr-engine", ocr]
        if ocr == "rapidocr":
            models, fetched = rapidocr_models(ctx, lang)
            picks += ["--rapidocr-model-dir", str(models)]
        # PDF/A through its internal backend, unless the task names Ghostscript's options.
        pdfa = ["--pdfa-backend", "internal"] if (kind in PDFA or kind == "auto") and not any(
            a.split("=", 1)[0] in GHOSTSCRIPT_OPTIONS for a in options) else []
        # Pages rotated and deskewed to read them better, unless the task's mode cannot (strip
        # removes the text layer without rasterizing, so OCRmyPDF refuses them: _validation.py
        # check_options_strip) or the task sets its own rotation or deskew.
        straighten = [] if mode == "strip" or any(
            a.split("=", 1)[0] in ("--rotate-pages", "--deskew") for a in options)             else ["--rotate-pages", "--deskew"]
        # (Its own plugin of Haskap's first: it only prints what OCRmyPDF is at, for its graph.)
        common = ["--plugin", str(SHIM / "haskap_ocr_says.py"), "--language", lang,
                  *straighten, "--output-type", kind,
                  *pdfa, "--jobs", "2", *(("--mode", mode) if mode else ()), *picks, *options]
        target = NO_PDF if kind == "none" else str(out / OUTPUT)
        if len(files) == 1:
            argv = [str(python), "-m", "ocrmypdf", *common, "--sidecar", str(out / SIDECAR),
                    str(src), target]
        else:
            # Several: its command line once for each (it takes one input), by the shim.
            import json

            plan = ctx.scratch / "ocr-plan.json"
            plan.write_text(json.dumps({"python": str(python), "options": common,
                                        "out": str(out), "pdf": kind != "none",
                                        "files": [[str(p), rel] for p, rel in files]}),
                            encoding="utf-8")
            argv = [str(python), str(SHIM / "haskap_ocr_each.py"), str(plan)]
        libs = ":".join(dict.fromkeys(
            str(p.parent) for root in (tess, tools) for p in root.glob("usr/lib/*/lib*.so*")))
        if sys.platform == "win32":
            # The Tesseract project's Windows build (its DLLs beside tesseract.exe, in the
            # folder its tessdata is in), Artifex's Ghostscript (gswin64c, its DLL beside
            # it) and MSYS2's unpaper, jbig2 and pngquant (their DLLs beside them: unpaper's
            # FFmpeg and what it loads too), then Windows' own programs; no library path.
            path = os.pathsep.join([str(tessdata(inst).parent), str(tools / "gs" / "bin"),
                                    str(tools / "msys2"), *_system32()])
        elif (tools / "bin").is_dir():
            # x86-64: conda-forge's programs and the unpaper built here, each finding its
            # libraries beside it (tools/lib), so no library path.
            path = f"{tools / 'bin'}:/usr/bin:/bin"
        else:
            path = f"{tess / 'usr' / 'bin'}:{tools / 'usr' / 'bin'}:/usr/bin:/bin"
        env = {"HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": str(ctx.entry.source_dir / "src"),
               # Its engine and helper programs: the pinned Tesseract first on PATH, then the
               # pinned unpaper, jbig2, pngquant and gs; their libraries and Tesseract's
               # language data the installation's.
               "PATH": path, **({"LD_LIBRARY_PATH": libs} if libs and sys.platform != "win32" else {}),
               "TESSDATA_PREFIX": str(data),
               "OMP_THREAD_LIMIT": "1",
               **ghostscript_env(tools, ghostscript_files(ctx.scratch, tools))}
        interpreter = install.interpreter_root(inst)
        ro = [inst, ctx.entry.source_dir, ctx.workspace, SHIM, *fetched,
              *dict.fromkeys(p.parent for p, _r in files if not p.is_relative_to(ctx.workspace)),
              *((interpreter,) if interpreter else ())]
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(out, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        # Its own exit codes: 0 done, 6 the PDF already has text (nothing to do).
        if returncode == 6:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="The PDF already has text, so OCRmyPDF did nothing (a "
                                  "\"mode: skip\", \"mode: redo\" or \"mode: force\" line "
                                  "says what to do with it).")
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"OCRmyPDF exited with status {returncode}.")
        summary = ctx.outputs_dir / "ocr.json"
        if summary.is_file():
            import json

            rows = json.loads(summary.read_text(encoding="utf-8")).get("files") or []
            done = [r for r in rows if r.get("status") == "done"]
            return Outcome(status="completed", outputs=outputs, detail=(
                f"OCRmyPDF made {len(done)} of {len(rows)} files searchable: "
                f"{sum(int(r.get('words') or 0) for r in done)} words read."))
        text = ctx.outputs_dir / SIDECAR
        if not (ctx.outputs_dir / OUTPUT).is_file():
            if text.is_file() and output_type(ctx) == "none":
                words = len(text.read_text(encoding="utf-8", errors="replace").split())
                return Outcome(status="completed", outputs=outputs,
                               detail=f"OCRmyPDF read the text: {words} words.")
            return Outcome(status="failed", outputs=outputs,
                           problems=(f"{OUTPUT}: not produced",),
                           detail="OCRmyPDF wrote no searchable PDF.")
        words = len(text.read_text(encoding="utf-8", errors="replace").split())
        return Outcome(status="completed", outputs=outputs,
                       detail=f"OCRmyPDF made the PDF searchable: {words} words read.")


RUNNER = _Runner()
