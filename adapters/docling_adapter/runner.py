# adapters/docling_adapter/runner.py
# Purpose: How Haskap starts Docling (unmodified, built from its pinned source into its
#   pinned installation, driven through its documented Python API by
#   shim/haskap_docling_convert.py) and reads how it ended. Its convert entry point calls no
#   hosted model and is given no grant token: PDFs go through its standard pipeline with its
#   own small task models (layout, TableFormer) from its installation's pinned models folder
#   (its documented DOCLING_ARTIFACTS_PATH) and an OCR engine the task names (the
#   installation's command-line Tesseract by default, its program and libraries first on PATH
#   and LD_LIBRARY_PATH, its language data the pinned tessdata_fast files; or tesserocr,
#   RapidOCR, EasyOCR or its automatic choice, on their pinned models, or its KServe v2 OCR on
#   the person's own inference server, their kserve-ocr account, reached through the run's way
#   out (network.account_ports); and the models a
#   task's language or options need beyond them fetched into Haskap's data store the first
#   time, install.optional_data), every other format through its declarative backends; its
#   enrichment models (code and formulas, picture classes) when the task asks, CodeFormulaV2
#   fetched the same way; audio and video through its ASR pipeline with the ASR model the
#   task names (its CLI's names: native Whisper tiny by default, Distil-Whisper, its
#   Transformers and WhisperS2T models; fetched the same way) and the pinned FFmpeg, a video's speakers told
#   apart when asked; web pages and documents a task's url: lines name, fetched by Docling
#   itself through the run's way out (network.web: public); chunks (its HybridChunker with its
#   pinned tokenizer, another pinned one, or any other the task names, fetched from
#   huggingface.co by Hugging Face's own client through the same way out; or
#   HierarchicalChunker) when its outputs: line asks. Otherwise the Hugging Face hub is
#   offline, so no model is downloaded in the run. The OCR language is the task's
#   ("language: deu"), else the engine's own default (English for Tesseract).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SUMMARY = "conversion.json"
# Its audio and video extensions (Docling's own, FormatToExtensions), read by its ASR pipeline.
MEDIA = frozenset({"wav", "mp3", "m4a", "aac", "ogg", "flac", "mp4", "avi", "mov", "mkv",
                   "webm"})
# The extensions it converts (Docling's own, for the formats the shim allows).
EXTENSIONS = frozenset({
    "pdf", "docx", "dotx", "docm", "dotm", "doc", "dot", "rtf", "pptx", "potx", "ppsx", "pptm",
    "potm", "ppsm", "ppt", "pot", "pps", "xlsx", "xlsm", "xltx", "xltm", "xls", "xlt", "odt",
    "ott", "ods", "ots", "odp", "otp", "html", "htm", "xhtml", "mhtml", "mht", "md",
    "markdown", "txt", "text", "qmd", "rmd", "csv", "adoc", "asciidoc", "asc", "jpg", "jpeg",
    "png", "tif", "tiff", "bmp", "webp", "gif", "xml", "nxml", "xbrl", "dclg", "dclx", "json",
    "vtt", "tex", "latex", "eml", "msg", "epub", "boxnote", "pages", "key", "numbers", "ebc",
    "ebcdic", "afp", "ics", "ical", "icalendar", "ifb"}) | MEDIA
# The shim's exit codes: 0 all converted, 2 some, 3 none.
SOME, NONE = 2, 3
# Its OCR engines (its CLI's --ocr-engine choices that run here): the command-line
# Tesseract (the default here), tesserocr, RapidOCR, EasyOCR and its automatic choice
# (RapidOCR on ONNX Runtime on Linux). The two Tesseract engines read the tessdata files.
OCR_ENGINES = ("tesseract_cli", "tesseract", "rapidocr", "easyocr", "auto", "kserve_v2_ocr")
# Its KServe v2 OCR engine (its CLI's --ocr-engine kserve_v2_ocr): the OCR model on the
# person's own KServe v2 inference server, their kserve-ocr account (its address, transport,
# model and what authenticates to it), reached through the run's way out
# (network.account_ports).
KSERVE = "kserve_v2_ocr"
KSERVE_VARS = ("KSERVE_OCR_URL", "KSERVE_OCR_TRANSPORT", "KSERVE_OCR_MODEL",
               "KSERVE_OCR_MODEL_VERSION", "KSERVE_OCR_TOKEN", "KSERVE_OCR_HEADERS")
TESSERACT = ("tesseract_cli", "tesseract")
# The OCR engines' options an ocr-option: line may not set: the program its command-line
# Tesseract runs and where its models come from (the pinned ones).
OCR_OPTIONS_REFUSED = ("tesseract_cmd", "path", "model_storage_directory", "download_enabled",
                       "kind", "url", "headers", "grpc_metadata", "grpc_use_tls",
                       "grpc_channel_args")
# Its enrichment models a task's enrich: line may name (its CLI's --enrich-code,
# --enrich-formula, --enrich-picture-classes); code and formula are one model, CodeFormulaV2,
# its optional data set.
ENRICH = ("code", "formula", "picture-classes")
CODEFORMULA = "codeformula"
# Its ASR models, by its CLI's --asr-model names (docling/cli/main.py _resolve_asr_options), each
# an optional data set holding its checkpoint: native Whisper (openai-whisper; whisper_tiny,
# Docling's default, and the other sizes are native on Linux), Distil-Whisper's OpenAI-format
# checkpoints (native), its WhisperS2T backend's (CTranslate2) and its Transformers backend's
# models (Whisper, Granite Speech, Nemotron, Parakeet). The short names its earlier task lines took ("small.en") name the
# native ones.
_NATIVE = {"tiny": "whisper-tiny", "base": "whisper-base", "small": "whisper-small",
           "medium": "whisper-medium", "large": "whisper-large-v3",
           "turbo": "whisper-large-v3-turbo", "tiny.en": "whisper-tiny-en",
           "base.en": "whisper-base-en", "small.en": "whisper-small-en",
           "medium.en": "whisper-medium-en"}
