# adapters/docling_adapter/shim/haskap_docling_convert.py
# Purpose: Converts every document in a folder, and each web page or document a task's url:
#   lines name, with Docling (unmodified, its pinned installation) through its documented
#   Python API (DocumentConverter), as its own CLI (docling/cli/main.py) sets it up: PDFs by
#   its standard pipeline (PdfFormatOption) with its own layout model and TableFormer
#   (accurate, or fast) from the pinned models folder (DOCLING_ARTIFACTS_PATH) on the CPU (or
#   on an NVIDIA GPU, device auto, when the runner gives it one: HASKAP_DOCLING_DEVICE), and
#   OCR of scanned pages and pictures of text by the engine HASKAP_DOCLING_OPTIONS names (its
#   ocr_engine: the command-line Tesseract by default, TesseractCliOcrOptions; tesserocr,
#   TesseractOcrOptions; RapidOCR on ONNX Runtime, RapidOcrOptions; EasyOCR, EasyOcrOptions;
#   or its automatic choice, OcrAutoOptions), in the language HASKAP_DOCLING_OCR_LANG names;
#   its enrichment models when asked (CodeFormulaV2 for code and formulas, its
#   DocumentFigureClassifier for picture classes); its pictures described, with
#   HASKAP_DOCLING_DESCRIBE (the run's model), by its own API picture description
#   (PictureDescriptionApiOptions: an OpenAI-compatible Chat Completions endpoint, here
#   Haskap's proxy with the run's grant token, OPENAI_BASE_URL and OPENAI_API_KEY; its remote
#   services allowed for that alone), or its pages read by the run's model with its VLM
#   pipeline (HASKAP_DOCLING_VLM); images (scans) by the same pipeline; audio and video by its
#   ASR pipeline (AsrPipeline) and video pipeline (VideoPipeline: its transcript and frames,
#   its speakers when asked) with the ASR model the options name (its CLI's --asr-model), from
#   its checkpoint's folder (its asr_path) or, for a Transformers model, Hugging Face's cache
#   (offline); its
#   other formats (Word, PowerPoint, Excel and their older and OpenDocument forms, HTML,
#   Markdown, CSV, AsciiDoc, LaTeX, EPUB, email, WebVTT, JATS and USPTO XML, XBRL, iWork...) by
#   its declarative backends (no model). Each document is written in the formats
#   HASKAP_DOCLING_OUTPUTS names (Markdown and Docling's own JSON by default; HTML, DocTags,
#   text, YAML, and its chunks as JSON lines, as its CLI's --to chunks writes them, by its
#   HybridChunker with the tokenizer HASKAP_DOCLING_TOKENIZER names or its
#   HierarchicalChunker), its pictures as HASKAP_DOCLING_IMAGES says (placeholders by default;
#   embedded or referenced, the pictures then made), beside a summary of what was converted.
#   With HASKAP_DOCLING_SERVE (JSON), all of them are converted by the person's own Docling Serve
#   server instead, after they said yes to what is sent there (haskap_docling_service.py), and written
#   the same way.
#   HASKAP_DOCLING_OPTIONS (JSON) also gives its PDF options: its page range, OCR off or forced
#   on every page, its table mode.
# Used by: adapters/docling_adapter/runner.py (started in Docling's jail as
#   `python -m haskap_docling_convert`).
#
# Exit codes: 0 every document converted; 2 some converted, some not; 3 none could be.

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# The formats it reads, by Docling's own InputFormat names: every format its installation
# reads; audio and video only when an ASR model is given (its asr_path).
MEDIA_FORMATS = ("audio", "video")
OUTPUTS = {"md": "md", "json": "json", "html": "html", "doctags": "doctags.txt",
           "text": "txt", "yaml": "yaml", "chunks": "chunks.jsonl"}
SUMMARY = "conversion.json"
DOCUMENTS = "documents"
# Where the documents its url: lines name are written, under documents/.
WEB = "web"


