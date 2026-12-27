# adapters/pdf_math_translate_adapter/runner.py
# Purpose: How Haskap starts PDFMathTranslate (pdf2zh, unmodified, run from its pinned source
#   on its pinned installation through its own command line) and reads how it ended. It
#   translates each PDF given (the ``documents`` folder, else the PDFs in its workspace,
#   which it only reads) keeping the layout, formulas and figures, and writes two PDFs for
#   each into its outputs folder's translated/ folder: <name>-mono.pdf (translated) and
#   <name>-dual.pdf (each original page followed by its translation), the manifest's two
#   pdf outputs. Its translator is its documented OpenAI service at Haskap's proxy with the
#   run's grant token (OPENAI_BASE_URL, OPENAI_API_KEY), or the one a task's service: line
#   picks (Google, Bing, DeepL, Azure, Tencent, Azure OpenAI, SiliconFlow, ModelScope, Qwen-MT;
#   the person's own DeepLX, AnythingLLM or Dify; Argos Translate offline, with its pinned
#   package for the pair, fetched the first time a run asks for it); its layout model and
#   font are the pinned data files of its installation (the manifest's install.data, fetched
#   and checked when it is installed, in assets/), given through its documented --onnx option
#   and NOTO_FONT_PATH setting, so nothing is downloaded. The languages come from the task
#   (language_pair).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import os
import re
import shutil
import sys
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
# Its own page (the app entry point: `pdf2zh -i`, Gradio) and its port, on loopback in its jail.
APP = "app"
APP_PORT = 7860
# Its HTTP API (the api entry point: `pdf2zh --flask` and `pdf2zh --celery worker`, its backend
# extra, docs/APIS.md), on the port its Flask app is served on, run by shim/haskap_pdf2zh_api.py
# with Celery's own file-system transport and result backend in the run's scratch (its
# CELERY_BROKER and CELERY_RESULT settings) in place of the Redis server its default names.
API = "api"
API_PORT = 11008
API_SHIM = HERE / "shim" / "haskap_pdf2zh_api.py"
# Its own command line, which says each of its steps as it begins.
STEPS_SHIM = HERE / "shim" / "haskap_pdf2zh_steps.py"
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


# Its translators a task's "service:" line may pick beside the run's model: Google's and Bing's
# free web translators (their hosts in its manifest), the services and servers on the person's
# accounts (ACCOUNT_SERVICES), Alibaba's Qwen-MT on their Qwen connection through Haskap's proxy
# (the manifest's qwen tool route), and Argos Translate offline (its pinned packages, one per
# language pair).
SERVICES = ("google", "bing", "deepl", "azure", "tencent", "deeplx", "anythingllm", "dify",
            "azure-openai", "silicon", "modelscope", "qwen-mt", "argos")
# Its translators that are the OpenAI one at another address, whose request is the run's
# model's own: what to choose as the run's model for each.
MODEL_SERVICES = {
    "openai": "an OpenAI model", "gemini": "a Gemini model", "zhipu": "a GLM model",
    "deepseek": "a DeepSeek model (on OpenRouter)", "grok": "a Grok model (on OpenRouter)",
    "groq": "that model on OpenRouter or a local model",
    "ollama": "your local model", "xinference": "your local model",
    "openailiked": "your local model (Settings, Models: any OpenAI-compatible server)"}