ASR_MODELS = {
    **{f"whisper_{s}": v for s, v in _NATIVE.items() if "." not in s},
    **{f"whisper_{s.replace('.', '_')}_native": v for s, v in _NATIVE.items()},
    **{f"whisper_distil_{s}_native": f"whisper-distil-{s.replace('_', '-')}"
       for s in ("small_en", "medium_en", "large_v3", "large_v3_5")},
    **{f"whisper_{s}_transformers": f"whisper-{s}-transformers"
       for s in ("tiny", "base", "small", "medium", "large", "turbo")},
    **{f"whisper_{s}_s2t": f"whisper-{s.replace('_', '-')}-s2t" for s in (
        "tiny", "tiny_en", "base", "base_en", "small", "small_en", "distil_small_en", "medium",
        "medium_en", "distil_medium_en", "large_v3", "distil_large_v3", "distil_large_v3_5",
        "large_v3_turbo")},
    **{n: n.replace("_", "-") for n in (
        "granite_4_0_1b_speech", "granite_speech_5_0_2b", "granite_speech_5_0_470m_turboctc",
        "granite_speech_4_1_2b", "granite_speech_4_1_2b_plus",
        "nemotron_speech_streaming_en_0_6b", "nemotron_3_5_asr_streaming",
        "parakeet_ctc_1_1b")},
}
ASR_SHORT = {
    **{s: (f"whisper_{s}" if "." not in s else f"whisper_{s.replace('.', '_')}_native")
       for s in _NATIVE},
    **{f"distil-{s}": "whisper_distil_" + re.sub(r"[.-]", "_", s) + "_native"
       for s in ("small.en", "medium.en", "large-v3", "large-v3.5")}}
# Its ASR models on its Transformers backend, and on its WhisperS2T one.
TRANSFORMERS_ASR = frozenset(n for n in ASR_MODELS
                             if n.endswith("_transformers") or not n.startswith("whisper_"))
S2T_ASR = frozenset(n for n in ASR_MODELS if n.endswith("_s2t"))
# Its ASR models that do not run here, and why.
ASR_REFUSED = (
    (r"_mlx(_whisper|_audio)?$", ("its MLX models run on an Apple silicon GPU, which this "
                                  "jail does not have (Linux, CPU)")),
    (r"_nc$", ("this checkpoint's licence is non-commercial and it needs its own code run "
               "(trust_remote_code), which Docling does not allow")),
)
# Its chunkers (its CLI's --chunks-type).
CHUNKERS = ("hybrid", "hierarchical")
# Its HybridChunker's tokenizer (its CLI's --chunks-tokenizer, a Hugging Face model): its default
# is installed; these are pinned as optional data (each its tokenizer files and
# sentence_bert_config.json, not its weights), and any other is fetched by Hugging Face's own
# client from huggingface.co through the run's way out.
TOKENIZER = "sentence-transformers/all-MiniLM-L6-v2"
TOKENIZERS = {r: "tokenizer-" + r.lower().replace("/", "-") for r in (
    "sentence-transformers/all-mpnet-base-v2",
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", "BAAI/bge-small-en-v1.5",
    "BAAI/bge-base-en-v1.5", "BAAI/bge-m3", "intfloat/multilingual-e5-base",
    "ibm-granite/granite-embedding-125m-english",
    "ibm-granite/granite-embedding-278m-multilingual", "nomic-ai/nomic-embed-text-v1.5",
    "Qwen/Qwen3-Embedding-0.6B", "mixedbread-ai/mxbai-embed-large-v1")}
HF_REPO = re.compile(r"[A-Za-z0-9][\w.-]*(/[\w.-]+)?")

# Returns: The words of ``text``, split at white space.
def _words(text: str) -> list[str]:
    return text.split()


# Its RapidOCR models beyond the installed PP-OCRv6 small ones (Chinese, Japanese, English and
# some fifty Latin-script languages), each an optional data set at the path Docling reads it
# from (models/RapidOcr/): the recognizer Docling resolves for a language PP-OCRv6 lacks, with
# its detector (rapid_ocr_model.py _ppocr_code, _rapidocr_artifacts), and PP-OCRv6's tiny and
# medium sizes (its model_size option).
RAPIDOCR_LANGUAGES = {c: f"rapidocr-{c}" for c in (
    "korean", "latin", "eslav", "th", "el", "arabic", "cyrillic", "devanagari", "ta", "te",
    "ka")}
RAPIDOCR_SIZES = {"tiny": "rapidocr-tiny", "medium": "rapidocr-medium"}
# The Latin-script languages PP-OCRv6 reads by their BCP-47 tag (Serbian when written Latn).
RAPIDOCR_V6_LATIN = frozenset(
    _words("af az bs ca cs cy da de en es et eu fi fr ga gl hr hu id is it ku la lb lt lv mi ms "
           "mt nl no oc pl pt qu rm ro sk sl sq sv sw tr uz vi fil tl"))