# Returns: The device its models run on (its AcceleratorOptions.device): "auto", Docling's
#   own default (CUDA when PyTorch has a GPU, else the CPU), when the runner gives it an NVIDIA
#   GPU (HASKAP_DOCLING_DEVICE, with its cuda layer's PyTorch); "cpu" otherwise.
def device() -> str:
    return "auto" if os.environ.get("HASKAP_DOCLING_DEVICE") == "auto" else "cpu"


# Returns: The formats it reads (Docling's InputFormat members), audio and video only with
#   ``media``.
def formats(media: bool = False):
    from docling.datamodel.base_models import InputFormat

    return [f for f in InputFormat if media or f.value not in MEDIA_FORMATS]


# Returns: The files under ``folder`` whose extension Docling reads as one of ``formats``,
#   sorted by their path relative to ``folder``.
def documents_in(folder: Path, media: bool = False) -> list[Path]:
    from docling.datamodel.base_models import FormatToExtensions

    exts = {e.lower() for f in formats(media) for e in FormatToExtensions.get(f, ())}
    return sorted((p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
                   and p.suffix.lower().lstrip(".") in exts),
                  key=lambda p: p.relative_to(folder).as_posix())


# Returns: Docling's converter with its VLM pipeline for PDFs and images (VlmPipeline): each page
#   read by the run's model through its API VLM options at Haskap's proxy (Chat Completions, the
#   grant token), with its own prompt for an OpenAI-compatible vision model (vlm_model_specs'
#   API presets), its answer Markdown; its other formats by their declarative backends, audio
#   and video by its ASR and video pipelines when ``options`` gives an ASR model.
def vlm_converter(model: str, options: dict | None = None):
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import VlmPipelineOptions
    from docling.datamodel.pipeline_options_vlm_model import (
        ApiVlmOptions,
        ResponseFormat,
    )
    from docling.document_converter import (
        DocumentConverter,
        ImageFormatOption,
        PdfFormatOption,
    )
    from docling.pipeline.vlm_pipeline import VlmPipeline

    vlm = ApiVlmOptions(
        url=os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        params={"model": model},
        prompt=("Convert this page to markdown. Do not miss any text and only output the bare "
                "markdown!"),
        scale=1.0, timeout=float(os.environ.get("HASKAP_DOCLING_WAIT") or 120),
        concurrency=1, response_format=ResponseFormat.MARKDOWN, temperature=0.0)
    pipeline = VlmPipelineOptions(enable_remote_services=True, vlm_options=vlm)
    return DocumentConverter(
        allowed_formats=formats(bool((options or {}).get("asr_path"))),
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_cls=VlmPipeline,
                                                         pipeline_options=pipeline),
                        InputFormat.IMAGE: ImageFormatOption(pipeline_cls=VlmPipeline,
                                                             pipeline_options=pipeline),
                        **media_options(options or {})})


# Returns: Its OCR options for ``engine`` (its CLI's --ocr-engine) in languages ``lang``
#   ("deu+eng", or "" for the engine's own default), OCR of every page when ``force``, with
#   the engine's own ``more`` options (its CLI's --ocr-option KEY=VALUE: {"psm": "6"}).
def ocr_options(engine: str, lang: str, force: bool, more: dict | None = None):
    from docling.datamodel import pipeline_options as po

    kw = {**({"lang": lang.split("+")} if lang else {}), "force_full_page_ocr": force,
          **(more or {})}
    tessdata = os.environ.get("TESSDATA_PREFIX")
    if engine == "tesseract":
        return po.TesseractOcrOptions(**kw, path=tessdata)
    if engine == "rapidocr":
        return po.RapidOcrOptions(**kw)
    if engine == "easyocr":
        return po.EasyOcrOptions(**kw)
    if engine == "auto":
        return po.OcrAutoOptions(**kw)
    if engine == "kserve_v2_ocr":
        return kserve_options(kw)
    return po.TesseractCliOcrOptions(**{"lang": ["eng"], **kw}, tesseract_cmd="tesseract",
                                     path=tessdata)