# Its Argos Translate translator: its pinned package index's folder in the installation's
# assets/ (install.data), its packages' optional data sets (install.optional_data, one per
# language pair: "argos-<from>_<to>"), and the folder of Haskap's argotranslate module (put on
# PYTHONPATH: its Argos translator imports argostranslate by a misspelled name, shim/argos).
ARGOS_INDEX = "argos"
ARGOS_SET = "argos-"
ARGOS_SHIM = HERE / "shim" / "argos"
# An app task's line naming the Argos pairs to have ready on its page ("argos: en-de, de-en").
_ARGOS_PAIRS = re.compile(r"^\s*argos\s*:\s*(.+?)\s*$", re.MULTILINE | re.IGNORECASE)
# The translators on the person's own accounts: the account each needs (its fields are the
# variables pdf2zh reads), and what to say when it is not connected.
ACCOUNT_SERVICES = {"deepl": ("DEEPL_AUTH_KEY", "DeepL"),
                    "azure": ("AZURE_API_KEY", "Azure AI Translator"),
                    "tencent": ("TENCENTCLOUD_SECRET_KEY", "Tencent Machine Translation"),
                    "deeplx": ("DEEPLX_URL", "DeepLX"),
                    "anythingllm": ("ANYTHINGLLM_API_KEY", "AnythingLLM"),
                    "dify": ("DIFY_API_KEY", "Dify"),
                    "azure-openai": ("AZURE_OPENAI_API_KEY", "Azure OpenAI"),
                    "silicon": ("SILICONFLOW_API_KEY", "SiliconFlow"),
                    "modelscope": ("MODELSCOPE_API_KEY", "ModelScope")}
# The variables pdf2zh reads for each: {its name: the account's}.
SERVICE_ENV = {
    "deepl": {"DEEPL_AUTH_KEY": "DEEPL_AUTH_KEY"},
    "azure": {"AZURE_API_KEY": "AZURE_API_KEY", "AZURE_ENDPOINT": "AZURE_ENDPOINT"},
    "tencent": {"TENCENTCLOUD_SECRET_ID": "TENCENTCLOUD_SECRET_ID",
                "TENCENTCLOUD_SECRET_KEY": "TENCENTCLOUD_SECRET_KEY"},
    "deeplx": {"DEEPLX_ENDPOINT": "DEEPLX_URL", "DEEPLX_ACCESS_TOKEN": "DEEPLX_ACCESS_TOKEN"},
    "anythingllm": {"AnythingLLM_URL": "ANYTHINGLLM_URL",
                    "AnythingLLM_APIKEY": "ANYTHINGLLM_API_KEY"},
    "dify": {"DIFY_API_URL": "DIFY_API_URL", "DIFY_API_KEY": "DIFY_API_KEY"},
    "azure-openai": {n: n for n in ("AZURE_OPENAI_BASE_URL", "AZURE_OPENAI_API_KEY",
                                    "AZURE_OPENAI_MODEL", "AZURE_OPENAI_API_VERSION")},
    "silicon": {"SILICON_API_KEY": "SILICONFLOW_API_KEY"},
    "modelscope": {"MODELSCOPE_API_KEY": "MODELSCOPE_API_KEY"}}
# The account services that take a model of theirs ("service: silicon:<model>").
WITH_MODEL = ("azure-openai", "silicon", "modelscope", "qwen-mt")
# Its options a "pdf2zh:" line may not give: its service, output, model, languages and servers.
REFUSED = ("-s", "--service", "-o", "--output", "--onnx", "-li", "--lang-in", "-lo",
           "--lang-out", "-i", "--interactive", "--share", "--flask", "--celery", "--mcp",
           "--sse", "--authorized", "--config", "--serverport", "-t", "--thread")