# Other languages written in Latin script by default, which its PP-OCRv5 Latin model reads.
OTHER_LATIN = frozenset(
    _words("eo ht haw sm to mg so yo ig ha zu xh st tn ny sn rw lg wo ff ceb jv su war ilo gd br "
           "fo fy kl se co sc fur lij vec nap scn lmo ast an wa li nds hsb dsb"))
# PP-OCR's code for a script, after Docling's own table (its script-family models and the
# scripts one recognizer reads).
SCRIPT_RAPIDOCR = {"Cyrl": "cyrillic", "Arab": "arabic", "Deva": "devanagari", "Grek": "el",
                   "Thai": "th", "Taml": "ta", "Telu": "te", "Knda": "ka", "Kore": "korean",
                   "Hang": "korean", "Hans": "", "Hant": "", "Jpan": "", "Hani": ""}
# The default script of the languages written in another than Latin (CLDR's, as Docling's
# langcodes resolves them) that some OCR model here reads, or that none does.
DEFAULT_SCRIPT = {
    **dict.fromkeys(_words("ru uk be bg mk sr mn kk ky tg tt ba cv ce av ab os sah udm kv"),
                    "Cyrl"),
    **dict.fromkeys(_words("ar fa ur ug ps sd ckb ks"), "Arab"),
    **dict.fromkeys(_words("hi mr ne sa mai bho new kok gom doi mag anp"), "Deva"),
    "el": "Grek", "th": "Thai", "ta": "Taml", "te": "Telu", "kn": "Knda", "ko": "Kore",
    "zh": "Hans", "ja": "Jpan", "ka": "Geor", "bn": "Beng", "as": "Beng", "he": "Hebr",
    "yi": "Hebr", "am": "Ethi", "my": "Mymr", "km": "Khmr", "lo": "Laoo", "si": "Sinh",
    "gu": "Gujr", "pa": "Guru", "or": "Orya", "ml": "Mlym", "hy": "Armn", "dv": "Thaa"}
# Its EasyOCR recognition models beyond the installed english_g2 and latin_g2 (and its CRAFT
# detector), each an optional data set unpacked where Docling points it (models/EasyOcr/).
EASYOCR_MODELS = ("zh_sim_g2", "japanese_g2", "korean_g2", "telugu_g2", "kannada_g2",
                  "cyrillic_g2", "latin_g1", "zh_tra_g1", "zh_sim_g1", "japanese_g1",
                  "korean_g1", "thai_g1", "devanagari_g1", "cyrillic_g1", "arabic_g1",
                  "tamil_g1", "bengali_g1")
EASYOCR_INSTALLED = ("english_g2", "latin_g2")
# EasyOCR's language groups (easyocr/config.py), by which its Reader picks one model.
EASYOCR_GROUPS = (
    ("bengali_g1", frozenset(_words("bn as mni"))),
    ("arabic_g1", frozenset(_words("ar fa ug ur"))),
    ("devanagari_g1", frozenset(_words("hi mr ne bh mai ang bho mah sck new gom sa bgc"))),
    ("cyrillic_g2", frozenset(_words("ru rs_cyrillic be bg uk mn abq ady kbd ava dar inh che "
                                     "lbe lez tab tjk"))))
# Docling's own EasyOCR codes where they are not the tag's language (easyocr_model.py).
EASYOCR_DEVIATIONS = {"tg": "tjk", "fil": "tl", "tl": "tl", "av": "ava", "ce": "che",
                      "anp": "ang", "mag": "mah", "tab": "tab"}


# Returns: (language, script, region) of an "iso:" tag ("sr-Latn", "zh-TW"), the language
#   lower-case, the script title-case ("" when not given).
def _tag(tag: str) -> tuple[str, str, str]:
    parts = re.split(r"[-_]", tag.strip())
    lang, script, region = parts[0].lower(), "", ""
    for p in parts[1:]:
        if len(p) == 4 and p.isalpha():
            script = p.title()
        elif (len(p) == 2 and p.isalpha()) or (len(p) == 3 and p.isdigit()):
            region = p.upper()
    return lang, script, region


# Returns: The RapidOCR optional data sets Docling needs for OCR language ``lang`` (the first
#   of a "language:" line's; RapidOCR reads one), and whether RapidOCR reads it at all (None
#   when this cannot tell: then every language set, so whatever Docling resolves is there).
def rapidocr_sets(lang: str) -> tuple[set[str], bool | None]:
    if not lang:
        return set(), True
    if not lang.lower().startswith("iso:"):
        return ({RAPIDOCR_LANGUAGES[lang]} if lang in RAPIDOCR_LANGUAGES else set()), True
    code, script, _region = _tag(lang[4:])
    script = script or DEFAULT_SCRIPT.get(
        code, "Latn" if code in RAPIDOCR_V6_LATIN | OTHER_LATIN else "")
    if script == "Latn":
        v6 = code in RAPIDOCR_V6_LATIN | {"sr"}
        return (set() if v6 else {RAPIDOCR_LANGUAGES["latin"]}), True
    if not script:
        return set(RAPIDOCR_LANGUAGES.values()), None
    if script == "Cyrl" and code in ("ru", "uk", "be"):
        return {RAPIDOCR_LANGUAGES["eslav"]}, True
    if script not in SCRIPT_RAPIDOCR:
        return set(), False
    rec = SCRIPT_RAPIDOCR[script]
    return ({RAPIDOCR_LANGUAGES[rec]} if rec else set()), True


