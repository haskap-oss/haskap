# adapters/pdf_math_translate_adapter/runner.py
# Purpose: How Haskap starts PDFMathTranslate (pdf2zh, unmodified, run from its pinned source
#   on its pinned installation through its own command line) and reads how it ended. It
#   translates each PDF given (the ``documents`` folder, else the PDFs in its workspace,
#   which it only reads) keeping the layout, formulas and figures, and writes two PDFs for
#   each into its outputs folder's translated/ folder: <name>-mono.pdf (translated) and
#   <name>-dual.pdf (each original page followed by its translation), the manifest's two
#   pdf outputs. Its translator is its documented OpenAI service at Haskap's proxy with the
#   run's grant token (OPENAI_BASE_URL, OPENAI_API_KEY); its layout model and font are the
#   pinned data files of its installation (the manifest's install.data, fetched and checked
#   when it is installed, in assets/), given through its documented --onnx option and
#   NOTO_FONT_PATH setting, so nothing is downloaded. The languages come from the task
#   (language_pair).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The folder of its outputs folder it writes the translated PDFs to.
OUT = "translated"
# Where its pinned data files are in its installation (the manifest's install.data).
ASSETS = "assets"
# Its page-layout model there.
LAYOUT = "doclayout_yolo_docstructbench_imgsz1024.onnx"
# The fonts its own language table picks (pdf2zh/high_level.py, download_remote_fonts):
# Source Han Serif for Chinese, Japanese and Korean, Go Noto Kurrent for every other language.
FONTS = {"noto": "GoNotoKurrent-Regular.ttf", "CN": "SourceHanSerifCN-Regular.ttf",
         "TW": "SourceHanSerifTW-Regular.ttf", "JP": "SourceHanSerifJP-Regular.ttf",
         "KR": "SourceHanSerifKR-Regular.ttf"}
# Its language table, the same as pdf2zh's: target language code -> font.
_REGION = {"zh": "CN", "zh-cn": "CN", "zh-hans": "CN", "zh-tw": "TW", "zh-hant": "TW",
           "ja": "JP", "ko": "KR"}
# What it writes for each PDF <name>.pdf.
SUFFIXES = ("-mono.pdf", "-dual.pdf")
# Language names a task may use, by the code pdf2zh is given (its -li and -lo).
LANGUAGES = {
    "english": "en", "french": "fr", "german": "de", "spanish": "es", "italian": "it",
    "portuguese": "pt", "dutch": "nl", "polish": "pl", "russian": "ru",
    "ukrainian": "uk", "turkish": "tr", "arabic": "ar", "hindi": "hi", "vietnamese": "vi",
    "indonesian": "id", "thai": "th", "greek": "el", "swedish": "sv", "czech": "cs",
    "japanese": "ja", "korean": "ko", "simplified chinese": "zh",
    "traditional chinese": "zh-tw", "chinese": "zh",
}
_NAMES = "|".join(sorted(LANGUAGES, key=len, reverse=True))
_CODE = r"([a-z]{2,3}(?:-[a-z]{2,4})?)"
# "into French", "to Japanese"; or a code after a colon: "to: fr", "target: zh-tw".
_TARGET = (re.compile(rf"\b(?:into|to)\s+({_NAMES})\b", re.IGNORECASE),
           re.compile(rf"\b(?:into|to|target|lang-out)\s*:\s*{_CODE}\b", re.IGNORECASE))
_SOURCE = (re.compile(rf"\bfrom\s+({_NAMES})\b", re.IGNORECASE),
           re.compile(rf"\b(?:from|source|lang-in)\s*:\s*{_CODE}\b", re.IGNORECASE))


# Returns: The language code the first of ``patterns`` finds in ``text``, or "".
def _find(patterns, text: str) -> str:
    for p in patterns:
        m = p.search(text)
        if m:
            word = m.group(1).lower()
            return LANGUAGES.get(" ".join(word.split()), word)
    return ""


# Returns: The file name of the font it writes ``lang_out`` with, as its own table picks it.
def font_for(lang_out: str) -> str:
    return FONTS[_REGION.get(lang_out.lower(), "noto")]


# Returns: Why the pinned data file ``name`` cannot be used from installation
#   ``install_dir`` ("" when it is there: the installation's marker says it was fetched and
#   checked against its sha256 when it was installed).
def asset_problem(install_dir: Path, name: str) -> str:
    path = Path(install_dir) / ASSETS / name
    if not path.is_file() or path.is_symlink():
        return (f"{name} is not in its installation (harness entries install "
                "pdf-math-translate fetches its pinned files)")
    return ""