# Returns: Its KServe v2 OCR options (KserveV2OcrOptions) for the person's own server, from its
#   account's KSERVE_OCR_ variables: its address (for gRPC, its host and port, TLS for
#   https://), transport, model and version, and a bearer token and other headers (gRPC
#   metadata for gRPC, its keys lower-case), with the OCR options ``kw`` (its languages, a
#   task's ocr-option: lines).
def kserve_options(kw: dict):
    from urllib.parse import urlsplit

    from docling.datamodel.pipeline_options import KserveV2OcrOptions

    url = os.environ["KSERVE_OCR_URL"]
    transport = os.environ.get("KSERVE_OCR_TRANSPORT") or "grpc"
    headers = {}
    for pair in filter(None, (os.environ.get("KSERVE_OCR_HEADERS") or "").split(",")):
        name, _, value = pair.partition(":")
        headers[name.strip()] = value.strip()
    if os.environ.get("KSERVE_OCR_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["KSERVE_OCR_TOKEN"]
    u = urlsplit(url)
    conn: dict = {"transport": transport}
    if transport == "grpc":
        conn.update(url=u.netloc, grpc_use_tls=u.scheme == "https",
                    grpc_metadata={k.lower(): v for k, v in headers.items()})
    else:
        conn.update(url=url.rstrip("/"), headers=headers)
    if os.environ.get("KSERVE_OCR_MODEL"):
        conn["model_name"] = os.environ["KSERVE_OCR_MODEL"]
    if os.environ.get("KSERVE_OCR_MODEL_VERSION"):
        conn["model_version"] = os.environ["KSERVE_OCR_MODEL_VERSION"]
    return KserveV2OcrOptions(**{**conn, **kw})


# Returns: Its ASR options for model ``name`` (its CLI's --asr-model: "whisper_tiny",
#   "whisper_distil_small_en_native", "whisper_tiny_transformers", "granite_speech_5_0_2b"...)
#   as its CLI resolves them on this computer (docling/cli/main.py _resolve_asr_options, the
#   CPU), with its CLI's --asr-language for a Transformers model and --asr-timestamps and
#   --asr-speakers for Granite Speech Plus, from ``options``.
def asr_options(name: str, options: dict | None = None):
    from docling.cli.main import _resolve_asr_options
    from docling.datamodel.asr_model_specs import AsrModelType
    from docling.datamodel.pipeline_options_asr_model import (
        InlineAsrMlxAudioOptions,
        InlineAsrTransformersOptions,
    )

    options = options or {}
    asr = _resolve_asr_options(AsrModelType(name), "cpu").model_copy(deep=True)
    if isinstance(asr, (InlineAsrMlxAudioOptions, InlineAsrTransformersOptions)):
        asr = asr.model_copy(update={"language": options.get("asr_language")})
        if asr.model_family == "granite_plus":
            asr = asr.model_copy(update={
                "word_timestamps": options.get("asr_timestamps", True),
                "speaker_attribution": options.get("asr_speakers", True)})
    return asr


# Returns: Docling's DocumentConverter for its formats, PDFs on its standard pipeline with its
#   pinned layout and table models on the CPU (or its GPU: device) and the OCR engine of ``options`` in ``lang``
#   ("deu+eng"), its enrichment models ``options`` names, picture images when ``pictures``,
#   nothing remote (but the run's model for its picture descriptions with ``describe``) and no
#   plugin from outside; audio and video on its ASR and video pipelines when ``options``
#   gives an ASR model's folder (asr_path).
def converter(lang: str = "eng", options: dict | None = None, pictures: bool = False,
              describe: str = ""):
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        PdfPipelineOptions,
        TableFormerMode,
        TableStructureOptions,
    )
    from docling.document_converter import (
        DocumentConverter,
        ImageFormatOption,
        PdfFormatOption,
    )

    options = options or {}
    ocr = options.get("ocr", "on")
    tables = options.get("tables", "accurate")
    enrich = set(options.get("enrich") or ())
    accelerator = AcceleratorOptions(device=device(), num_threads=4)
    pdf = PdfPipelineOptions(
        artifacts_path=os.environ["DOCLING_ARTIFACTS_PATH"],
        # Remote services only for its KServe v2 OCR, the person's own server.
        enable_remote_services=options.get("ocr_engine") == "kserve_v2_ocr",
        allow_external_plugins=False,
        accelerator_options=accelerator,
        do_ocr=ocr != "off",
        ocr_options=ocr_options(options.get("ocr_engine") or "tesseract_cli", lang,
                                ocr == "force", options.get("ocr_options")),
        do_table_structure=True,
        table_structure_options=TableStructureOptions(
            mode=TableFormerMode.FAST if tables == "fast" else TableFormerMode.ACCURATE),
        do_code_enrichment="code" in enrich, do_formula_enrichment="formula" in enrich,
        do_picture_classification="picture-classes" in enrich, do_picture_description=False,
        generate_page_images=False, generate_picture_images=pictures or bool(describe))
    if describe:
        from docling.datamodel.pipeline_options import PictureDescriptionApiOptions

        # Its pictures described by the run's model, at Haskap's proxy (its Chat Completions),
        # with the grant token; one at a time, each waited for as long as the proxy waits.
        pdf.enable_remote_services = True
        pdf.do_picture_description = True
        pdf.picture_description_options = PictureDescriptionApiOptions(
            url=os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            params={"model": describe, "max_tokens": 400},
            timeout=float(os.environ.get("HASKAP_DOCLING_WAIT") or 120), concurrency=1)
    format_options = {InputFormat.PDF: PdfFormatOption(pipeline_options=pdf),
                      InputFormat.IMAGE: ImageFormatOption(pipeline_options=pdf)}
    format_options.update(media_options(options))
    return DocumentConverter(allowed_formats=formats(bool(options.get("asr_path"))),
                             format_options=format_options)