# Returns: The EasyOCR code of OCR language ``lang`` (its own code, or an "iso:" tag as
#   Docling maps it).
def easyocr_code(lang: str) -> str:
    if not lang.lower().startswith("iso:"):
        return lang
    code, script, region = _tag(lang[4:])
    if code == "zh":
        return "ch_tra" if script == "Hant" or region in ("TW", "HK", "MO") else "ch_sim"
    if code == "sr":
        return "rs_latin" if script == "Latn" else "rs_cyrillic"
    return EASYOCR_DEVIATIONS.get(code, code)


# Returns: The EasyOCR model its Reader picks for ``langs`` (its codes, or Docling's "iso:"
#   tags), as easyocr.Reader does with its "standard" network, or ``network`` when that names
#   one of its models.
def easyocr_model(langs: list[str], network: str = "") -> str:
    if network in (*EASYOCR_MODELS, *EASYOCR_INSTALLED):
        return network
    codes = [easyocr_code(x) for x in langs] or ["en", "es", "fr", "de"]
    if codes == ["en"]:
        return "english_g2"
    for code, model in (("th", "thai_g1"), ("ch_tra", "zh_tra_g1"), ("ch_sim", "zh_sim_g2"),
                        ("ja", "japanese_g2"), ("ko", "korean_g2"), ("ta", "tamil_g1"),
                        ("te", "telugu_g2"), ("kn", "kannada_g2")):
        if code in codes:
            return model
    for model, group in EASYOCR_GROUPS:
        if group & set(codes):
            return model
    return "latin_g2"


# Returns: The OCR models' optional data sets Docling needs for ``engine`` in languages
#   ``lang`` ("korean", "iso:ru+iso:en") with its ``more`` options (model_size, recog_network).
def ocr_sets(engine: str, lang: str, more: dict) -> set[str]:
    langs = [x for x in lang.split("+") if x]
    sets: set[str] = set()
    if engine in ("rapidocr", "auto"):
        rapid, reads = rapidocr_sets(langs[0] if langs else "")
        size = RAPIDOCR_SIZES.get(str(more.get("model_size", "")))
        sets |= rapid | ({size} if size and (not rapid or reads is None) else set())
        if engine == "auto" and reads is False:
            # Its automatic choice tries EasyOCR next.
            engine = "easyocr"
    if engine == "easyocr":
        model = easyocr_model(langs, str(more.get("recog_network", "")))
        if model in EASYOCR_MODELS:
            sets.add("easyocr-" + model.replace("_", "-"))
    return sets


# Returns: The folder of Tesseract's data in the installation ``inst``.
def tessdata(inst: Path) -> Path:
    return inst / "tesseract" / "usr" / "share" / "tesseract-ocr" / "5" / "tessdata"


# Returns: The task's text ("" without one).
def _task(ctx) -> str:
    task = ctx.inputs.get("task")
    return Path(task).read_text(encoding="utf-8") if task is not None else ""


# Returns: The OCR language the task names ("language: deu", "deu+eng", or a list in
#   ``engine``'s own codes or Docling's "iso:" tags: "en, de", "iso:de"), else "" (the
#   engine's own default: English for Tesseract); for the Tesseract engines only languages
#   the installation holds data for.
# Errors: ValueError for one it does not hold.
def language(ctx, engine: str = "tesseract_cli") -> str:
    m = re.search(r"^\s*language:\s*([\w:+,/ -]+?)\s*$", _task(ctx), re.MULTILINE)
    lang = re.sub(r"\s*[+,]\s*", "+", m.group(1)) if m else ""
    if engine in TESSERACT:
        lang = lang or "eng"
        held = {p.stem for p in tessdata(ctx.install_dir).glob("*.traineddata")}
        if any(part not in held and not part.startswith("iso:") for part in lang.split("+")):
            raise ValueError(f"no OCR language data for {lang!r} is installed "
                             f"(installed: {', '.join(sorted(held - {'osd'}))})")
    return lang


# Returns: The paths of the documents under ``folder`` it converts, relative, sorted.
def documents_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                  if p.is_file() and not p.is_symlink()
                  and p.suffix.lower().lstrip(".") in EXTENSIONS)


# Returns: The folder of documents: the ``documents`` input, else the workspace.
# Errors: ValueError when it is not a folder, or holds no document it reads and the task
#   names no URL either.
def documents_dir(ctx, urls: list[str] | tuple = ()) -> Path:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        raise ValueError(f"its documents must be a folder: {folder}")
    if not documents_in(folder) and not urls:
        raise ValueError(f"{folder} holds no document it can read (PDF, images, Word, "
                         "PowerPoint, Excel, OpenDocument, HTML, Markdown, text, CSV, AsciiDoc, "
                         "LaTeX, EPUB, email, XML, audio, video...) and the task names no url:")
    return folder


# Returns: The summary the shim wrote among ``outputs``, or None when there is none usable.
def _summary(outputs) -> dict | None:
    found = [o for o in outputs if o.path.name == SUMMARY]
    try:
        data = json.loads(found[0].path.read_text(encoding="utf-8")) if found else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("results"), list) else None


# Its outputs and picture modes a task's lines may name ("outputs: md, html, doctags, chunks",
# "images: embedded"), and its PDF options ("pages: 1-5", "ocr: off" or "force",
# "tables: fast", "ocr-engine: rapidocr", "ocr-option: psm=6", "enrich: code, formula,
# picture-classes"), its
# chunking's ("chunks-type: hierarchical", "chunks-max-tokens: 256"), its ASR model's
# ("asr-model: small") and the web pages or documents it fetches ("url: https://...", one a
# line).
OUTPUTS = ("md", "json", "html", "doctags", "text", "yaml", "chunks")
IMAGE_MODES = ("placeholder", "embedded", "referenced")