# Returns: (source language, target language) the task names: the target as "into
#   <language>" or "to: <code>", the source as "from <language>" or "from: <code>"
#   (English when it names none).
# Errors: ValueError when it names no target language, or the same one twice.
def language_pair(text: str) -> tuple[str, str]:
    target = _find(_TARGET, text)
    if not target:
        raise ValueError("the task must name the language to translate into (\"into French\""
                         ", or a code: \"to: fr\")")
    source = _find(_SOURCE, text) or "en"
    if source == target:
        raise ValueError(f"the PDFs would be translated from {source} into {source}")
    return source, target


# Returns: The PDFs under ``folder`` it translates, sorted: not in a hidden folder or a
#   translated/ folder, and not one it wrote.
def pdfs_in(folder: Path) -> list[Path]:
    out = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if not p.is_file() or p.suffix.lower() != ".pdf" or rel.parts[0] == OUT \
                or any(part.startswith(".") for part in rel.parts) \
                or p.name.endswith(SUFFIXES):
            continue
        out.append(p)
    return out


# Returns: The PDFs to translate: the ``documents`` input's, else the workspace's.
# Errors: ValueError when that is not a folder, holds no PDF, or holds two PDFs of the same
#   name (their translations would be written to the same files).
def sources(ctx) -> list[Path]:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        raise ValueError(f"its PDFs must be a folder: {folder}")
    found = pdfs_in(folder)
    if not found:
        raise ValueError(f"{folder} holds no PDF to translate")
    stems = [p.stem for p in found]
    twice = sorted({s for s in stems if stems.count(s) > 1})
    if twice:
        raise ValueError("two PDFs have the same name, so their translations would "
                         f"overwrite each other: {', '.join(twice)}")
    return found


class _Runner:

    # Returns: The launch of its command line on the PDFs, in the task's languages, its
    #   PDFs and workspace read-only, writing only into its outputs folder.
    # Errors: ValueError without a task, a target language, PDFs, or its pinned layout model
    #   and font in its installation.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("PDFMathTranslate needs a task naming the language")
        source, target = language_pair(Path(task).read_text(encoding="utf-8"))
        pdfs = sources(ctx)
        font = font_for(target)
        for name in (LAYOUT, font):
            why = asset_problem(ctx.install_dir, name)
            if why:
                raise ValueError(why)
        here = ctx.install_dir / ASSETS
        out = ctx.outputs_dir / OUT
        out.mkdir(parents=True, exist_ok=True)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = (str(python), "-m", "pdf2zh.pdf2zh", *(str(p) for p in pdfs),
                "--lang-in", source, "--lang-out", target, "--service", f"openai:{bare}",
                "--output", str(out), "--onnx", str(here / LAYOUT),
                # A re-hosted plan answers one request at a time.
                "--thread", "1" if rehosted else "4")
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "PYTHONPATH": str(ctx.entry.source_dir),
            # Its documented setting for the font it writes the translation with.
            "NOTO_FONT_PATH": str(here / font),
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
            # Its OpenAI service at the proxy, with the grant token (never a key).
            **model_env.for_manifest(ctx, model=bare),
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, ctx.workspace,
              *((interpreter,) if interpreter else ())]
        given = ctx.inputs.get("documents")
        if given is not None:
            ro.append(Path(given))
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it exited 0 and wrote both PDFs (each a PDF) for every PDF it
    #   was given; failed otherwise, naming what is missing.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"PDFMathTranslate exited with status {returncode}.")
        try:
            pdfs = sources(ctx)
        except ValueError as exc:
            return Outcome(status="failed", outputs=outputs, problems=(str(exc),),
                           detail="PDFMathTranslate's PDFs could not be found again.")
        missing = []
        for p in pdfs:
            for suffix in SUFFIXES:
                made = ctx.outputs_dir / OUT / f"{p.stem}{suffix}"
                try:
                    ok = made.is_file() and not made.is_symlink() \
                        and made.read_bytes()[:5] == b"%PDF-"
                except OSError:
                    ok = False
                if not ok:
                    missing.append(f"{OUT}/{made.name}")
        if missing:
            return Outcome(status="failed", outputs=outputs,
                           problems=tuple(f"{m}: not written as a PDF" for m in missing),
                           detail="PDFMathTranslate did not write every translated PDF.")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"PDFMathTranslate translated {len(pdfs)} PDF(s) into "
                              f"{OUT}/ (a translated copy and a bilingual copy of each).")


RUNNER = _Runner()