# Returns: (its service for ``bare``, the task's options for it) from the task's lines.
# Errors: ValueError for a service it does not offer here, or a refused option.
def task_service(ctx, text: str, bare: str) -> tuple[str, list[str]]:
    m = re.search(r"^\s*service:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
    given = m.group(1) if m else ""
    name, colon, model = given.partition(":")
    service = name.lower()
    if service in MODEL_SERVICES:
        raise ValueError(f"its {service} translator asks a model as its OpenAI one does: leave "
                         f"the service: line out and choose {MODEL_SERVICES[service]} as this "
                         "run's model")
    if service and service not in SERVICES:
        raise ValueError(f"its translators here are the run's model or {', '.join(SERVICES)}")
    if colon and (service not in WITH_MODEL or not re.fullmatch(r"[\w./:-]{1,120}", model)):
        raise ValueError(f"its {service} translator takes no model {model!r}")
    if colon:
        service = f"{service}:{model}"
    from adapters._shared import scanner

    options = scanner.task_options(ctx, "pdf2zh", REFUSED)
    return (service or f"openai:{bare}"), options


# Returns: ``options`` with a "--prompt <file>" (or "--prompt=<file>") value resolved to its
#   absolute path in the working copy, so pdf2zh reads it though its working directory is the
#   scratch, not the working copy. The working copy is already read-only to the run.
# Errors: ValueError for a prompt file outside the working copy.
def resolve_prompt(options: list[str], workspace: Path) -> list[str]:
    ws = workspace.resolve()
    out = list(options)
    for i, opt in enumerate(out):
        value, joined = None, opt.startswith("--prompt=")
        if joined:
            value = opt[len("--prompt="):]
        elif opt == "--prompt" and i + 1 < len(out):
            value = out[i + 1]
        if not value:
            continue
        resolved = (ws / value).resolve() if not Path(value).is_absolute() else Path(value)
        if not resolved.is_relative_to(ws):
            raise ValueError("a pdf2zh: --prompt file must be in the working copy")
        if joined:
            out[i] = f"--prompt={resolved}"
        else:
            out[i + 1] = str(resolved)
    return out


# Returns: The folder of the pinned Argos Translate package for ``source`` -> ``target``
#   (its optional data set: the .argosmodel and its source language's MiniSBD model), fetched
#   into Haskap's data store the first time a run asks for it.
# Errors: ValueError when Argos's pinned index has no package for that pair (the pairs it has
#   from ``source`` named); InstallError when it cannot be fetched or is not the pinned file.
def argos_set(ctx, source: str, target: str) -> Path:
    from harness.entries import install

    sets = ctx.entry.manifest.install.optional_data
    name = f"{ARGOS_SET}{source}_{target}"
    if name not in sets:
        pairs = sorted(n[len(ARGOS_SET):].replace("_", " to ") for n in sets
                       if n.startswith(f"{ARGOS_SET}{source}_"))
        raise ValueError(f"Argos Translate has no package from {source} to {target} (its "
                         "language codes: zh is Simplified Chinese, zt Traditional, pb "
                         "Brazilian Portuguese); from " + source + ": "
                         + (", ".join(pairs) or "none"))
    return install.optional_ready(ctx.entry, name) or install.fetch_optional(ctx.entry, name)


# Returns: Every Argos package of the installation already in Haskap's data store, by folder.
def argos_ready(ctx) -> list[Path]:
    from harness.entries import install

    return [p for p in (install.optional_ready(ctx.entry, n)
                        for n in ctx.entry.manifest.install.optional_data
                        if n.startswith(ARGOS_SET)) if p is not None]


# Returns: The file:// address of folder ``path`` as Celery's file-system result backend reads
#   it (all after "file://" is its path: on Windows file://C:/..., not file:///C:/...).
def _file_url(path: Path) -> str:
    return "file://" + path.as_posix() if sys.platform == "win32" else path.as_uri()


# Lays pinned file ``target`` at ``link``, read-only: a link to it; on Windows, where a link
#   needs the person's Developer Mode, a copy (made once; one of another size is made again).
def place(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        if not (link.is_file() and link.stat().st_size == target.stat().st_size):
            shutil.copyfile(target, link)
    elif not link.exists() and not link.is_symlink():
        link.symlink_to(target)


# Returns: argostranslate's variables for a run whose Argos packages are ``folders``, with
#   each laid where argostranslate looks before it downloads one: the .argosmodel in its
#   downloads cache (``cache``/argos-translate/downloads/, by the name it gives it), the
#   MiniSBD model in its data folder's minisbd/ (``data``/argos-translate/minisbd/), as links
#   to the pinned read-only files (place: copies on Windows). Its package index is the pinned one in the installation
#   (a file: address, so nothing is fetched); its sentence splitter MiniSBD (its
#   ARGOS_CHUNK_TYPE setting): its default, Stanza, fetches Stanza's resources.json from
#   GitHub every time it starts.
def argos_env(ctx, folders, cache: Path, data: Path) -> dict[str, str]:
    downloads = cache / "argos-translate" / "downloads"
    sbd = data / "argos-translate" / "minisbd"
    downloads.mkdir(parents=True, exist_ok=True)
    sbd.mkdir(parents=True, exist_ok=True)
    for folder in folders:
        for f in sorted(Path(folder).glob("*.argosmodel")) + sorted(
                (Path(folder) / "minisbd").glob("*.onnx")):
            place((downloads if f.suffix == ".argosmodel" else sbd) / f.name, f)
    index = ctx.install_dir / ASSETS / ARGOS_INDEX
    return {"ARGOS_PACKAGE_INDEX": index.as_uri() + "/", "ARGOS_CHUNK_TYPE": "MINISBD",
            "XDG_DATA_HOME": str(data)}


class _Runner:

    # Returns: The launch of its command line on the PDFs, in the task's languages, its
    #   PDFs and workspace read-only, writing only into its outputs folder.
    # Errors: ValueError without a task, a target language, PDFs, or its pinned layout model
    #   and font in its installation, or for an Argos pair Argos has no package for.
    def prepare(self, ctx):
        if getattr(getattr(ctx, "entry_point", None), "id", "") in (APP, API):
            return self._app(ctx)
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
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        service, options = task_service(ctx, Path(task).read_text(encoding="utf-8"), bare)
        # A "--prompt <file>" names a file of the working copy; make it absolute so pdf2zh finds
        # it from the scratch it runs in.
        options = resolve_prompt(options, ctx.workspace)
        # Argos Translate: its pinned package for the pair, fetched now if it is not here yet.
        argos = [argos_set(ctx, source, target)] if service == "argos" else []
        argv = (str(python), str(STEPS_SHIM), *(str(p) for p in pdfs),
                "--lang-in", source, "--lang-out", target, "--service", service, *options,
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
            # The translator on the person's own account, when that is its service.
            **(_service_env(ctx, service.partition(":")[0])
               if service.partition(":")[0] in ACCOUNT_SERVICES else {}),
        }
        if argos:
            env.update(argos_env(ctx, argos, ctx.scratch / "cache", ctx.scratch / "data"))
            env["PYTHONPATH"] += f"{os.pathsep}{ARGOS_SHIM}"
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, ctx.workspace, STEPS_SHIM.parent, *argos,
              *((ARGOS_SHIM,) if argos else ()), *((interpreter,) if interpreter else ())]
        given = ctx.inputs.get("documents")
        if given is not None:
            ro.append(Path(given))
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: The launch of its own Gradio page (`pdf2zh -i`, its documented GUI) on APP_PORT,
    #   opened by the person from the run's page (Haskap's preview): its layout model the pinned
    #   one, every font it may pick the pinned ones (in its font cache, by their own names, so
    #   whichever language is chosen there nothing is downloaded), its OpenAI service at
    #   Haskap's proxy with the grant token, the translators whose accounts are connected, its
    #   Argos Translate with the pinned packages of the pairs the task's "argos:" line names
    #   and those fetched before; what it translates written into the outputs folder (its
    #   pdf2zh_files/).
    # Errors: ValueError without its pinned files, or for an "argos:" pair Argos has no
    #   package for.
    def _app(self, ctx):
        why = next((w for w in (asset_problem(ctx.install_dir, n)
                                for n in (LAYOUT, *FONTS.values())) if w), "")
        if why:
            raise ValueError(why)
        here = ctx.install_dir / ASSETS
        fonts = ctx.scratch / ".cache" / "babeldoc" / "fonts"
        fonts.mkdir(parents=True, exist_ok=True)
        for name in FONTS.values():
            place(fonts / name, here / name)
        # Its page's layout model where babeldoc's cache looks for it (its page loads it as it
        # starts, before --onnx is read): the same pinned file, by its own name.
        models = ctx.scratch / ".cache" / "babeldoc" / "models"
        models.mkdir(parents=True, exist_ok=True)
        place(models / LAYOUT, here / LAYOUT)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        # Its Argos Translate on its page: the pairs the task's "argos:" line names, fetched
        # now if they are not here yet, and every pair fetched before (a pair's package is
        # fetched only when a run asks for it; on its page a pair not fetched fails as it does
        # with no network).
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        for line in _ARGOS_PAIRS.findall(text):
            for pair in filter(None, re.split(r"[,\s]+", line)):
                m = re.fullmatch(r"([a-z]{2,3})[-_>]([a-z]{2,3})", pair.lower())
                if not m:
                    raise ValueError(f"argos: names pairs such as en-de: {pair!r}")
                argos_set(ctx, m.group(1), m.group(2))
        argos = argos_ready(ctx)
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        api = getattr(getattr(ctx, "entry_point", None), "id", "") == API
        queue = ctx.scratch / "celery"
        argv = ((str(python), str(API_SHIM), str(queue), str(ctx.outputs_dir / "translations"))
                if api else
                (str(python), str(STEPS_SHIM), "--onnx", str(here / LAYOUT),
                 "--interactive", "--serverport", str(APP_PORT)))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / ".cache"),
            # Its source, and Haskap's argotranslate module for its Argos translator.
            "PYTHONPATH": f"{ctx.entry.source_dir}{os.pathsep}{ARGOS_SHIM}",
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
            "GRADIO_ANALYTICS_ENABLED": "False",
            **model_env.for_manifest(ctx, model=bare),
            **_connected_env(ctx),
            **argos_env(ctx, argos, ctx.scratch / ".cache", ctx.scratch / "data"),
            # Its API's queue and results (its CELERY_BROKER and CELERY_RESULT settings):
            # Celery's file-system transport and result backend, in the run's scratch.
            **({"CELERY_BROKER": "filesystem://",
                "CELERY_RESULT": _file_url(queue / "results")} if api else {}),
        }
        if api:
            (queue / "results").mkdir(parents=True, exist_ok=True)
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, ARGOS_SHIM, *argos,
              API_SHIM.parent, *((interpreter,) if interpreter else ())]
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch if api else ctx.outputs_dir,
                          ro=tuple(ro), rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it exited 0 and wrote both PDFs (each a PDF) for every PDF it
    #   was given; failed otherwise, naming what is missing.
    def interpret(self, ctx, returncode, outputs, problems):
        point = getattr(getattr(ctx, "entry_point", None), "id", "")
        if point in (APP, API):
            what = "page" if point == APP else "API"
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail=f"PDFMathTranslate's {what} was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"PDFMathTranslate's {what} exited with status {returncode}.")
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


# Returns: The variables of the person's account for translator ``service`` (ACCOUNT_SERVICES).
# Errors: ValueError naming the account to connect when it is not.
def _service_env(ctx, service: str) -> dict[str, str]:
    from harness.entries import accounts

    need, name = ACCOUNT_SERVICES[service]
    got = accounts.env_for(ctx.entry.manifest)
    if not got.get(need):
        raise ValueError(f"its {name} translator needs your {name} account: connect it on "
                         "PDFMathTranslate's page (Setup)")
    return {k: got[v] for k, v in SERVICE_ENV[service].items() if got.get(v)}


# Returns: The variables of every such account the person connected, for its page and its API,
#   where the translator is chosen there.
def _connected_env(ctx) -> dict[str, str]:
    from harness.entries import accounts

    got = accounts.env_for(ctx.entry.manifest)
    return {k: got[v] for service, names in SERVICE_ENV.items()
            if got.get(ACCOUNT_SERVICES[service][0]) for k, v in names.items() if got.get(v)}