# Returns: Its format options for audio and video when ``options`` gives an ASR model's folder
#   (asr_path), else none: its ASR pipeline on the pinned checkpoint of the ASR model it names
#   (its artifacts path: that checkpoint's folder), as its CLI sets it up; video by its video
#   pipeline with the same ASR model (its transcript and frames, sampled at a fixed interval
#   or by scene changes), with speaker diarization when asked (its CLI's --video-diarization:
#   Resemblyzer).
def media_options(options: dict) -> dict:
    if not options.get("asr_path"):
        return {}
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        AsrPipelineOptions,
        VideoPipelineOptions,
    )
    from docling.document_converter import AudioFormatOption, VideoFormatOption
    from docling.pipeline.asr_pipeline import AsrPipeline
    from docling.pipeline.video_pipeline import VideoPipeline
    from docling.utils.video_frame_sampling import VideoFrameSamplingMode

    accelerator = AcceleratorOptions(device=device(), num_threads=4)
    asr = asr_options(options.get("asr_model") or "whisper_tiny", options)
    # A Transformers model by its name from Hugging Face's cache (offline), as with no
    # artifacts path (nor DOCLING_ARTIFACTS_PATH, which its PDF pipeline is given itself);
    # the others from their checkpoint's folder.
    where = None if options.get("asr_hub") else options["asr_path"]
    if where is None:
        from docling.datamodel.settings import settings

        settings.artifacts_path = None
    audio = AsrPipelineOptions(accelerator_options=accelerator, asr_options=asr,
                               allow_external_plugins=False, enable_remote_services=False,
                               artifacts_path=where)
    video = VideoPipelineOptions(accelerator_options=accelerator,
                                 asr_options=asr.model_copy(deep=True),
                                 enable_diarization=bool(options.get("video_diarization")),
                                 artifacts_path=where)
    if options.get("video_sampling_mode") == "scene":
        video.frame_sampling_mode = VideoFrameSamplingMode.SCENE_CHANGE
        video.cuts_per_minute = options.get("video_cuts_per_minute") or None
        video.scene_change_prominence = options.get("video_prominence") or None
    elif options.get("video_frame_interval"):
        video.frame_sampling_mode = VideoFrameSamplingMode.FIXED_INTERVAL
        video.frame_interval_seconds = options["video_frame_interval"]
    return {InputFormat.AUDIO: AudioFormatOption(pipeline_cls=AsrPipeline,
                                                 pipeline_options=audio),
            InputFormat.VIDEO: VideoFormatOption(pipeline_cls=VideoPipeline,
                                                 pipeline_options=video)}


# Why nothing came back from the person's Docling Serve server (they said no, or it could not).
class Unsent(Exception):
    pass