# Returns: (its outputs, its picture mode, its options) from the task's lines, ``enrichments`` the
#   ones an enrich: line may name.
# Errors: ValueError for one it does not have.
def task_settings(ctx, enrichments=ENRICH) -> tuple[list[str], str, dict]:
    text = _task(ctx)

    def line(key: str) -> str:
        m = re.search(rf"^\s*{key}\s*:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
        return m.group(1).strip() if m else ""

    outputs = [o.strip().lower() for o in line("outputs").split(",") if o.strip()] or [
        "md", "json"]
    if any(o not in OUTPUTS for o in outputs):
        raise ValueError(f"Docling writes {', '.join(OUTPUTS)}")
    images = line("images").lower() or "placeholder"
    if images not in IMAGE_MODES:
        raise ValueError(f"its pictures are {', '.join(IMAGE_MODES)}")
    options: dict = {}
    pages = line("pages")
    if pages:
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)|(\d+)", pages)
        if not m:
            raise ValueError("a pages: line is a page or a range (3, or 2-7)")
        a, b = (int(m.group(1)), int(m.group(2))) if m.group(1) else (int(m.group(3)),) * 2
        options["pages"] = [a, b]
    ocr = line("ocr").lower()
    if ocr:
        if ocr not in ("on", "off", "force"):
            raise ValueError("an ocr: line is on, off or force")
        options["ocr"] = ocr
    tables = line("tables").lower()
    if tables:
        if tables not in ("fast", "accurate"):
            raise ValueError("a tables: line is fast or accurate")
        options["tables"] = tables
    engine = line("ocr-engine").lower() or "tesseract_cli"
    engine = KSERVE if engine == "kserve" else engine
    if engine not in OCR_ENGINES:
        raise ValueError(f"an ocr-engine: line is one of {', '.join(OCR_ENGINES)}")
    options["ocr_engine"] = engine
    # Its CLI's --ocr-option KEY=VALUE, one a line ("ocr-option: psm=6", "ocr-option:
    # model_size=tiny"), but never another program for its Tesseract.
    pairs = re.findall(r"^\s*ocr-option\s*:\s*([A-Za-z_]\w*)\s*=\s*(.*?)\s*$", text,
                       re.MULTILINE | re.IGNORECASE)
    if any(k.lower() in OCR_OPTIONS_REFUSED for k, _v in pairs):
        raise ValueError(f"an ocr-option: line may not set {', '.join(OCR_OPTIONS_REFUSED)}")
    if pairs:
        options["ocr_options"] = {k: v for k, v in pairs}
    enrich = [e.strip().lower() for e in re.split(r"[,\s]+", line("enrich")) if e.strip()]
    if any(e not in enrichments for e in enrich):
        raise ValueError(f"an enrich: line names {', '.join(enrichments)}")
    if enrich:
        options["enrich"] = enrich
    if "chunks" in outputs:
        kind = line("chunks-type").lower() or "hybrid"
        if kind not in CHUNKERS:
            raise ValueError("a chunks-type: line is hybrid or hierarchical")
        most = line("chunks-max-tokens")
        if most and not most.isdigit():
            raise ValueError("a chunks-max-tokens: line is a number of tokens")
        tokenizer = line("chunks-tokenizer") or TOKENIZER
        if not HF_REPO.fullmatch(tokenizer) or ".." in tokenizer:
            raise ValueError("a chunks-tokenizer: line names a Hugging Face model "
                             "(BAAI/bge-small-en-v1.5)")
        options["chunks"] = {"type": kind, **({"max_tokens": int(most)} if most else {}),
                             "tokenizer": tokenizer}
    asr = line("asr-model").lower() or "whisper_tiny"
    asr = ASR_SHORT.get(asr, asr)
    for pattern, why in ASR_REFUSED:
        if re.search(pattern, asr):
            raise ValueError(f"asr-model: {asr}: {why}")
    if asr not in ASR_MODELS:
        raise ValueError(f"an asr-model: line is one of {', '.join(ASR_MODELS)}")
    options["asr_model"] = asr
    # Its CLI's --asr-language (Transformers models), --asr-timestamps and --asr-speakers
    # (Granite Speech Plus), --video-diarization and its frame sampling options.
    if line("asr-language"):
        options["asr_language"] = line("asr-language")
    for key in ("asr-timestamps", "asr-speakers", "video-diarization"):
        value = line(key).lower()
        if value:
            if value not in ("on", "off"):
                raise ValueError(f"a {key}: line is on or off")
            options[key.replace("-", "_")] = value == "on"
    mode = line("video-sampling-mode").lower()
    if mode:
        if mode not in ("fixed", "scene"):
            raise ValueError("a video-sampling-mode: line is fixed or scene")
        options["video_sampling_mode"] = mode
    for key in ("video-frame-interval", "video-cuts-per-minute", "video-prominence"):
        value = line(key)
        if value:
            try:
                options[key.replace("-", "_")] = float(value)
            except ValueError:
                raise ValueError(f"a {key}: line is a number") from None
    urls = re.findall(r"^\s*url\s*:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if any(not re.match(r"https?://[^/\s]+", u) for u in urls):
        raise ValueError("a url: line is an http:// or https:// address")
    if urls:
        options["urls"] = urls
    return outputs, images, options


# Returns: The folder Docling reads its models from (DOCLING_ARTIFACTS_PATH): the
#   installation's pinned models, with the optional data sets ``more`` beside them (their
#   folders: CodeFormulaV2, RapidOCR's and EasyOCR's other models), merged into one folder of
#   links in the run's scratch folder (a folder two of them hold, RapidOcr/, made there and
#   its files linked) when any is given.
def _models(inst: Path, scratch: Path, more: list[Path] | tuple = ()) -> Path:
    if not more:
        return inst / "models"
    farm = scratch / "models"
    _merge(farm, [inst / "models", *more])
    return farm


# Makes folder ``dest`` hold what each of ``sources`` holds: an entry only one of them has (or
# the first's, for a file) a link to it, a folder several have made here and merged the same
# way.
def _merge(dest: Path, sources: list[Path]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    names: dict[str, list[Path]] = {}
    for src in sources:
        for p in sorted(src.iterdir()):
            if not p.name.startswith("."):
                names.setdefault(p.name, []).append(p)
    for name, found in names.items():
        dirs = [p for p in found if p.is_dir()]
        if len(dirs) > 1:
            _merge(dest / name, dirs)
        elif not (dest / name).exists():
            _link(dest / name, found[0])


# Makes ``link`` a symbolic link to ``target``. On Windows, where a symbolic link needs an
# administrator or Developer Mode, a folder is a junction to it and a file a copy of it (never a
# hard link: the access list the jail is given on the run's scratch folder would then be the
# installation's file's too).
def _link(link: Path, target: Path) -> None:
    if sys.platform != "win32":
        link.symlink_to(target)
    elif target.is_dir():
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        import shutil

        shutil.copyfile(target, link)


# Returns: The environment Docling's KServe v2 OCR engine is given from the person's kserve-ocr
#   account: its address (KSERVE_OCR_URL) and the rest it gives.
# Errors: ValueError when no such server is connected, or its address, transport or headers
#   are not ones Docling's client can use (http:// or https://, a host and port, no login).
def kserve_env(ctx) -> dict[str, str]:
    from urllib.parse import urlsplit

    from harness.entries import accounts

    saved = accounts.env_for(ctx.entry.manifest)
    url = saved.get("KSERVE_OCR_URL", "").strip()
    if not url:
        raise ValueError("connect your KServe OCR server (its address) to read with "
                         "ocr-engine: kserve_v2_ocr")
    try:
        u = urlsplit(url)
        _ = u.port  # (a port out of range raises here)
    except ValueError:
        u = None
    if u is None or u.scheme not in ("http", "https") or not u.hostname or "@" in u.netloc:
        raise ValueError("your KServe OCR server's address is not one Docling's client can "
                         "use (http://host:port or https://host:port, with no login in it)")
    transport = saved.get("KSERVE_OCR_TRANSPORT", "").strip().lower() or "grpc"
    if transport not in ("grpc", "http"):
        raise ValueError("your KServe OCR server's protocol is grpc or http")
    headers = saved.get("KSERVE_OCR_HEADERS", "")
    if headers and not all(re.fullmatch(r"\s*[A-Za-z0-9-]+\s*:[^,]*", h)
                           for h in headers.split(",")):
        raise ValueError("your KServe OCR server's headers are Name:value, comma-separated")
    return {"KSERVE_OCR_URL": url, "KSERVE_OCR_TRANSPORT": transport,
            **{k: saved[k] for k in KSERVE_VARS[2:] if saved.get(k)}}


# Makes Hugging Face's cache ``hub`` hold the pinned files ``files`` of a repository (each at
# ``where``/<org>--<name>/<its path>), as its client lays out a download: each file a link in
# snapshots/<commit>/, and refs/main naming that commit, so it is found offline by its name.
def _hf_cache(hub: Path, where: Path, files) -> None:
    for f in files:
        m = re.match(r"https://huggingface\.co/([^/]+)/([^/]+)/resolve/([0-9a-f]{40})/(.+)$",
                     f.url)
        if not m:
            continue
        org, name, commit, path = m.groups()
        repo = hub / f"models--{org}--{name}"
        link = repo / "snapshots" / commit / path
        snapshot = repo / "snapshots" / commit
        base = f.to[:-len(path)].rstrip("/") if f.to.endswith("/" + path) else ""
        if sys.platform == "win32" and base:
            # On Windows the snapshot is a junction to the folder holding the repository's
            # pinned files (laid out as in the repository) rather than a copy of each; nothing
            # is ever written through it.
            if not snapshot.exists():
                snapshot.parent.mkdir(parents=True, exist_ok=True)
                _link(snapshot, where / base)
        else:
            link.parent.mkdir(parents=True, exist_ok=True)
            if not link.exists():
                _link(link, where / f.to)
        (repo / "refs").mkdir(exist_ok=True)
        (repo / "refs" / "main").write_text(commit, encoding="utf-8")


# The entry point whose pictures the run's model describes.
DESCRIBE = "describe"
# The entry point whose pages the run's model reads (its VLM pipeline).
VLM = "vlm"
# The entry point whose documents the person's own Docling Serve server converts, once they said yes.
SERVICE = "service"
# How long that server may work on one document unless a service-timeout: line says, in seconds.
SERVICE_S = 3600
# What an enrich: line asks of that server, by its option's name (docling convert-remote's --enrich-...).
SERVICE_ENRICH = {"code": "do_code_enrichment", "formula": "do_formula_enrichment",
                  "picture-classes": "do_picture_classification",
                  "picture-description": "do_picture_description",
                  "chart-extraction": "do_chart_extraction"}


# Returns: What the person's Docling Serve server is asked for the task in ``ctx`` ({"options": the
#   fields of Docling's ConvertDocumentsOptions, "timeout"}): the task's own lines (language,
#   pages, ocr, tables, enrich, images), an ocr-engine: line only when the task has one (its server
#   has its own default), and any other option of the server's by "service-option: name=value" lines
#   (its presets, its VLM pipeline: values as JSON, else as text).
# Errors: ValueError for a value that is not one.
def service_settings(ctx, images: str, options: dict) -> dict:
    text = _task(ctx)
    asked: dict = {"image_export_mode": "placeholder" if images == "placeholder" else "embedded"}
    lang = language(ctx, "service")
    if lang:
        asked["ocr_lang"] = lang.split("+")
    if options.get("pages"):
        asked["page_range"] = options["pages"]
    if options.get("ocr") == "off":
        asked["do_ocr"] = False
    if options.get("ocr") == "force":
        asked["force_ocr"] = True
    if options.get("tables"):
        asked["table_mode"] = options["tables"]
    if re.search(r"^\s*ocr-engine\s*:", text, re.MULTILINE | re.IGNORECASE):
        asked["ocr_engine"] = options["ocr_engine"]
    for name in options.get("enrich") or ():
        asked[SERVICE_ENRICH[name]] = True
    for key, value in re.findall(r"^\s*service-option\s*:\s*([a-z_]+)\s*=\s*(.*?)\s*$", text,
                                 re.MULTILINE | re.IGNORECASE):
        try:
            asked[key.lower()] = json.loads(value)
        except ValueError:
            asked[key.lower()] = value
    took = re.search(r"^\s*service-timeout\s*:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if took and not took.group(1).isdigit():
        raise ValueError("a service-timeout: line is a number of seconds")
    return {"options": asked, "timeout": float(took.group(1)) if took else SERVICE_S}


# Its GPU layer (install.environments "cuda": PyTorch's CUDA builds and NVIDIA's libraries).
CUDA_LAYER = "cuda"


# Returns: The site-packages of its cuda layer for this run, when it reads on an NVIDIA GPU:
#   it runs on this computer (a machine's GPU is found there, not here, so a run there stays
#   on its CPU) and this computer has one, which the broker then gives its jail (its GPU
#   device nodes, NVIDIA's among them: compute.gpu "optional"); the layer installed on this
#   first run given the GPU when it is not yet (harness.entries.install.gpu_environment). None
#   otherwise, and when that install fails (the CPU, as before).
def cuda_site(ctx) -> Path | None:
    if getattr(ctx, "compute", "local") != "local":
        return None
    from harness.entries import install

    try:
        env = install.gpu_environment(ctx.entry, ctx.install_dir, CUDA_LAYER)
    except install.InstallError as exc:
        print(f"its GPU layer could not be installed, so it runs on the CPU: {exc}",
              file=sys.stderr)
        return None
    found = install.venv_site_packages(env) if env is not None else []
    return found[0] if len(found) == 1 else None


class _Runner:

    # Returns: The launch of the convert program over the documents folder.
    # Errors: ValueError without documents it can read or a URL.
    def prepare(self, ctx):
        from harness.entries import install

        point_id = getattr(getattr(ctx, "entry_point", None), "id", "")
        served = point_id == SERVICE
        outputs, images, options = task_settings(ctx, SERVICE_ENRICH if served else ENRICH)
        docs = documents_dir(ctx, options.get("urls", ()))
        lang = "" if served else language(ctx, options["ocr_engine"])
        if served and getattr(ctx, "compute", "local") != "local":
            raise ValueError("your Docling Serve server is asked from this computer: run it here, "
                             "not on a machine")
        inst = ctx.install_dir
        python = install.venv_python(inst / "venv")
        tess = inst / "tesseract"
        if sys.platform == "win32":
            # The Tesseract project's Windows build (its DLLs beside tesseract.exe, in the folder
            # its tessdata is in), the pinned FFmpeg, then Windows' own programs; no library path.
            root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or ""
            path = os.pathsep.join([str(tessdata(inst).parent), str(inst / "ffmpeg" / "bin"),
                                    *((os.path.join(root, "System32"),) if root else ())])
        else:
            path = f"{tess / 'usr' / 'bin'}:{inst / 'ffmpeg' / 'bin'}:/usr/bin:/bin"
        cache = ctx.scratch / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        ro_more: list[Path] = []
        models: list[Path] = []

        def optional(name: str) -> Path:
            # An optional data set, fetched into the data store the first time.
            where = install.optional_ready(ctx.entry, name) or install.fetch_optional(
                ctx.entry, name)
            ro_more.append(where)
            return where

        if {"code", "formula"} & set(options.get("enrich", ())) and not served:
            # Its code and formula model.
            models.append(optional(CODEFORMULA))
        if options.get("ocr") != "off" and point_id not in (VLM, SERVICE):
            # Its OCR engine's models for the task's language and options (its VLM pipeline
            # runs no OCR).
            for name in sorted(ocr_sets(options["ocr_engine"], lang,
                                        options.get("ocr_options") or {})):
                models.append(optional(name))
        if any(Path(p).suffix.lower().lstrip(".") in MEDIA for p in documents_in(docs)) \
                and not served:
            # Its ASR model's checkpoint.
            name = ASR_MODELS[options["asr_model"]]
            options["asr_path"] = str(optional(name))
            if options["asr_model"] in TRANSFORMERS_ASR:
                # A Transformers model is read as Docling reads it with no artifacts path:
                # by its repository and revision from Hugging Face's cache (here offline),
                # made in the run's cache of links to the pinned files.
                _hf_cache(cache / "huggingface" / "hub", Path(options["asr_path"]),
                          ctx.entry.manifest.install.optional_data[name].files)
                options["asr_hub"] = True
            elif options["asr_model"] in S2T_ASR:
                # A WhisperS2T model: its client finds it by name in the cache it is given (its
                # artifacts path), here made of links to the pinned files.
                hub = cache / "whisper-s2t"
                _hf_cache(hub, Path(options["asr_path"]),
                          ctx.entry.manifest.install.optional_data[name].files)
                options["asr_path"] = str(hub)
        tokenizer = str(inst / "models" / "sentence-transformers--all-MiniLM-L6-v2")
        online = False
        chunks = options.get("chunks") or {}
        if chunks.get("type") == "hybrid" and chunks.get("tokenizer") != TOKENIZER:
            name = chunks["tokenizer"]
            if name in TOKENIZERS:
                tokenizer = str(optional(TOKENIZERS[name]) / name.replace("/", "--"))
            else:
                # Any other tokenizer: fetched by Hugging Face's client from huggingface.co
                # through the run's way out, into its scratch cache.
                tokenizer, online = name, True
        argv = (str(python), "-m", "haskap_docling_convert", "--documents", str(docs),
                "--out", str(ctx.outputs_dir))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1",
            # Its OCR engine: the pinned Tesseract first on PATH (it finds its libraries beside
            # it), its language data the installation's; and the pinned FFmpeg its ASR pipeline
            # starts.
            "PATH": path,
            "TESSDATA_PREFIX": str(tessdata(inst)),
            "HASKAP_DOCLING_OCR_LANG": lang,
            "HASKAP_DOCLING_OUTPUTS": ",".join(outputs), "HASKAP_DOCLING_IMAGES": images,
            "HASKAP_DOCLING_OPTIONS": json.dumps(options),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(HERE / "shim"), "XDG_CACHE_HOME": str(cache),
            # Its documented model folder: its pinned models (and the optional ones the task
            # needs); any other model would fail to load, never be fetched.
            "DOCLING_ARTIFACTS_PATH": str(_models(inst, ctx.scratch, models)),
            # Its chunker's tokenizer: a pinned one's folder, or the name of one to fetch.
            "HASKAP_DOCLING_TOKENIZER": tokenizer,
            "HF_HUB_OFFLINE": "0" if online else "1", "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HOME": str(cache / "huggingface"), "DO_NOT_TRACK": "1",
        }
        if served:
            env["HASKAP_DOCLING_SERVE"] = json.dumps(service_settings(ctx, images, options))
        site = None if served else cuda_site(ctx)
        if site is not None:
            # Its NVIDIA GPU: the cuda layer's PyTorch (CUDA 12.8 builds, NVIDIA's libraries)
            # found before the main environment's CPU builds, and Docling's own device choice
            # (auto: CUDA when PyTorch sees the GPU), as its CLI's default --device does.
            env["PYTHONPATH"] = f"{HERE / 'shim'}{os.pathsep}{site}"
            env["HASKAP_DOCLING_DEVICE"] = "auto"
        if point_id in (DESCRIBE, VLM):
            # Its pictures described by the run's model: its API picture description at
            # Haskap's proxy, with the grant token (model_env: OPENAI_BASE_URL, OPENAI_API_KEY).
            if not ctx.proxy_token:
                raise ValueError("its picture descriptions and its VLM pipeline need the run's "
                                 "model")
            from adapters._shared import model_env

            env.update(model_env.for_manifest(ctx))
            env["HASKAP_DOCLING_DESCRIBE" if point_id == DESCRIBE else "HASKAP_DOCLING_VLM"] = \
                ctx.model.split("/", 1)[-1]
            env["HASKAP_DOCLING_WAIT"] = str(int(model_env.answer_timeout(ctx)))
        if options["ocr_engine"] == KSERVE and options.get("ocr") != "off" \
                and point_id not in (VLM, SERVICE):
            # Its OCR on the person's own KServe v2 server.
            env.update(kserve_env(ctx))
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, HERE / "shim", ctx.workspace, *ro_more,
              *((interpreter,) if interpreter else ())]
        if docs != ctx.workspace:
            ro.append(docs)
        plan = LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))
        if "HASKAP_DOCLING_DESCRIBE" in env or "HASKAP_DOCLING_VLM" in env:
            # With Haskap's grant guard in its process: the Tesseract it starts neither holds
            # nor can read the grant token.
            from adapters._shared import grant_env

            plan = grant_env.guard_python(plan)
        return plan

    # Returns: Completed when every document was converted (or some, the rest named as
    #   problems) and its summary says so; failed when none could be, or it exited
    #   otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        summary = _summary(outputs)
        if returncode not in (0, SOME) or summary is None:
            why = ("Docling could not convert any of the documents" if returncode == NONE
                   else f"Docling exited with status {returncode}")
            if summary is not None and returncode == NONE:
                # (The one reason they all have: the person said no, or their server cannot be used.)
                said = {"; ".join(r.get("errors") or []) for r in summary["results"]}
                if len(said) == 1 and "" not in said:
                    why += ": " + said.pop().rstrip(".")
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