# What the person's own Docling Serve server made of ``sources`` (files and web addresses), asked for
# once, all together, with ``settings`` ({"options": a ConvertDocumentsOptions' fields,
# "timeout"}): as Docling's converter gives each result (haskap_docling_service.Relay).
class Served:

    # Errors: Unsent; ValueError for an option Docling's client does not have.
    def __init__(self, settings: dict, sources: list) -> None:
        from docling.datamodel.service.options import ConvertDocumentsOptions
        from haskap_docling_service import Relay

        options = ConvertDocumentsOptions(**settings["options"])
        try:
            with Relay(job_timeout=settings["timeout"]) as client:
                got = list(client.convert_all(source=sources, options=options))
        except RuntimeError as exc:
            raise Unsent(str(exc)) from exc
        self.results = dict(zip(map(str, sources), got, strict=True))

    # Returns: The result of ``source``.
    def convert(self, source, **_how):
        return self.results[str(source)]


# Returns: Its chunker for ``spec`` ({"type": "hybrid" or "hierarchical", "max_tokens": n}), as
#   its CLI makes it for --to chunks: HybridChunker with its tokenizer (HASKAP_DOCLING_TOKENIZER:
#   a pinned one's folder, or the Hugging Face model it names, fetched by its own client), its
#   chunk size the given one or the tokenizer's own (its sentence_bert_config.json
#   max_seq_length, which its HuggingFaceTokenizer reads; without one it must be given, as
#   there).
def chunker(spec: dict):
    from docling_core.transforms.chunker.hierarchical_chunker import HierarchicalChunker
    from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
    from docling_core.transforms.chunker.tokenizer.huggingface import (
        HuggingFaceTokenizer,
    )

    if spec.get("type") == "hierarchical":
        return HierarchicalChunker()
    name = os.environ["HASKAP_DOCLING_TOKENIZER"]
    most = spec.get("max_tokens")
    folder = Path(name)
    if folder.is_dir() and not most:
        config = folder / "sentence_bert_config.json"
        if not config.is_file():
            raise RuntimeError("max_tokens could not be determined automatically; please set "
                               "explicitly (a chunks-max-tokens: line).")
        most = int(json.loads(config.read_text(encoding="utf-8"))["max_seq_length"])
    return HybridChunker(tokenizer=HuggingFaceTokenizer.from_pretrained(
        model_name=str(folder) if folder.is_dir() else name, max_tokens=most))


# Writes the chunks of ``doc`` (named ``name``) by ``chunks`` to ``path``, one JSON record a
# line, as its CLI's --to chunks does (ChunkedDocumentResultItem).
def save_chunks(chunks, doc, name: str, path: Path) -> None:
    from docling.datamodel.service.responses import ChunkedDocumentResultItem
    from docling_core.transforms.chunker.hybrid_chunker import HybridChunker

    with path.open("w", encoding="utf-8") as fp:
        for i, chunk in enumerate(chunks.chunk(dl_doc=doc)):
            pages = sorted({prov.page_no for item in chunk.meta.doc_items for prov in item.prov})
            metadata = ({"origin": chunk.meta.origin.model_dump(mode="json")}
                        if chunk.meta.origin else {})
            text = chunks.contextualize(chunk)
            record = ChunkedDocumentResultItem(
                filename=name, chunk_index=i, text=text, raw_text=chunk.text,
                num_tokens=(chunks.tokenizer.count_tokens(text)
                            if isinstance(chunks, HybridChunker) else None),
                headings=chunk.meta.headings, captions=chunk.meta.captions,
                doc_items=[item.self_ref for item in chunk.meta.doc_items], page_numbers=pages,
                metadata=metadata)
            fp.write(json.dumps(record.model_dump(mode="json"), ensure_ascii=False) + "\n")


# Returns: The path under documents/ a URL's document is written at: web/<its host>/<its path>
#   (each part made safe for a file name; "index" for a path that ends in a slash).
def web_name(url: str) -> str:
    from urllib.parse import urlsplit

    u = urlsplit(url)
    parts = [p for p in u.path.split("/") if p not in ("", ".", "..")] or ["index"]
    if u.path.endswith("/") and u.path != "/":
        parts.append("index")
    safe = [re.sub(r"[^\w.-]+", "_", p)[:120] for p in [u.netloc or "host", *parts]]
    return "/".join([WEB, *safe])


# Says ``words`` of the step it is at, for the run's live graph (the manifest's signals).
def _say(words: str) -> None:
    print("Haskap: " + words, flush=True)


# Has Docling's own stages say when each begins (tables: once it found one), once for each
#   document; ``enriches`` when the run asks for its enrichment, ``media`` when it reads audio and
#   video. What they do, and what they return, is their own.
# Returns: What begins a new document.
def tell_stages(enriches: bool, media: bool):
    import contextlib
    import functools
    import importlib

    said: set[str] = set()

    # Wraps method ``name`` of class ``cls`` in docling's module ``module`` to say ``words`` the
    # first time, as it begins (when ``goes`` is true of its object), or once ``found`` is true of
    # what it gives.
    def told(module: str, cls: str, name: str, words: str, found=None, goes=None) -> None:
        # (A build without that stage is not followed there.)
        with contextlib.suppress(ImportError, AttributeError):
            owner = getattr(importlib.import_module("docling." + module), cls)
            call = getattr(owner, name)

            @functools.wraps(call)
            def run(*args, **kw):
                if found is None and words not in said and (goes is None or goes(args[0])):
                    said.add(words)
                    _say(words)
                got = call(*args, **kw)
                if found is not None and words not in said and found(got):
                    said.add(words)
                    _say(words)
                return got
            setattr(owner, name, run)

    pdf = ("pipeline.standard_pdf_pipeline", "StandardPdfPipeline")
    told(*pdf, "_build_document", "reading the pages")
    told("pipeline.vlm_pipeline", "VlmPipeline", "_build_document", "reading the pages")
    told("models.base_ocr_model", "BaseOcrModel", "get_ocr_rects", "reading text with OCR",
         found=bool)
    told("models.stages.layout.layout_object_detection_model", "LayoutObjectDetectionModel",
         "predict_layout", "finding each page's regions")
    told("models.stages.table_structure.table_structure_model", "TableStructureModel",
         "predict_tables", "working out the tables",
         found=lambda got: isinstance(got, list | tuple)
         and any(getattr(p, "table_map", None) for p in got))
    told(*pdf, "_assemble_document", "putting the document together")
    if enriches:
        told("pipeline.base_pipeline", "BasePipeline", "_enrich_document", "enriching the document",
             goes=lambda pipe: any(getattr(m, "enabled", True)
                                   for m in getattr(pipe, "enrichment_pipe", ())))
    told("pipeline.simple_pipeline", "SimplePipeline", "_build_document",
         "reading the document's own structure")
    if media:
        told("pipeline.asr_pipeline", "AsrPipeline", "_build_document", "writing down what is said")
        told("pipeline.video_pipeline", "VideoPipeline", "_build_document",
             "writing down what is said")
    return said.clear


# Converts each document under ``src`` (and each URL its options name) into
# ``out``/documents/<its path>.md and .json (and the other outputs asked for) and writes
# ``out``/conversion.json (each document: its path, status, pages, outputs, errors).
# Returns: The exit code (see the header).
def convert(src: Path, out: Path) -> int:
    from docling.datamodel.base_models import ConversionStatus
    from docling_core.types.doc import ImageRefMode

    lang = os.environ.get("HASKAP_DOCLING_OCR_LANG") or ""
    options = json.loads(os.environ.get("HASKAP_DOCLING_OPTIONS") or "{}")
    served = os.environ.get("HASKAP_DOCLING_SERVE") or ""
    # (Their server reads audio and video with a speech model of its own.)
    media = bool(options.get("asr_path") or served)
    found: list[tuple[str, object, str]] = [
        (p.relative_to(src).as_posix(), p, p.relative_to(src).as_posix())
        for p in documents_in(src, media)]
    found += [(url, url, web_name(url)) for url in options.get("urls") or ()]
    rows: list[dict] = []
    outputs = [o for o in (os.environ.get("HASKAP_DOCLING_OUTPUTS") or "md,json").split(",")
               if o in OUTPUTS]
    mode = {"embedded": ImageRefMode.EMBEDDED, "referenced": ImageRefMode.REFERENCED}.get(
        os.environ.get("HASKAP_DOCLING_IMAGES") or "", ImageRefMode.PLACEHOLDER)
    vlm = os.environ.get("HASKAP_DOCLING_VLM") or ""
    try:
        conv = (Served(json.loads(served), [source for _label, source, _rel in found]) if served else
                vlm_converter(vlm, options) if vlm else
                converter(lang, options, mode != ImageRefMode.PLACEHOLDER,
                          os.environ.get("HASKAP_DOCLING_DESCRIBE") or "")) if found else None
        unmade = ""
    except Unsent as exc:
        conv, unmade = None, str(exc)
    except (ValueError, TypeError, ImportError, FileNotFoundError) as exc:
        # Options it does not take (an ocr-option: line's), or a model it cannot load: each
        # document is named as not converted, with why.
        conv, unmade = None, f"{type(exc).__name__}: {exc}"[:500]
    chunks, unchunked = None, ""
    if "chunks" in outputs and found:
        try:
            chunks = chunker(options.get("chunks") or {})
        except (OSError, ValueError, RuntimeError) as exc:
            # A tokenizer it cannot load (or whose chunk size it cannot tell): each document
            # is named as not chunked, with why.
            unchunked = f"chunks: {type(exc).__name__}: {exc}"[:500]
    pages = options.get("pages")
    begin = tell_stages(bool(options.get("enrich") or os.environ.get("HASKAP_DOCLING_DESCRIBE")),
                        media) if conv is not None and not served else lambda: None
    for label, source, rel in found:
        row: dict = {"document": label, "status": "failure", "outputs": [], "errors": []}
        rows.append(row)
        if conv is None:
            row["errors"].append(unmade)
            continue
        begin()
        if isinstance(source, str) and not served:
            _say(f"fetching {label}")
        try:
            res = conv.convert(source, raises_on_error=False,
                               **({"page_range": tuple(pages)} if pages else {}))
        except Exception as exc:  # noqa: BLE001 - said in the document's row
            row["errors"].append(f"{type(exc).__name__}: {exc}"[:500])
            continue
        row["status"] = str(getattr(res.status, "value", res.status))
        row["errors"] = [str(getattr(e, "error_message", e))[:500] for e in res.errors]
        row["pages"] = len(res.pages) if res.pages else None
        if res.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
            continue
        target = out / DOCUMENTS / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        made = []
        if set(outputs) != {"chunks"}:
            _say(f"saving {label}")
        for fmt in outputs:
            path_out = target.with_name(target.name + "." + OUTPUTS[fmt])
            doc = res.document
            if fmt == "md":
                doc.save_as_markdown(path_out, image_mode=mode)
            elif fmt == "json":
                doc.save_as_json(path_out, image_mode=mode)
            elif fmt == "html":
                doc.save_as_html(path_out, image_mode=mode)
            elif fmt == "doctags":
                doc.save_as_doctags(path_out)
            elif fmt == "yaml":
                doc.save_as_yaml(path_out, image_mode=mode)
            elif fmt == "chunks":
                if chunks is None:
                    row["errors"].append(unchunked)
                    continue
                _say(f"splitting {label} into chunks")
                save_chunks(chunks, doc, Path(rel).name, path_out)
            else:
                path_out.write_text(doc.export_to_text(), encoding="utf-8")
            made.append(path_out)
        row["outputs"] = [p.relative_to(out).as_posix() for p in made]
    done = [r for r in rows if r["outputs"]]
    summary = {"converted": len(done), "documents": len(rows),
               "formats": [f.value for f in formats(media)], "outputs": outputs,
               "pdf_pipeline": "your Docling Serve server's" if served else
               "vlm (the run's model)" if vlm else
               f"standard (layout, tables, {options.get('ocr_engine') or 'tesseract_cli'} OCR)",
               "ocr_language": lang or "(the engine's default)",
               **({"enrich": options["enrich"]} if options.get("enrich") else {}),
               **({"asr_model": options.get("asr_model")} if media and not served else {}),
               "results": rows}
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
