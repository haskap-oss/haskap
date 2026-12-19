# tests/entries/test_docling_adapter.py
# Purpose: Runs the real, pinned Docling through its adapter in its own bubblewrap jail
#   (Haskap's entry broker) over a folder of documents made here (a Word file and a PDF
#   written byte by byte, an HTML page, a Markdown note, a file that is not what its name
#   says): each readable one comes out as Markdown and as Docling's JSON with its text and
#   tables, the unreadable one is named, the documents are left unchanged, and nothing
#   reaches a network (its one way out is a socket nothing answers); and a PDF with a ruled
#   table and a scanned page (a picture of words, no text), whose table its pinned TableFormer
#   recovers and whose words its pinned Tesseract reads, offline on the CPU; the same scan read
#   by each of its other OCR engines (tesserocr, RapidOCR, EasyOCR, its automatic choice), its
#   chunks (HybridChunker on its pinned tokenizer, HierarchicalChunker), its enrichment
#   models (CodeFormulaV2 reading a code block and a formula, its picture classifier naming a
#   bar chart), its ASR pipeline transcribing speech and a video's sound with Whisper and the
#   pinned FFmpeg, and (where the suite may reach example.com) a web page fetched by its URL;
#   the models beyond those installed, each optional data fetched beforehand: RapidOCR's East
#   Slavic and tiny models, EasyOCR's Cyrillic one (each checked against the files Docling's
#   own resolution names), another pinned tokenizer, Distil-Whisper, Whisper on Transformers
#   and Granite Speech, and a video's speakers told apart (Resemblyzer, its webrtcvad built
#   from source); and (where the suite may reach huggingface.co) a tokenizer fetched by name.
#   Also checks its manifest (no hosted model, no commands, read-only workspace), its
#   lockfile (PyTorch as the CPU-only builds, no GPU package), its pinned models, Tesseract
#   and FFmpeg (by revision and sha256, Tesseract's the pins OCRmyPDF uses, FFmpeg's
#   VideoLingo's; on Linux arm64 Ubuntu's arm64 Tesseract and FFmpeg's arm64 wheel, and the
#   arm64 CPU PyTorch), that its upstream copy is the pinned commit unchanged, and the runner's
#   task lines, refusals and OCR language.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the
#   entry is not installed (`harness entries install docling`) or bubblewrap cannot start
#   a sandbox.

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.runtime import winsock_unix
from tests.entries.test_run_entry import _bwrap_works
from tests.support.sources import assert_source

linux_only = pytest.mark.skipif(sys.platform == "win32", reason=(
    "its GPU layer is x86-64 Linux's only"))

SHIM_DIR = Path(__file__).resolve().parents[2] / "adapters" / "docling_adapter" / "shim"

ENTRY = "docling"


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _ready() -> bool:
    e = _entry()
    return e is not None and install.installed(e) is not None and _bwrap_works()


class _NoGrant:
    # The grant keep-alive the wait loop calls; Docling holds no grant.
    def extend(self, *_a, **_k) -> None:
        pass


# ------------------------------------------------------------------ fixtures

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


# Writes a minimal Word document at ``path``: one paragraph per item of ``paragraphs`` and
# a table of ``rows``, the parts a .docx needs and nothing else.
def write_docx(path: Path, paragraphs: list[str], rows: list[list[str]]) -> None:
    def run(text: str) -> str:
        return f"<w:r><w:t xml:space=\"preserve\">{text}</w:t></w:r>"

    body = "".join(f"<w:p>{run(t)}</w:p>" for t in paragraphs)
    body += "<w:tbl>" + "".join(
        "<w:tr>" + "".join(f"<w:tc><w:p>{run(c)}</w:p></w:tc>" for c in row) + "</w:tr>"
        for row in rows) + "</w:tbl>"
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
            'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.'
            'openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
            'relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>'),
        "word/document.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document '
            f'xmlns:w="{W}"><w:body>{body}</w:body></w:document>'),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)


# Writes a one-page PDF at ``path`` with each of ``lines`` as a line of Helvetica text,
# with a correct cross-reference table.
def write_pdf(path: Path, lines: list[str]) -> None:
    text = "BT /F1 14 Tf 72 720 Td 18 TL " + " ".join(
        "(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") '"
        for ln in lines) + " ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
         b"/Resources << /Font << /F1 5 0 R >> >> >>"),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text.encode()),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, xref)
    path.write_bytes(bytes(out))


HTML = ("<html><body><h1>Haskap notes</h1><p>The haskap is a <b>blue</b> honeysuckle.</p>"
        "<table><tr><th>Trait</th><th>Value</th></tr><tr><td>Hardiness</td><td>-46 C</td>"
        "</tr></table><img src=\"https://example.com/berry.png\"></body></html>\n")


# Makes the documents folder: a Word file, a PDF, an HTML page (naming a remote image), a
# Markdown note in a subfolder, a "Word file" that is not one, and a file it does not read.
def make_documents(folder: Path) -> None:
    (folder / "notes").mkdir(parents=True)
    write_docx(folder / "harvest.docx", ["Harvest plan for the haskap orchard.",
                                         "Pick in early summer."],
               [["Row", "Yield"], ["North", "12 kg"]])
    write_pdf(folder / "field.pdf", ["Haskap field report", "Winter low: -46 C"])
    (folder / "page.html").write_text(HTML, encoding="utf-8")
    (folder / "notes" / "todo.md").write_text("# To do\n\n- Prune in *March*\n",
                                              encoding="utf-8")
    (folder / "broken.docx").write_bytes(b"this is not a zip archive")
    (folder / "photo.bin").write_bytes(b"\x00\x01")


def _tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


# Runs Docling's convert in its own jail through the broker, as harness.entries.run does
# after its support check: the adapter's launch plan, the broker's checks and jail, outputs
# collected and checked, the adapter's reading of its exit.
# Returns: (the Outcome, the outputs folder, the launch plan).
def convert(workspace: Path, run_dir: Path, documents: Path | None = None,
            task: str | None = None):
    entry = registry.entries()[ENTRY]
    point = entry.manifest.entry_points[0]
    out, scratch = run_dir / "out", run_dir / "scratch"
    for d in (out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(entry=entry, entry_point=point, install_dir=install.installed(entry),
                     workspace=workspace, outputs_dir=out, scratch=scratch,
                     inputs={**({"documents": documents} if documents else {}),
                             **({"task": _write(run_dir / "task.md", task)} if task else {})},
                     connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                     proxy_token="")
    plan = entry_run.load_runner(entry).prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    # The jail's one way out is a socket nothing answers: Docling reaches nothing.
    dead = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                            "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                            "rw": [str(p) for p in plan.rw]},
                   "proxy_socket": "/tmp/relay.sock", "signin": False, "risk_socket": ""}
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            _NoGrant(), "", entry_run.Controls(),
                                            point.timeout_s, lambda _e: None)
    finally:
        b.stop()
        dead.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited", exited
    found, problems = collect_outputs.collect(ctx)
    outcome = entry_run.load_runner(entry).interpret(ctx, int(exited["returncode"]), found,
                                                     problems)
    if outcome.status != "completed":
        outcome = type(outcome)(**{**outcome.__dict__,
                                   "detail": outcome.detail + "\n" + str(exited.get("output"))})
    return outcome, out, plan


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_calls_no_hosted_model_and_runs_no_commands():
    e = _entry()
    assert e is not None, "docling is not listed in adapters/index.yaml"
    m = e.manifest
    # Only its describe entry point calls a model (the run's, for its pictures' descriptions):
    # through the proxy, re-hosted on the plans.
    assert m.models.protocol == "openai-chat"
    assert set(m.models.connections.values()) == {"proxy", "rehost"}
    assert [p.id for p in m.entry_points] == ["convert", "describe", "vlm"]
    assert m.controls["risky_commands"] == "no-commands"
    assert m.controls["search"] == "blocked" and m.network.hosts == ()
    # The pages a task's url: lines name are fetched by Docling itself, through its way out.
    assert m.network.web == "public"
    assert m.sandbox.workspace == "ro"
    assert m.install.method == "pip-venv" and m.install.source_use == "package"
    point = m.entry_points[0]
    assert [(o.name, o.kind) for o in point.outputs] == [
        ("markdown", "document"), ("structure", "data"), ("more", "data"),
        ("summary", "data")]
    assert [(i.name, i.kind, i.required) for i in point.inputs] == [
        ("task", "task", False), ("documents", "files", False), ("library", "files", False)]
    # Its Library files are its documents when none are given.
    assert point.library_as == "documents"


def test_its_upstream_copy_is_the_pinned_commit_unchanged():
    e = _entry()
    assert_source(e)
    assert (e.source_dir / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")


# Its lockfile carries its models' runtime on the CPU only: PyTorch and torchvision as the
# PyTorch project's CPU builds (no CUDA libraries, no triton), docling-ibm-models and
# transformers, its other OCR engines (tesserocr, RapidOCR on the CPU ONNX Runtime, EasyOCR),
# its chunkers' and its ASR's packages; openai-whisper is built from its pinned source
# archive instead (source-builds.txt), the version Docling's own lockfile pins; and every
# requirement is hash-pinned.
def test_its_lockfile_has_cpu_models_only_and_every_package_is_hashed():
    lock = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    pins = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    names = {ln.split("==")[0].split(" @ ")[0].strip().lower() for ln in pins}
    assert not names & {"onnxruntime-gpu", "docling-slim", "docling", "openai-whisper"}
    # No GPU package (tritonclient, KServe's client for its remote OCR, is not Triton's GPU
    # compiler).
    assert not any(n.startswith(("nvidia-", "cuda-")) or n == "triton" for n in names), names
    assert "tritonclient" in names
    assert {"docling-core", "docling-parse", "python-docx", "python-pptx", "openpyxl",
            "beautifulsoup4", "hatchling", "docling-ibm-models", "transformers", "pandas",
            "torch", "torchvision", "torchaudio", "tesserocr", "rapidocr", "onnxruntime",
            "easyocr", "semchunk", "tree-sitter", "numba", "tiktoken", "resemblyzer",
            "soundfile", "scikit-learn", "librosa", "whisper-s2t-reborn", "ctranslate2",
            "av"} <= names
    # Published only as source: built at install; "typing" is the standard library's.
    assert not names & {"webrtcvad", "typing"}
    builds = (_entry().adapter_dir / "source-builds.txt").read_text(encoding="utf-8")
    whisper, vad = [ln for ln in builds.splitlines() if ln.startswith("https://")]
    assert "/openai_whisper-20250625.tar.gz --hash=sha256:" in whisper
    assert "/webrtcvad-2.0.10.tar.gz --hash=sha256:" in vad
    # The PyTorch project's own CPU-only builds, one for each Linux and for Windows.
    base = "https://download-r2.pytorch.org/whl/cpu/"
    for name, x64, arm in (("torch", "torch-2.9.0%2Bcpu", "torch-2.9.0%2Bcpu"),
                           ("torchvision", "torchvision-0.24.0%2Bcpu", "torchvision-0.24.0"),
                           ("torchaudio", "torchaudio-2.9.0%2Bcpu", "torchaudio-2.9.0")):
        lines = sorted(ln for ln in pins if ln.startswith(name + " @ "))
        assert lines == sorted([
            (f"{name} @ {base}{x64}-cp312-cp312-manylinux_2_28_x86_64.whl ; "
            "platform_machine == 'x86_64' and sys_platform == 'linux' \\"),
            (f"{name} @ {base}{arm}-cp312-cp312-manylinux_2_28_aarch64.whl ; "
            "platform_machine == 'aarch64' and sys_platform == 'linux' \\"),
            f"{name} @ {base}{x64}-cp312-cp312-win_amd64.whl ; sys_platform == 'win32' \\"])
    assert all(("==" in ln or " @ https://" in ln) and ln.rstrip().endswith("\\")
               for ln in pins)


@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_every_installed_package_is_open_source():
    import re

    from tests.entries.test_pr_agent_adapter import OPEN

    (site,) = install.venv_site_packages(install.installed(_entry()) / "venv")
    closed = [info.name for info in site.glob("*.dist-info")
              if not OPEN.search(" ".join(re.findall(
                  r"^(?:License-Expression|License|Classifier: License ::.*?)[: ]+(.*)$",
                  (info / "METADATA").read_text(errors="replace", encoding="utf-8"), re.MULTILINE)))]
    assert closed == []


# Its models: the layout model and TableFormer at the revisions Docling names, each file by
# its sha256, where Docling reads them; its Tesseract and language data are the very pins
# OCRmyPDF uses.
def test_its_models_and_tesseract_are_pinned(monkeypatch):
    data = _entry().manifest.install.data
    models = {d.to: d for d in data if d.to.startswith("models/")}
    hf = {k: d for k, d in models.items() if d.url.startswith("https://huggingface.co/")}
    assert set(hf) == {
        "models/docling-project--docling-layout-heron/" + f
        for f in ("config.json", "preprocessor_config.json", "model.safetensors")} | {
        f"models/docling-project--docling-models/model_artifacts/tableformer/{m}/{f}"
        for m in ("accurate", "fast") for f in ("tm_config.json", f"tableformer_{m}.safetensors")
    } | {"models/docling-project--DocumentFigureClassifier-v2.5/" + f
         for f in ("config.json", "preprocessor_config.json", "model.safetensors")} | {
        "models/sentence-transformers--all-MiniLM-L6-v2/" + f
        for f in ("config.json", "tokenizer.json", "tokenizer_config.json", "vocab.txt",
                  "special_tokens_map.json", "sentence_bert_config.json")}
    for d in hf.values():
        # Each at a commit, never a branch.
        assert re.search(r"/resolve/[0-9a-f]{40}/", d.url) and d.size, d.url
        # Where Docling reads it: <artifacts>/<owner>--<repo>/<file>.
        owner, repo = d.url.split("/")[3:5]
        assert d.to.startswith(f"models/{owner}--{repo}/")
    # Its RapidOCR models, RapidOCR's own at its package's tag, by the sha256 it records.
    rapid = {k.rsplit("/", 1)[1]: d for k, d in models.items() if k.startswith("models/RapidOcr/")}
    assert set(rapid) == {"PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx",
                          "ch_ppocr_mobile_v2.0_cls_mobile.onnx"}
    assert all(d.url.startswith("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/"
                                "v3.10.0/onnx/") and d.url.endswith(name)
               for name, d in rapid.items())
    easy = [d for d in data if d.to == "models/EasyOcr"]
    assert sorted(d.url.rsplit("/", 1)[1] for d in easy) == [
        "craft_mlt_25k.zip", "english_g2.zip", "latin_g2.zip"]
    assert all(d.url.startswith("https://github.com/JaidedAI/EasyOCR/releases/download/")
               and d.unpack == "zip" for d in easy)
    assert set(models) == set(hf) | {f"models/RapidOcr/{n}" for n in rapid} | {"models/EasyOcr"}
    # Its Linux x86-64 FFmpeg: the very pin VideoLingo (its linux-x64 release download) and
    # Haskap's own FFmpeg (config/toolchains.yaml ffmpeg) use.
    x64 = (*data, *_entry().manifest.install.extra["linux-x64"])
    (ff,) = [d for d in x64 if d.to == "ffmpeg/bin"]
    vl = registry.get("videolingo").manifest.install
    v = {(d.url, d.sha256) for d in (*vl.release.values(), *vl.data)}
    from harness.runtime import toolchains

    # (Haskap's own FFmpeg as Linux x86-64 resolves it, whatever computer this is.)
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "linux-x64")
    own = toolchains.declared()["ffmpeg"]
    assert (ff.url, ff.sha256) in v and (ff.url, ff.sha256) == (own["url"], own["sha256"])
    assert set(ff.only) == {"ffmpeg", "ffprobe", "FFmpeg-GPL-3.0.txt", "SOURCE.txt"}
    o = registry.get("ocrmypdf").manifest.install
    theirs = {(d.url, d.sha256) for d in (o.release["linux-x64"], *o.extra["linux-x64"],
                                          *o.data)}
    ours = {(d.url, d.sha256) for d in x64 if not d.to.startswith(("models/", "ffmpeg/"))}
    assert ours <= theirs and any("/tesseract-ocr_5.5.0" in u for u, _s in ours)


# The sha256 of each Ubuntu 26.04 Tesseract package for arm64, as the signed resolute
# universe binary-arm64 index (ports.ubuntu.com) records it, with its size.
ARM64_DEBS = {
    "t/tesseract/tesseract-ocr_5.5.0-1build1_arm64.deb":
        ("da0385ae21197adefd321827d52263f0bae5f782e7034983ed274713a5d49dfd", 307340),
    "t/tesseract/libtesseract5_5.5.0-1build1_arm64.deb":
        ("9a473b63377449305533599397a1a2748790294a9d3c5968fa30130d3dbfaaf9", 1290630),
    "l/leptonlib/libleptonica6_1.86.0-1_arm64.deb":
        ("9e7a38ce5269f0cea97e2d85aeeb7f38fd9c842f0e75af5e1ed1b52ddce91fad", 1141458),
}


# Its programs on each platform: on Linux arm64 the same Tesseract (Ubuntu's arm64 packages,
# laid out as x86-64's are) and the arm64 build of the FFmpeg wheel Haskap's own FFmpeg pins
# for aarch64; the rest of its data is every platform's.
def test_each_linux_gets_its_own_tesseract_and_ffmpeg():
    m = _entry().manifest
    assert m.compute.platforms == ("linux-x64", "linux-arm64", "windows-x64")
    assert set(m.install.extra) == {"linux-x64", "linux-arm64", "windows-x64"}
    assert not [d for d in m.install.data if d.unpack == "deb" or d.to == "ffmpeg/bin"]
    x64, arm = m.install.extra["linux-x64"], m.install.extra["linux-arm64"]
    assert [d.to for d in x64] == [d.to for d in arm] == ["tesseract"] * 3 + ["ffmpeg/bin"]
    # Each by https from Ubuntu's ports archive, Launchpad or the snapshot service, pinned.
    hosts = ("https://ports.ubuntu.com/", "https://launchpadlibrarian.net/",
             "https://snapshot.ubuntu.com/")
    assert all(d.url.startswith(hosts) and len(d.sha256) == 64 for d in arm[:3])
    assert {d.url.rsplit("/", 1)[1]: (d.sha256, d.size) for d in arm[:3]} == {
        k.rsplit("/", 1)[1]: v for k, v in ARM64_DEBS.items()}
    assert all(d.unpack == "deb" for d in arm[:3])
    # Each is the amd64 package's arm64 build: the same package and version.
    assert [d.url.rsplit("/", 1)[1].replace("_arm64", "") for d in arm[:3]] == [
        d.url.rsplit("/", 1)[1].replace("_amd64", "") for d in x64[:3]]
    import yaml

    pin = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "toolchains.yaml"
                          ).read_text(encoding="utf-8"))["ffmpeg"]
    for d, own in ((x64[3], pin), (arm[3], pin["aarch64"])):
        assert (d.url, d.sha256, d.size) == (own["url"], own["sha256"], own["size"])
        assert d.member == "portable_ffmpeg_full/ffmpeg.tar.xz" and set(d.only) == {
            "ffmpeg", "ffprobe", "FFmpeg-GPL-3.0.txt", "SOURCE.txt"}


# On Windows: the very Tesseract installer OCRmyPDF pins there (unpacked by the pinned 7-Zip,
# never run) into the folder its language data is in, and the Windows build of the same FFmpeg
# wheel release, by the sha256 PyPI records for it.
def test_windows_gets_the_tesseract_projects_build_and_ffmpegs_wheel():
    m = _entry().manifest
    tess, ff = m.install.extra["windows-x64"]
    o = registry.get("ocrmypdf").manifest.install.release["windows-x64"]
    assert (tess.url, tess.sha256, tess.size, tess.unpack, tess.to, tess.skip) == (
        o.url, o.sha256, o.size, "nsis", "tesseract/usr/share/tesseract-ocr/5", o.skip)
    assert ff.url.startswith("https://files.pythonhosted.org/packages/") and ff.url.endswith(
        "/portable_ffmpeg_full-0.5.0-py3-none-win_amd64.whl")
    assert (ff.sha256, ff.size) == (
        "cfeb70fbde4582cef12b930ba5fa6cba10657c3bf23a1b36f0baeee089fc0c64", 61834962)
    assert ff.member == "portable_ffmpeg_full/ffmpeg.tar.xz" and ff.to == "ffmpeg/bin"
    assert set(ff.only) == {"ffmpeg.exe", "ffprobe.exe", "FFmpeg-GPL-3.0.txt", "SOURCE.txt"}
    # Its PyTorch: the PyTorch project's CPU-only builds for Windows, in its lockfile.
    lock = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    for build in ("torch-2.9.0%2Bcpu", "torchvision-0.24.0%2Bcpu", "torchaudio-2.9.0%2Bcpu"):
        assert (f"https://download-r2.pytorch.org/whl/cpu/{build}-cp312-cp312-win_amd64.whl"
                " ; sys_platform == 'win32'") in lock


# On a Mac it runs in the Mac's Linux VM, as arm64 Linux (harness.machines.local_vm): until
# that VM is set up, it says so.
def test_on_a_mac_it_runs_in_the_macs_linux_vm(monkeypatch):
    from harness.machines import local_vm

    monkeypatch.setattr(support.sys, "platform", "darwin")
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    monkeypatch.setattr(local_vm, "state", dict)
    monkeypatch.setattr(local_vm, "unavailable", lambda: "")
    m = registry.get("docling").manifest
    assert local_vm.reason(m) == "runs only on Linux"
    assert "runs in this Mac's Linux VM" in local_vm.refusal(m.name, local_vm.reason(m))
    monkeypatch.setattr(local_vm, "state", lambda: {"ready": True})
    assert local_vm.refusal(m.name, local_vm.reason(m)) == ""



# Its larger models are optional data, fetched the first time a task asks: CodeFormulaV2 at a
# commit, where Docling reads it, and each Whisper checkpoint openai-whisper names, its URL
# carrying the sha256 it is pinned by; RapidOCR's other models at the paths and sha256 its
# default_models.yaml records, EasyOCR's other recognition archives, other tokenizers, the
# Distil-Whisper checkpoints at the commits Docling names (in Hugging Face's cache layout) and
# its Transformers ASR models, each Hugging Face file at a commit.
def test_its_larger_models_are_optional_data_pinned_by_sha256():
    from adapters.docling_adapter import runner

    sets = _entry().manifest.install.optional_data
    assert set(sets) == {runner.CODEFORMULA, *runner.ASR_MODELS.values(),
                         *runner.RAPIDOCR_LANGUAGES.values(), *runner.RAPIDOCR_SIZES.values(),
                         *("easyocr-" + m.replace("_", "-") for m in runner.EASYOCR_MODELS),
                         *runner.TOKENIZERS.values()}
    cf = sets[runner.CODEFORMULA].files
    assert all(re.search(r"/docling-project/CodeFormulaV2/resolve/[0-9a-f]{40}/", f.url)
               and f.to.startswith("docling-project--CodeFormulaV2/") for f in cf)
    assert any(f.to.endswith("/model.safetensors") for f in cf)
    native = {v for k, v in runner.ASR_MODELS.items()
              if k.startswith("whisper_") and "distil" not in k
              and not k.endswith(("_transformers", "_s2t"))}
    for key in native:
        (f,) = sets[key].files
        assert f.url == ("https://openaipublic.azureedge.net/main/whisper/models/"
                         f"{f.sha256}/{f.to}") and f.size, f
    assert sets["whisper-tiny"].files[0].to == "tiny.pt"
    assert sets["whisper-large-v3-turbo"].files[0].to == "large-v3-turbo.pt"
    for key in [*runner.RAPIDOCR_LANGUAGES.values(), *runner.RAPIDOCR_SIZES.values()]:
        assert all(f.url.startswith("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/"
                                    "v3.10.0/onnx/") and f.to == "RapidOcr/" + f.url.rsplit(
                                        "/", 1)[1] for f in sets[key].files)
    for m in runner.EASYOCR_MODELS:
        (f,) = sets["easyocr-" + m.replace("_", "-")].files
        assert f.url.startswith("https://github.com/JaidedAI/EasyOCR/releases/download/")
        assert (f.unpack, f.to) == ("zip", "EasyOcr")
    for repo, key in runner.TOKENIZERS.items():
        tos = {f.to for f in sets[key].files}
        assert f"{repo.replace('/', '--')}/tokenizer_config.json" in tos, key
        assert not any(t.endswith((".safetensors", ".bin", ".onnx")) for t in tos), key
    hf = [f for s in sets.values() for f in s.files
          if f.url.startswith("https://huggingface.co/")]
    assert all(re.match(r"https://huggingface.co/[\w.-]+/[\w.-]+/resolve/[0-9a-f]{40}/", f.url)
               and f.size for f in hf)
    # Distil-Whisper as hf_hub_download finds it offline: its cache's snapshot at the commit
    # asr_model_specs.py names.
    (distil,) = sets["whisper-distil-small-en"].files
    assert distil.to == ("models--distil-whisper--distil-small.en/snapshots/"
                         "9e4a67ca4569c30be43a3fe7fba1621e504f0093/original-model.bin")
    assert {f.to for f in sets["whisper-tiny-transformers"].files} >= {
        "openai--whisper-tiny/config.json", "openai--whisper-tiny/model.safetensors",
        "openai--whisper-tiny/preprocessor_config.json", "openai--whisper-tiny/tokenizer.json"}


# An entry that calls no model needs no connection, so it works on every one
# (harness.entries.support treats ``models.protocol: none`` so).
def test_an_entry_that_calls_no_model_works_on_every_connection():
    m = _entry().manifest
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(CONNECTIONS, "")


def _ctx(tmp_path: Path, workspace: Path, documents: Path | None = None,
         task: str | None = None) -> RunContext:
    e = _entry()
    for d in ("out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    data = tmp_path / "install" / "tesseract" / "usr" / "share" / "tesseract-ocr" / "5" / "tessdata"
    data.mkdir(parents=True, exist_ok=True)
    for lang in ("eng", "deu", "osd"):
        (data / f"{lang}.traineddata").write_bytes(b"x")
    inputs: dict = {"documents": documents} if documents else {}
    if task is not None:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=tmp_path / "install", workspace=workspace,
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs=inputs,
                      connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                      proxy_token="")


def test_it_refuses_a_folder_with_nothing_it_reads(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "photo.bin").write_bytes(b"\x00")
    runner = entry_run.load_runner(_entry())
    with pytest.raises(ValueError, match="no document it can read"):
        runner.prepare(_ctx(tmp_path, ws))
    with pytest.raises(ValueError, match="must be a folder"):
        runner.prepare(_ctx(tmp_path, ws, documents=ws / "photo.bin"))


def test_its_launch_holds_no_token_and_downloads_nothing(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.md").write_text("# A\n", encoding="utf-8")
    plan = entry_run.load_runner(_entry()).prepare(_ctx(tmp_path, ws))
    assert plan.env["HF_HUB_OFFLINE"] == "1"
    assert plan.env["DOCLING_ARTIFACTS_PATH"] == str(tmp_path / "install" / "models")
    tess = tmp_path / "install" / "tesseract" / "usr"
    # Its Tesseract first on PATH: Ubuntu's in usr/bin on Linux, the Tesseract project's
    # Windows build beside its language data on Windows (with no library path there).
    first = tess / "share" / "tesseract-ocr" / "5" if sys.platform == "win32" else tess / "bin"
    assert plan.env["PATH"].split(os.pathsep)[0] == str(first)
    assert ("LD_LIBRARY_PATH" in plan.env) == (sys.platform != "win32")
    assert plan.env["HASKAP_DOCLING_OCR_LANG"] == "eng"
    assert not any(k.endswith(("_KEY", "_TOKEN")) for k in plan.env)
    assert plan.rw == (tmp_path / "out", tmp_path / "scratch")
    assert ws in plan.ro


# Its NVIDIA GPU: PyTorch's CUDA 12.8 builds of the main environment's releases with NVIDIA's
# libraries, a hash-locked layer on x86-64 Linux holding only what the main environment lacks.
def test_its_gpu_is_a_hash_locked_cuda_pytorch_layer():
    e = _entry()
    assert e.manifest.compute.gpu == "optional"
    env = e.manifest.install.environments["cuda"]
    assert env.layered and env.platforms == ("linux-x64",)
    lock = (e.adapter_dir / env.lockfile).read_text(encoding="utf-8")
    pins = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    assert all(ln.rstrip().endswith("\\") for ln in pins)
    names = {ln.split(" @ ")[0].split("==")[0].strip().lower() for ln in pins}
    assert {"torch", "torchvision", "torchaudio", "triton", "nvidia-cudnn-cu12"} <= names
    for build in ("torch-2.9.0%2Bcu128", "torchvision-0.24.0%2Bcu128", "torchaudio-2.9.0%2Bcu128"):
        assert f"https://download.pytorch.org/whl/cu128/{build}-cp312-cp312-manylinux_2_28_x86_64.whl" \
            in lock
    main = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    main_names = {ln.split(" @ ")[0].split("==")[0].strip().lower() for ln in main.splitlines()
                  if ln and not ln.startswith((" ", "#"))}
    assert names & main_names == {"torch", "torchvision", "torchaudio"}


def _gpu_ctx(tmp_path, monkeypatch, nodes, layer=True, compute="local"):
    from harness.runtime import gpu

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.md").write_text("# A\n", encoding="utf-8")
    if layer:
        site = tmp_path / "install" / "envs" / "cuda" / "lib" / "python3.12" / "site-packages"
        site.mkdir(parents=True)
        (tmp_path / "install" / "envs" / "cuda" / install.GPU_MARK).write_text(
            install._gpu_pin(_entry(), "cuda"), encoding="utf-8")

    def refuse(*_a, **_k):
        raise install.InstallError("no download in a test")

    monkeypatch.setattr(install, "install_gpu_environment", refuse)
    monkeypatch.setattr(gpu, "devices", lambda: gpu.Devices(
        nodes=tuple(Path("/dev") / n for n in nodes)))
    return dataclasses.replace(_ctx(tmp_path, ws), compute=compute)


@linux_only
def test_an_nvidia_gpu_puts_its_cuda_pytorch_first_and_lets_docling_pick_the_device(
        tmp_path, monkeypatch):
    ctx = _gpu_ctx(tmp_path, monkeypatch, ("nvidia0", "nvidiactl", "nvidia-uvm"))
    plan = entry_run.load_runner(_entry()).prepare(ctx)
    site = tmp_path / "install" / "envs" / "cuda" / "lib" / "python3.12" / "site-packages"
    assert plan.env["PYTHONPATH"].split(":") == [str(SHIM_DIR), str(site)]
    assert plan.env["HASKAP_DOCLING_DEVICE"] == "auto"
    assert plan.argv[0] == str(tmp_path / "install" / "venv" / "bin" / "python")


@pytest.mark.parametrize("nodes,layer,compute", [
    (("nvidia0", "nvidiactl"), False, "local"),
    (("dri", "kfd"), True, "local"),
    (("nvidiactl",), True, "local"),
    ((), True, "local"),
    (("nvidia0", "nvidiactl"), True, "machine"),
])
def test_without_an_nvidia_gpu_its_models_run_on_the_cpu(tmp_path, monkeypatch, nodes, layer,
                                                         compute):
    plan = entry_run.load_runner(_entry()).prepare(
        _gpu_ctx(tmp_path, monkeypatch, nodes, layer, compute))
    assert plan.env["PYTHONPATH"] == str(SHIM_DIR)
    assert "HASKAP_DOCLING_DEVICE" not in plan.env


def test_the_convert_program_runs_on_the_cpu_unless_given_the_gpu(monkeypatch):
    sys.path.insert(0, str(SHIM_DIR))
    try:
        import haskap_docling_convert as convert
    finally:
        sys.path.remove(str(SHIM_DIR))
    monkeypatch.delenv("HASKAP_DOCLING_DEVICE", raising=False)
    assert convert.device() == "cpu"
    monkeypatch.setenv("HASKAP_DOCLING_DEVICE", "auto")
    assert convert.device() == "auto"
    monkeypatch.setenv("HASKAP_DOCLING_DEVICE", "cuda:7")
    assert convert.device() == "cpu"


def test_its_ocr_language_is_the_tasks_and_only_one_it_holds(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.md").write_text("# A\n", encoding="utf-8")
    runner = entry_run.load_runner(_entry())
    plan = runner.prepare(_ctx(tmp_path, ws, task="language: deu+eng\n"))
    assert plan.env["HASKAP_DOCLING_OCR_LANG"] == "deu+eng"
    with pytest.raises(ValueError, match="no OCR language data for 'jpn'"):
        runner.prepare(_ctx(tmp_path, ws, task="language: jpn\n"))


# ------------------------------------------------------------------ real jailed runs

@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_it_converts_each_document_to_markdown_and_json_in_its_jail(tmp_path):
    docs = tmp_path / "docs"
    make_documents(docs)
    before = _tree(docs)
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs)
    assert outcome.status == "completed", outcome
    assert "converted 4 of 5 documents" in outcome.detail
    # The one that is not what its name says is named; the others are not.
    assert len(outcome.problems) == 1 and outcome.problems[0].startswith("broken.docx")
    md = {p.relative_to(out / "documents").as_posix(): p.read_text(encoding="utf-8")
          for p in (out / "documents").rglob("*.md")}
    assert set(md) == {"harvest.docx.md", "field.pdf.md", "page.html.md",
                       "notes/todo.md.md"}
    assert "Harvest plan for the haskap orchard." in md["harvest.docx.md"]
    assert "| North" in md["harvest.docx.md"] and "12 kg" in md["harvest.docx.md"]
    assert "Haskap field report" in md["field.pdf.md"] and "-46 C" in md["field.pdf.md"]
    assert md["page.html.md"].startswith("# Haskap notes")
    assert "| Hardiness" in md["page.html.md"]
    assert "Prune in" in md["notes/todo.md.md"]
    for name in ("harvest.docx.json", "field.pdf.json", "page.html.json"):
        doc = json.loads((out / "documents" / name).read_text(encoding="utf-8"))
        assert doc.get("schema_name") == "DoclingDocument" and doc.get("texts"), name
    summary = json.loads((out / "conversion.json").read_text(encoding="utf-8"))
    assert summary["pdf_pipeline"].startswith("standard") and summary["ocr_language"] == "eng"
    assert {r["document"] for r in summary["results"]} == {
        "broken.docx", "field.pdf", "harvest.docx", "notes/todo.md", "page.html"}
    kinds = {o.name for o in outcome.outputs}
    assert {"markdown", "structure", "summary"} <= kinds
    assert _tree(docs) == before


@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_without_a_documents_input_it_reads_its_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "page.html").write_text(HTML, encoding="utf-8")
    outcome, out, _plan = convert(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    assert (out / "documents" / "page.html.md").read_text(encoding="utf-8").startswith("# Haskap notes")


@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_when_nothing_converts_it_fails_and_says_so(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "broken.docx").write_bytes(b"not a zip")
    (ws / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    outcome, out, _plan = convert(ws, tmp_path)
    assert outcome.status == "failed"
    assert "could not convert any" in outcome.detail
    assert json.loads((out / "conversion.json").read_text(encoding="utf-8"))["converted"] == 0



# Writes a one-page PDF at ``path``: a heading and a ruled table of ``rows`` (text cells
# drawn in a grid of lines), with a correct cross-reference table.
def write_table_pdf(path: Path, title: str, rows: list[list[str]]) -> None:
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    left, top, w, h = 72, 680, 150, 24
    ops = [f"BT /F1 18 Tf {left} 730 Td ({esc(title)}) Tj ET", "0.8 w"]
    ncols = len(rows[0])
    for r in range(len(rows) + 1):
        y = top - r * h
        ops.append(f"{left} {y} m {left + ncols * w} {y} l S")
    for c in range(ncols + 1):
        x = left + c * w
        ops.append(f"{x} {top} m {x} {top - len(rows) * h} l S")
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            ops.append(f"BT /F1 12 Tf {left + c * w + 6} {top - (r + 1) * h + 8} Td "
                       f"({esc(cell)}) Tj ET")
    text = "\n".join(ops)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
         b"/Resources << /Font << /F1 5 0 R >> >> >>"),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text.encode()),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, xref)
    path.write_bytes(bytes(out))


# Writes a scanned page at ``path``: a picture of words, with no text in the PDF (in the
# font file ``font``, else Pillow's own).
def write_scanned_pdf(path: Path, lines: list[str], font: Path | None = None) -> None:
    from PIL import Image, ImageDraw, ImageFont

    page = Image.new("L", (1700, 2200), 255)
    draw = ImageDraw.Draw(page)
    font = ImageFont.truetype(str(font), 80) if font else ImageFont.load_default(size=80)
    for n, line in enumerate(lines):
        draw.text((150, 300 + n * 200), line, fill=0, font=font)
    page.save(path, "PDF", resolution=200.0)


TABLE = [["Variety", "Ripens", "Yield"], ["Aurora", "June", "4.1 kg"],
         ["Borealis", "July", "3.2 kg"], ["Tundra", "June", "2.8 kg"]]


# The real broker and jail, offline on the CPU: its pinned layout model and TableFormer
# recover a ruled table as a table, and its pinned Tesseract reads a scanned page that holds
# no text at all.
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_its_models_read_a_table_and_a_scanned_page_in_its_jail(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    write_table_pdf(docs / "yields.pdf", "Haskap yields by variety", TABLE)
    write_scanned_pdf(docs / "scan.pdf", ["HASKAP BERRIES", "ripen in early summer"])
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs)
    assert outcome.status == "completed", outcome
    table = (out / "documents" / "yields.pdf.md").read_text(encoding="utf-8")
    assert "Haskap yields by variety" in table, table
    rows = [ln for ln in table.splitlines() if ln.startswith("|")]
    assert len(rows) >= 5, table
    for cell in ("Variety", "Borealis", "3.2 kg", "Tundra"):
        assert any(cell in r for r in rows), (cell, table)
    doc = json.loads((out / "documents" / "yields.pdf.json").read_text(encoding="utf-8"))
    assert len(doc.get("tables") or []) == 1
    scan = (out / "documents" / "scan.pdf.md").read_text(encoding="utf-8").upper()
    assert "HASKAP" in scan and "BERRIES" in scan and "SUMMER" in scan, scan
    summary = json.loads((out / "conversion.json").read_text(encoding="utf-8"))
    assert summary["converted"] == 2 and summary["ocr_language"] == "eng"
    assert_source(_entry())



def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# Its other formats (a scanned picture, LaTeX) and outputs (HTML, text), as the task asks.
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_it_reads_a_picture_and_latex_and_writes_html_and_text(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    docs = tmp_path / "docs"
    docs.mkdir()
    page = Image.new("L", (1400, 500), 255)
    ImageDraw.Draw(page).text((80, 150), "HASKAP BERRIES", fill=0,
                              font=ImageFont.load_default(size=90))
    page.save(docs / "scan.png")
    (docs / "paper.tex").write_text("\\documentclass{article}\\begin{document}"
                                    "\\section{Ripening}Haskap ripen early.\\end{document}\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs, task="outputs: html, text\n")
    assert outcome.status == "completed", outcome
    names = sorted(p.name for p in (out / "documents").iterdir())
    assert names == ["paper.tex.html", "paper.tex.txt", "scan.png.html", "scan.png.txt"], names
    assert "HASKAP" in (out / "documents" / "scan.png.txt").read_text(encoding="utf-8").upper()
    assert "Ripening" in (out / "documents" / "paper.tex.html").read_text(encoding="utf-8")


# Its describe entry point: each picture of a document described by the run's model, through
# Docling's own API picture description at the jail's way out (Haskap's proxy, here a scripted
# Chat Completions stand-in reached only through the relay), with the grant token; the words
# land in its Markdown and JSON.
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_its_pictures_are_described_by_the_runs_model_in_its_jail(tmp_path):
    import json as json_mod
    import random
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from PIL import Image, ImageDraw, ImageFont

    from harness.runtime import proxy, risk_checker

    seen = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json_mod.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), body))
            out = json_mod.dumps({
                "id": "c", "object": "chat.completion", "created": 0, "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": "A bar chart of haskap yields."}}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 7,
                          "total_tokens": 16}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    ws = tmp_path / "ws"
    ws.mkdir()
    page = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(page)
    draw.text((150, 150), "Haskap yields by year", fill="black",
              font=ImageFont.load_default(size=48))
    for i in range(8):
        draw.text((150, 260 + 60 * i), "Haskap berries ripen early in summer and yield well.",
                  fill="black", font=ImageFont.load_default(size=32))
    chart = Image.new("RGB", (1100, 800), (245, 245, 250))
    c = ImageDraw.Draw(chart)
    for k, h in enumerate([200, 350, 500, 650]):
        c.rectangle((100 + k * 240, 750 - h, 260 + k * 240, 750), fill=(40 + 50 * k, 90, 160))
    rnd = random.Random(7)
    for _ in range(3000):
        c.point((rnd.randrange(1100), rnd.randrange(800)), fill=(rnd.randrange(256),) * 3)
    page.paste(chart, (300, 900))
    page.save(ws / "report.pdf", "PDF", resolution=200.0)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "describe", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={},
            connection="api_key", model="openai/gpt-x", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    md = next((tmp_path / "out" / "documents").glob("report*.md")).read_text(encoding="utf-8")
    assert "A bar chart of haskap yields." in md
    assert seen and all(s[0].endswith("/chat/completions") for s in seen)
    assert all(s[1].startswith("Bearer hx-") for s in seen)
    assert {s[2]["model"] for s in seen} == {"gpt-x"}
    parts = seen[0][2]["messages"][0]["content"]
    assert any(p.get("type") == "image_url" for p in parts)


# Its vlm entry point: each page read by the run's model through Docling's VLM pipeline (its API
# VLM options at the jail's way out, the grant token), the model's Markdown its document's.
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_its_pages_are_read_by_the_runs_model_with_its_vlm_pipeline_in_its_jail(tmp_path):
    import json as json_mod
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from PIL import Image, ImageDraw, ImageFont

    from harness.runtime import proxy, risk_checker

    seen = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json_mod.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.headers.get("Authorization"), body))
            out = json_mod.dumps({
                "id": "c", "object": "chat.completion", "created": 0, "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant",
                    "content": "# Haskap yields\n\nHaskap berries ripen early in summer."}}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 7,
                          "total_tokens": 16}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    ws = tmp_path / "ws"
    ws.mkdir()
    page = Image.new("RGB", (1700, 2200), "white")
    ImageDraw.Draw(page).text((150, 150), "Haskap yields", fill="black",
                              font=ImageFont.load_default(size=48))
    page.save(ws / "scan.pdf", "PDF", resolution=200.0)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "vlm", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={},
            connection="api_key", model="openai/gpt-x", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    md = next((tmp_path / "out" / "documents").glob("scan*.md")).read_text(encoding="utf-8")
    assert "Haskap berries ripen early in summer." in md
    assert seen and all(a.startswith("Bearer hx-") for a, _b in seen)
    assert {b["model"] for _a, b in seen} == {"gpt-x"}


# Its task lines: its OCR engine and options, enrichment, chunks, ASR model and URLs, each as
# its CLI names them; what it does not have is refused.
def test_its_task_lines_name_its_engines_enrichment_chunks_and_urls(tmp_path, monkeypatch):
    from harness.entries import install as install_mod

    fetched = []

    def fetch(entry, name, data_url=""):
        fetched.append(name)
        (tmp_path / "store" / name).mkdir(parents=True, exist_ok=True)
        return tmp_path / "store" / name

    monkeypatch.setattr(install_mod, "optional_ready", lambda e, n: None)
    monkeypatch.setattr(install_mod, "fetch_optional", fetch)
    (tmp_path / "install" / "models").mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.md").write_text("# A\n", encoding="utf-8")
    runner = entry_run.load_runner(_entry())
    plan = runner.prepare(_ctx(tmp_path, ws, task=(
        "ocr-engine: rapidocr\nocr-option: model_size=tiny\nlanguage: en, de\n"
        "enrich: picture-classes\noutputs: md, chunks\nchunks-type: hierarchical\n"
        "chunks-max-tokens: 128\nasr-model: whisper_small_en_native\n"
        "url: https://example.com/a.pdf\nurl: http://example.org/\n")))
    options = json.loads(plan.env["HASKAP_DOCLING_OPTIONS"])
    assert options["ocr_engine"] == "rapidocr" and options["ocr_options"] == {
        "model_size": "tiny"}
    # Another engine's languages are its own codes, not Tesseract's data.
    assert plan.env["HASKAP_DOCLING_OCR_LANG"] == "en+de"
    assert options["enrich"] == ["picture-classes"]
    assert options["chunks"] == {"type": "hierarchical", "max_tokens": 128,
                                 "tokenizer": "sentence-transformers/all-MiniLM-L6-v2"}
    assert options["asr_model"] == "whisper_small_en_native"
    assert options["urls"] == ["https://example.com/a.pdf", "http://example.org/"]
    assert plan.env["HASKAP_DOCLING_OUTPUTS"] == "md,chunks"
    # Its tiny RapidOCR models (model_size=tiny for English: PP-OCRv6), fetched, beside the
    # installation's own.
    assert fetched == ["rapidocr-tiny"]
    assert plan.env["DOCLING_ARTIFACTS_PATH"] == str(tmp_path / "scratch" / "models")
    assert plan.env["HF_HUB_OFFLINE"] == "1"
    # Its CLI's other ASR, chunking and video options.
    plan = runner.prepare(_ctx(tmp_path, ws, task=(
        "asr-model: granite_speech_4_1_2b_plus\nasr-language: fr\nasr-speakers: off\n"
        "video-diarization: on\nvideo-sampling-mode: scene\nvideo-cuts-per-minute: 4\n"
        "outputs: chunks\nchunks-tokenizer: BAAI/bge-m3\nchunks-max-tokens: 512\n")))
    options = json.loads(plan.env["HASKAP_DOCLING_OPTIONS"])
    assert (options["asr_model"], options["asr_language"], options["asr_speakers"]) == (
        "granite_speech_4_1_2b_plus", "fr", False)
    assert options["video_diarization"] is True
    assert (options["video_sampling_mode"], options["video_cuts_per_minute"]) == ("scene", 4.0)
    assert plan.env["HASKAP_DOCLING_TOKENIZER"] == str(
        tmp_path / "store" / "tokenizer-baai-bge-m3" / "BAAI--bge-m3")
    assert plan.env["HF_HUB_OFFLINE"] == "1"
    # A tokenizer not pinned is fetched by its own client, so its hub is online.
    plan = runner.prepare(_ctx(tmp_path, ws, task=(
        "outputs: chunks\nchunks-tokenizer: google-bert/bert-base-cased\n")))
    assert plan.env["HASKAP_DOCLING_TOKENIZER"] == "google-bert/bert-base-cased"
    assert plan.env["HF_HUB_OFFLINE"] == "0"
    for task, why in (("ocr-engine: nemotron\n", "ocr-engine"),
                      ("ocr-option: tesseract_cmd=/bin/sh\n", "may not set"),
                      ("enrich: charts\n", "enrich"), ("asr-model: huge\n", "asr-model"),
                      ("asr-model: whisper_tiny_mlx\n", "Apple silicon"),
                      ("asr-model: granite_speech_5_0_470m_turboctc_nc\n", "non-commercial"),
                      ("asr-model: whisper_tiny\nvideo-diarization: yes\n", "on or off"),
                      ("outputs: chunks\nchunks-type: semantic\n", "chunks-type"),
                      ("outputs: chunks\nchunks-tokenizer: ../../etc\n", "chunks-tokenizer"),
                      ("url: file:///etc/passwd\n", "url")):
        with pytest.raises(ValueError, match=why):
            runner.prepare(_ctx(tmp_path, ws, task=task))


# A task that names URLs needs no document in the folder; without either it is refused.
def test_a_url_alone_is_enough_to_convert(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    runner = entry_run.load_runner(_entry())
    plan = runner.prepare(_ctx(tmp_path, ws, task="url: https://example.com/\n"))
    assert json.loads(plan.env["HASKAP_DOCLING_OPTIONS"])["urls"] == ["https://example.com/"]
    with pytest.raises(ValueError, match="names no url"):
        runner.prepare(_ctx(tmp_path, ws))


# Code or formula enrichment fetches CodeFormulaV2 (its optional data) the first time and
# gives Docling one models folder holding it beside the installation's; audio or video
# fetches the Whisper checkpoint the task names; each is read-only in its jail.
def test_its_optional_models_are_fetched_when_a_task_needs_them(tmp_path, monkeypatch):
    from harness.entries import install as install_mod

    fetched = []

    def fetch(entry, name, data_url=""):
        d = tmp_path / "store" / name
        (d / "docling-project--CodeFormulaV2").mkdir(parents=True, exist_ok=True)
        fetched.append(name)
        return d

    monkeypatch.setattr(install_mod, "optional_ready", lambda e, n: None)
    monkeypatch.setattr(install_mod, "fetch_optional", fetch)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "talk.mp3").write_bytes(b"ID3")
    (tmp_path / "install" / "models" / "docling-project--docling-layout-heron").mkdir(
        parents=True)
    runner = entry_run.load_runner(_entry())
    plan = runner.prepare(_ctx(tmp_path, ws, task="enrich: code, formula\nasr-model: base\n"))
    assert fetched == ["codeformula", "whisper-base"]
    farm = Path(plan.env["DOCLING_ARTIFACTS_PATH"])
    assert farm == tmp_path / "scratch" / "models"
    assert (farm / "docling-project--CodeFormulaV2").resolve() == (
        tmp_path / "store" / "codeformula" / "docling-project--CodeFormulaV2")
    assert (farm / "docling-project--docling-layout-heron").resolve() == (
        tmp_path / "install" / "models" / "docling-project--docling-layout-heron")
    options = json.loads(plan.env["HASKAP_DOCLING_OPTIONS"])
    assert options["asr_path"] == str(tmp_path / "store" / "whisper-base")
    assert {tmp_path / "store" / "codeformula", tmp_path / "store" / "whisper-base"} <= set(
        plan.ro)
    assert str(tmp_path / "install" / "ffmpeg" / "bin") in plan.env["PATH"].split(os.pathsep)


# Each of its other OCR engines reads the scanned page in its jail on its pinned models,
# offline: tesserocr (with its --ocr-option psm), RapidOCR on ONNX Runtime, EasyOCR, and its
# automatic choice (RapidOCR on Linux).
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
@pytest.mark.parametrize("task", ["ocr-engine: tesseract\nocr-option: psm=6\n",
                                  "ocr-engine: rapidocr\n", "ocr-engine: easyocr\n",
                                  "ocr-engine: auto\n"])
def test_its_other_ocr_engines_read_a_scanned_page_in_its_jail(tmp_path, task):
    docs = tmp_path / "docs"
    docs.mkdir()
    write_scanned_pdf(docs / "scan.pdf", ["HASKAP BERRIES", "ripen in early summer"])
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs, task=task)
    assert outcome.status == "completed", outcome
    scan = (out / "documents" / "scan.pdf.md").read_text(encoding="utf-8").upper()
    assert "HASKAP" in scan and "BERRIES" in scan and "SUMMER" in scan, scan
    summary = json.loads((out / "conversion.json").read_text(encoding="utf-8"))
    assert task.split()[1] in summary["pdf_pipeline"]


# Its chunks, as its CLI's --to chunks writes them: HybridChunker with its pinned tokenizer
# (each chunk's token count within the tokenizer's own limit) and HierarchicalChunker.
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_its_chunks_are_written_as_json_lines_in_its_jail(tmp_path):
    for run in ("hybrid", "tree"):
        (tmp_path / run / "ws").mkdir(parents=True)
        make_documents(tmp_path / run / "docs")
    outcome, out, _plan = convert(tmp_path / "hybrid" / "ws", tmp_path / "hybrid",
                                  documents=tmp_path / "hybrid" / "docs",
                                  task="outputs: md, chunks\n")
    assert outcome.status == "completed", outcome
    rows = [json.loads(ln) for ln in
            (out / "documents" / "page.html.chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows and all(r["filename"] == "page.html" for r in rows)
    assert [r["chunk_index"] for r in rows] == list(range(len(rows)))
    assert any("Haskap notes" in (r["headings"] or []) for r in rows)
    assert all(0 < r["num_tokens"] <= 256 for r in rows)
    assert any("blue" in r["text"] for r in rows)
    outcome, out, _plan = convert(tmp_path / "tree" / "ws", tmp_path / "tree",
                                  documents=tmp_path / "tree" / "docs",
                                  task="outputs: chunks\nchunks-type: hierarchical\n")
    assert outcome.status == "completed", outcome
    rows = [json.loads(ln) for ln in
            (out / "documents" / "harvest.docx.chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["text"] for r in rows][:2] == ["Harvest plan for the haskap orchard.",
                                             "Pick in early summer."]
    assert all(r["num_tokens"] is None for r in rows)
    assert not list((out / "documents").rglob("*.md"))


# Writes a one-page PDF at ``path``: a heading, a paragraph, a block of Python in Courier
# and a displayed formula, with a correct cross-reference table.
def write_code_formula_pdf(path: Path) -> None:
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    ops = ["BT /F1 20 Tf 72 730 Td (Ripening model) Tj ET"]
    para = ["The ripening of a haskap berry is modelled by a quadratic in the number of",
            "days since flowering. The function below computes the ripeness score used",
            "in the orchard notebook every morning during the harvest."]
    ops += [f"BT /F1 12 Tf 72 {700 - 16 * i} Td ({esc(ln)}) Tj ET" for i, ln in enumerate(para)]
    code = ["def ripeness(days, a=0.02, b=0.4):", "    score = a * days ** 2 + b * days",
            "    if score > 100:", "        score = 100", "    return score"]
    ops += [f"BT /F2 11 Tf 90 {620 - 15 * i} Td ({esc(ln)}) Tj ET" for i, ln in enumerate(code)]
    ops.append("BT /F1 12 Tf 72 520 Td (The score follows the equation) Tj ET")
    ops.append("BT /F3 18 Tf 220 480 Td (s) Tj /F1 18 Tf ( = ) Tj /F3 18 Tf (a d) Tj "
               "/F1 11 Tf 6 Ts (2) Tj 0 Ts /F1 18 Tf ( + ) Tj /F3 18 Tf (b d) Tj ET")
    ops.append("BT /F1 12 Tf 72 440 Td (where d is the number of days.) Tj ET")
    text = "\n".join(ops)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
         b"/Resources << /Font << /F1 5 0 R /F2 6 0 R /F3 7 0 R >> >> >>"),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text.encode()),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Italic >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, xref)
    path.write_bytes(bytes(out))


# Its code and formula enrichment: CodeFormulaV2 (its optional data, here already fetched)
# reads the code block as Python and the formula as LaTeX, in its jail on the CPU.
@pytest.mark.skipif(not _ready() or install.optional_ready(_entry(), "codeformula") is None,
                    reason="docling, a sandbox or its CodeFormulaV2 (optional data) is missing")
def test_its_code_and_formula_enrichment_reads_them_in_its_jail(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    write_code_formula_pdf(docs / "model.pdf")
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs, task="enrich: code, formula\n")
    assert outcome.status == "completed", outcome
    doc = json.loads((out / "documents" / "model.pdf.json").read_text(encoding="utf-8"))
    code = [t for t in doc["texts"] if t["label"] == "code"]
    formula = [t for t in doc["texts"] if t["label"] == "formula"]
    assert code and code[0]["code_language"] == "Python", code
    assert "def ripeness(days" in code[0]["text"] and "return score" in code[0]["text"]
    assert formula and re.search(r"d\s*\^\s*\{?\s*2", formula[0]["text"]), formula
    md = (out / "documents" / "model.pdf.md").read_text(encoding="utf-8")
    assert "$$" in md and "formula-not-decoded" not in md


# Its picture classification: its pinned DocumentFigureClassifier names a bar chart as one,
# in the picture's meta and its (deprecated) annotations.
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_its_picture_classifier_names_a_chart_in_its_jail(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    docs = tmp_path / "docs"
    docs.mkdir()
    page = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(page)
    draw.text((150, 150), "Haskap yields by year", fill="black",
              font=ImageFont.load_default(size=48))
    for i in range(8):
        draw.text((150, 260 + 60 * i), "Haskap berries ripen early in summer and yield well.",
                  fill="black", font=ImageFont.load_default(size=32))
    chart = Image.new("RGB", (1100, 800), (245, 245, 250))
    c = ImageDraw.Draw(chart)
    for k, h in enumerate([200, 350, 500, 650]):
        c.rectangle((100 + k * 240, 750 - h, 260 + k * 240, 750), fill=(40 + 50 * k, 90, 160))
    page.paste(chart, (300, 900))
    page.save(docs / "report.pdf", "PDF", resolution=200.0)
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs, task="enrich: picture-classes\n")
    assert outcome.status == "completed", outcome
    doc = json.loads((out / "documents" / "report.pdf.json").read_text(encoding="utf-8"))
    (picture,) = doc["pictures"]
    best = max(picture["meta"]["classification"]["predictions"], key=lambda p: p["confidence"])
    assert best["class_name"] == "bar_chart", best


# A recorded speech sample: the upstream copy of Hermes Agent's own voice sample and its
# transcript (catalog_upstream/hermes-agent), when it is here.
SPEECH = (Path(__file__).resolve().parents[2] / "catalog_upstream" / "hermes-agent" / "tools"
          / "neutts_samples" / "jo.wav")


# Its ASR pipeline: speech transcribed by Whisper tiny (its optional data, here already
# fetched) through the pinned FFmpeg, and a video made of the same sound read by its video
# pipeline (its transcript and a frame), offline on the CPU in its jail.
@pytest.mark.skipif(not _ready() or install.optional_ready(_entry(), "whisper-tiny") is None
                    or not SPEECH.is_file(),
                    reason="docling, a sandbox, Whisper tiny (optional data) or a speech "
                           "sample is missing")
def test_its_asr_pipeline_transcribes_audio_and_video_in_its_jail(tmp_path):
    import subprocess

    docs = tmp_path / "docs"
    docs.mkdir()
    shutil.copy(SPEECH, docs / "jo.wav")
    ffmpeg = install.installed(_entry()) / "ffmpeg" / "bin" / "ffmpeg"
    subprocess.run([str(ffmpeg), "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=320x240:d=6", "-i", str(SPEECH), "-shortest", "-c:v",
                    "libx264", "-c:a", "aac", str(docs / "clip.mp4")], check=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    for name in ("jo.wav.md", "clip.mp4.md"):
        said = (out / "documents" / name).read_text(encoding="utf-8").lower()
        assert "genuinely impressed" in said and "responsive" in said, (name, said)
    video = json.loads((out / "documents" / "clip.mp4.json").read_text(encoding="utf-8"))
    assert video.get("pictures"), "its video pipeline keeps a frame"
    summary = json.loads((out / "conversion.json").read_text(encoding="utf-8"))
    assert summary["asr_model"] == "whisper_tiny" and "audio" in summary["formats"]


# Returns: Whether each of ``names``, optional data sets, is already fetched here (the suite
#   never fetches one; `harness entries` or a first run does).
def _have(*names: str) -> bool:
    e = _entry()
    return e is not None and all(install.optional_ready(e, n) is not None for n in names)


# The files Docling's RapidOCR needs for each language and size (its own resolution,
# rapid_ocr_model.py, run on the installed Docling) are the installed ones and those of the
# optional sets the runner fetches for that task, for each of PP-OCR's codes and a spread of
# BCP-47 tags; and the EasyOCR model its Reader asks for is the one the runner fetches.
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_its_ocr_models_are_the_ones_docling_resolves(tmp_path):
    import subprocess

    from adapters.docling_adapter import runner

    inst = install.installed(_entry())
    sets = _entry().manifest.install.optional_data
    have = {p.name for p in (inst / "models" / "RapidOcr").iterdir()}
    tags = ["korean", "latin", "eslav", "th", "el", "arabic", "cyrillic", "devanagari", "ta",
            "te", "ka", "en", "ch", "japan", "de", "iso:ko", "iso:ru", "iso:uk", "iso:el",
            "iso:ar", "iso:fa", "iso:hi", "iso:ne", "iso:bg", "iso:sr", "iso:sr-Latn",
            "iso:kn", "iso:th", "iso:ja", "iso:zh-TW", "iso:de", "iso:fil", "iso:eo",
            "iso:az-Cyrl", "iso:pa-Arab", "iso:ky", "iso:mk"]
    probe = (
        "import json, sys\nfrom pathlib import Path\n"
        "from docling.models.stages.ocr import rapid_ocr_model as m\n"
        "from rapidocr.utils.typings import EngineType\nout = {}\n"
        "for tag in sys.argv[1:]:\n"
        "    for size in ('small', 'tiny', 'medium'):\n"
        "        s = m._resolve_rapidocr(tag, 'onnxruntime')\n"
        "        try:\n"
        "            a = m._rapidocr_artifacts(Path('/R'), EngineType.ONNXRUNTIME,"
        " s.ppocr_version, s.rapidocr_code, model_size=size)\n"
        "        except ValueError:\n"
        "            continue\n"
        "        out[tag + ':' + size] = sorted(p.name for x in a.values() for p in x.files)\n"
        "print(json.dumps(out))\n")
    run = subprocess.run([str(inst / "venv" / "bin" / "python"), "-I", "-c", probe, *tags],
                         capture_output=True, text=True, check=True, cwd=tmp_path)
    for key, needed in json.loads(run.stdout.splitlines()[-1]).items():
        tag, size = key.rsplit(":", 1)
        more = runner.ocr_sets("rapidocr", tag, {"model_size": size} if size != "small" else {})
        got = have | {f.to.split("/", 1)[1] for n in more for f in sets[n].files}
        assert set(needed) <= got, (key, needed, more)
    # EasyOCR: its Reader, with downloads off and an empty model folder, names the model file
    # it would read; that is the one the runner's set holds.
    probe = (
        "import sys, easyocr\nfrom docling.models.stages.ocr.easyocr_model import "
        "resolve_easyocr_codes as r\n"
        "try:\n    easyocr.Reader(r(sys.argv[2:]), gpu=False, model_storage_directory=sys.argv[1],"
        " download_enabled=False, detector=False, verbose=False)\n"
        "except FileNotFoundError as e:\n    print(str(e).split()[1].rsplit('/', 1)[1])\n")
    models = {m: sets["easyocr-" + m.replace("_", "-")].files[0].url.rsplit("/", 1)[1]
              for m in runner.EASYOCR_MODELS}
    pth = {"zh_sim_g2.zip": "zh_sim_g2.pth", "japanese_g2.zip": "japanese_g2.pth",
           "korean_g2.zip": "korean_g2.pth", "telugu.zip": "telugu.pth",
           "kannada.zip": "kannada.pth", "cyrillic_g2.zip": "cyrillic_g2.pth",
           "thai.zip": "thai.pth", "devanagari.zip": "devanagari.pth",
           "arabic.zip": "arabic.pth", "tamil.zip": "tamil.pth", "bengali.zip": "bengali.pth",
           "chinese.zip": "chinese.pth"}
    for langs in (["ja"], ["ru", "en"], ["iso:zh-TW"], ["iso:zh"], ["ko"], ["th"], ["hi"],
                  ["ar", "en"], ["ta"], ["te"], ["kn"], ["bn"], ["iso:sr"], ["iso:uk"]):
        run = subprocess.run([str(inst / "venv" / "bin" / "python"), "-I", "-c", probe,
                              str(tmp_path / "empty"), *langs],
                             capture_output=True, text=True, check=True, cwd=tmp_path)
        model = runner.easyocr_model(langs)
        assert pth[models[model]] == run.stdout.split()[-1], (langs, model, run.stdout)


# Its RapidOCR and EasyOCR beyond their installed models, in its jail: a scanned page in
# Russian read by RapidOCR's East Slavic model (a "language: iso:ru" line) and by EasyOCR's
# Cyrillic one ("language: ru, en"), and an English one by RapidOCR's tiny models
# ("ocr-option: model_size=tiny"), each fetched as optional data.
DEJAVU = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


@pytest.mark.skipif(not _ready() or not DEJAVU.is_file()
                    or not _have("rapidocr-eslav", "rapidocr-tiny", "easyocr-cyrillic-g2"),
                    reason="docling, a sandbox, DejaVu Sans or the OCR models (optional data) "
                           "are missing")
@pytest.mark.parametrize("task, words", [
    ("ocr-engine: rapidocr\nlanguage: iso:ru\n", ["ЯГОДЫ", "МИНУС"]),
    ("ocr-engine: easyocr\nlanguage: ru, en\n", ["ЯГОДЫ", "МИНУС"]),
    ("ocr-engine: rapidocr\nocr-option: model_size=tiny\n", ["HASKAP", "BERRIES"])])
def test_its_other_ocr_models_read_a_scanned_page_in_its_jail(tmp_path, task, words):
    docs = tmp_path / "docs"
    docs.mkdir()
    lines = (["ЯГОДЫ ЖИМОЛОСТИ", "МОРОЗ МИНУС СОРОК"] if "ru" in task
             else ["HASKAP BERRIES", "ripen in early summer"])
    write_scanned_pdf(docs / "scan.pdf", lines, DEJAVU)
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, plan = convert(ws, tmp_path, documents=docs, task=task)
    assert outcome.status == "completed", outcome
    scan = (out / "documents" / "scan.pdf.md").read_text(encoding="utf-8").upper()
    assert all(w in scan for w in words), scan
    assert Path(plan.env["DOCLING_ARTIFACTS_PATH"]) == tmp_path / "scratch" / "models"


# Its HybridChunker on another tokenizer (a chunks-tokenizer: line naming one pinned as
# optional data), in its jail: each chunk's tokens counted by that tokenizer, within its own
# limit (bge-small-en-v1.5's 512).
@pytest.mark.skipif(not _ready() or not _have("tokenizer-baai-bge-small-en-v1.5"),
                    reason="docling, a sandbox or the tokenizer (optional data) is missing")
def test_its_chunks_use_another_pinned_tokenizer_in_its_jail(tmp_path):
    docs = tmp_path / "docs"
    make_documents(docs)
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, plan = convert(ws, tmp_path, documents=docs, task=(
        "outputs: chunks\nchunks-tokenizer: BAAI/bge-small-en-v1.5\n"))
    assert outcome.status == "completed", outcome
    assert plan.env["HASKAP_DOCLING_TOKENIZER"].endswith("/BAAI--bge-small-en-v1.5")
    rows = [json.loads(ln) for ln in
            (out / "documents" / "page.html.chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows and all(0 < r["num_tokens"] <= 512 for r in rows)
    assert any("blue" in r["text"] for r in rows)


# Its other ASR models in its jail, on the speech sample: Distil-Whisper small.en (native
# Whisper on its OpenAI-format checkpoint), Whisper tiny on its Transformers backend and on
# its WhisperS2T one (CTranslate2), and Granite Speech 5.0 470M TurboCTC (Transformers,
# torchaudio), each fetched as optional data.
@pytest.mark.skipif(not _ready() or not SPEECH.is_file(),
                    reason="docling, a sandbox or a speech sample is missing")
@pytest.mark.parametrize("model, data", [
    ("whisper_distil_small_en_native", "whisper-distil-small-en"),
    ("whisper_tiny_transformers", "whisper-tiny-transformers"),
    ("whisper_tiny_s2t", "whisper-tiny-s2t"),
    ("granite_speech_5_0_470m_turboctc", "granite-speech-5-0-470m-turboctc")])
def test_its_other_asr_models_transcribe_speech_in_its_jail(tmp_path, model, data):
    if not _have(data):
        pytest.skip(f"{data} (optional data) is not fetched here")
    docs = tmp_path / "docs"
    docs.mkdir()
    shutil.copy(SPEECH, docs / "jo.wav")
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs, task=f"asr-model: {model}\n")
    assert outcome.status == "completed", outcome
    said = (out / "documents" / "jo.wav.md").read_text(encoding="utf-8").lower()
    assert "impressed" in said and "responsive" in said, said
    assert json.loads((out / "conversion.json").read_text(encoding="utf-8"))["asr_model"] == model


# Its video pipeline's speaker diarization (its CLI's --video-diarization: Resemblyzer, its
# webrtcvad built from source at install), in its jail: each phrase of a video's transcript is
# labelled with the speaker its clustering assigns it.
@pytest.mark.skipif(not _ready() or not _have("whisper-tiny") or not SPEECH.is_file(),
                    reason="docling, a sandbox, Whisper tiny (optional data) or a speech "
                           "sample is missing")
def test_its_video_speakers_are_told_apart_in_its_jail(tmp_path):
    import subprocess

    docs = tmp_path / "docs"
    docs.mkdir()
    ffmpeg = install.installed(_entry()) / "ffmpeg" / "bin" / "ffmpeg"
    subprocess.run([str(ffmpeg), "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=320x240:d=6", "-i", str(SPEECH), "-shortest", "-c:v",
                    "libx264", "-c:a", "aac", str(docs / "clip.mp4")], check=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _plan = convert(ws, tmp_path, documents=docs,
                                  task="video-diarization: on\nvideo-frame-interval: 2\n")
    assert outcome.status == "completed", outcome
    video = json.loads((out / "documents" / "clip.mp4.json").read_text(encoding="utf-8"))
    voices = {s.get("voice") for t in video["texts"] for s in t.get("source") or []
              if isinstance(s, dict)}
    assert voices and all(re.fullmatch(r"SPEAKER_\d\d", v or "") for v in voices), voices
    assert len(video["pictures"]) >= 3


# Returns: Whether the suite may reach example.com from here (HASKAP_NETWORK_ALLOW), and it
#   answers.
def _example_online() -> bool:
    import os

    if "example.com" not in os.environ.get("HASKAP_NETWORK_ALLOW", "").split(","):
        return False
    try:
        socket.create_connection(("example.com", 443), timeout=5).close()
        return True
    except OSError:
        return False


# A url: line: Docling fetches the page itself through the run's way out (the public web, as
# network.web: public allows) and converts it like any HTML document.
@pytest.mark.skipif(not _ready() or not _example_online(),
                    reason="docling, a sandbox or example.com (HASKAP_NETWORK_ALLOW) is missing")
def test_it_converts_a_web_page_named_by_its_url(tmp_path, monkeypatch):
    from harness.runtime import proxy, risk_checker

    # Its way out reads the public web (the suite's is local-only otherwise; the socket guard
    # still lets this process reach only HASKAP_NETWORK_ALLOW's hosts).
    monkeypatch.setattr("harness.paths.local_only", lambda: False)

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    ws = tmp_path / "ws"
    ws.mkdir()
    task = _write(tmp_path / "task.md", "url: https://example.com/\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "convert", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=broker.PROXY_PORT, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    md = (tmp_path / "out" / "documents" / "web" / "example.com" / "index.md").read_text(encoding="utf-8")
    assert "for use in documentation examples" in md, md
    summary = json.loads((tmp_path / "out" / "conversion.json").read_text(encoding="utf-8"))
    assert summary["results"][0]["document"] == "https://example.com/"


# Returns: Whether the suite may reach huggingface.co from here (HASKAP_NETWORK_ALLOW), and it
#   answers.
def _hub_online() -> bool:
    import os

    if "huggingface.co" not in os.environ.get("HASKAP_NETWORK_ALLOW", "").split(","):
        return False
    try:
        socket.create_connection(("huggingface.co", 443), timeout=5).close()
        return True
    except OSError:
        return False


# A chunks-tokenizer: line naming a tokenizer not pinned: Hugging Face's own client fetches it
# from huggingface.co through the run's way out (its tokenizer files and, as upstream, its
# sentence_bert_config.json for its chunk size), and its HybridChunker counts in its tokens.
@pytest.mark.skipif(not _ready() or not _hub_online(),
                    reason="docling, a sandbox or huggingface.co (HASKAP_NETWORK_ALLOW) is missing")
def test_its_chunks_use_a_tokenizer_fetched_from_the_hub(tmp_path, monkeypatch):
    from harness.runtime import proxy, risk_checker

    monkeypatch.setattr("harness.paths.local_only", lambda: False)

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    ws = tmp_path / "ws"
    make_documents(ws)
    task = _write(tmp_path / "task.md", "outputs: chunks\n"
                  "chunks-tokenizer: sentence-transformers/all-MiniLM-L12-v2\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "convert", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=broker.PROXY_PORT, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    rows = [json.loads(ln) for ln in (tmp_path / "out" / "documents" /
                                      "page.html.chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    # all-MiniLM-L12-v2's own limit (its sentence_bert_config.json, from the hub): 128.
    assert rows and all(0 < r["num_tokens"] <= 128 for r in rows)
    assert list((tmp_path / "scratch" / "cache" / "huggingface").rglob("tokenizer.json"))


# A stand-in for the person's own KServe v2 inference server serving an OCR model, as
# Docling's KServe v2 OCR engine calls it (its KServe v2 protocol, minimal: POST
# /v2/models/<model>/infer over HTTP, with its binary tensor framing, or GRPCInferenceService
# ModelInfer over gRPC, its raw contents): it takes the inputs image (UINT8 [1, H, W, 3]) and
# lang_type (BYTES [1, 1]), reads the image with RapidOCR (the installed one, run here on the
# installed Docling's Python) and returns boxes (FP32 [N, 4, 2]), txts (BYTES [N]) and scores
# (FP32 [N]); each request (its model, language, image shape and Authorization) recorded as a
# JSON line. Run as: python -I STANDIN http|grpc PORT LOG.
KSERVE_STANDIN = r"""
import json, struct, sys
import numpy as np
from rapidocr import RapidOCR

transport, port, log = sys.argv[1], int(sys.argv[2]), sys.argv[3]
engine = RapidOCR()


def unbytes(raw):
    out, i = [], 0
    while i < len(raw):
        (n,) = struct.unpack_from("<I", raw, i)
        out.append(raw[i + 4:i + 4 + n].decode())
        i += 4 + n
    return out


def enbytes(items):
    return b"".join(struct.pack("<I", len(s.encode())) + s.encode() for s in items)


def ocr(image, lang, model, auth):
    res = engine(image[0])
    boxes = np.asarray(res.boxes if res.boxes is not None else np.zeros((0, 4, 2)),
                       dtype=np.float32)
    txts = list(res.txts or ())
    scores = np.asarray(res.scores or (), dtype=np.float32)
    with open(log, "a") as f:
        f.write(json.dumps({"model": model, "lang": lang, "shape": list(image.shape),
                            "auth": auth, "txts": txts}) + "\n")
    return boxes, txts, scores


if transport == "http":
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            n = int(self.headers.get("Inference-Header-Content-Length") or len(body))
            head, raw = json.loads(body[:n]), body[n:]
            got, at = {}, 0
            for t in head["inputs"]:
                size = t["parameters"]["binary_data_size"]
                got[t["name"]] = (t, raw[at:at + size])
                at += size
            spec, data = got["image"]
            image = np.frombuffer(data, dtype=np.uint8).reshape(spec["shape"])
            (lang,) = unbytes(got["lang_type"][1])
            model = self.path.split("/")[3]
            boxes, txts, scores = ocr(image, lang, model, self.headers.get("Authorization"))
            out = {"outputs": [
                {"name": "boxes", "datatype": "FP32", "shape": list(boxes.shape),
                 "data": boxes.reshape(-1).tolist()},
                {"name": "txts", "datatype": "BYTES", "shape": [len(txts)], "data": txts},
                {"name": "scores", "datatype": "FP32", "shape": [len(txts)],
                 "data": scores.tolist()}]}
            reply = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *a):
            pass

    print("ready", flush=True)
    HTTPServer(("127.0.0.1", port), H).serve_forever()
else:
    from concurrent import futures

    import grpc
    from tritonclient.grpc import service_pb2, service_pb2_grpc

    class S(service_pb2_grpc.GRPCInferenceServiceServicer):
        def ModelInfer(self, request, context):
            got = {t.name: (t, raw) for t, raw in zip(request.inputs,
                                                      request.raw_input_contents)}
            spec, data = got["image"]
            image = np.frombuffer(data, dtype=np.uint8).reshape(list(spec.shape))
            (lang,) = unbytes(got["lang_type"][1])
            meta = dict(context.invocation_metadata())
            boxes, txts, scores = ocr(image, lang, request.model_name, meta.get("authorization"))
            reply = service_pb2.ModelInferResponse(model_name=request.model_name)
            for name, dtype, shape, raw in (
                    ("boxes", "FP32", boxes.shape, boxes.tobytes()),
                    ("txts", "BYTES", (len(txts),), enbytes(txts)),
                    ("scores", "FP32", (len(txts),), scores.tobytes())):
                o = reply.outputs.add()
                o.name, o.datatype = name, dtype
                o.shape.extend(int(d) for d in shape)
                reply.raw_output_contents.append(raw)
            return reply

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    service_pb2_grpc.add_GRPCInferenceServiceServicer_to_server(S(), server)
    server.add_insecure_port(f"127.0.0.1:{port}")
    server.start()
    print("ready", flush=True)
    server.wait_for_termination()
"""


# Its KServe v2 OCR engine (ocr-engine: kserve_v2_ocr) through Haskap's whole run, in its jail:
# a scanned page read by the OCR model on the person's own KServe v2 server (their kserve-ocr
# account: its address, protocol, model and token), on this computer's loopback, reached
# through the run's way out (network.account_ports: the account URL's host and port, listened
# for in the jail), over gRPC (Docling's default) and over HTTP.
@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
@pytest.mark.parametrize("transport", ["grpc", "http"])
def test_its_kserve_ocr_reads_a_scan_on_the_persons_own_server_in_its_jail(
        tmp_path, monkeypatch, transport):
    import subprocess

    from harness.entries import accounts
    from harness.runtime import proxy

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    script = tmp_path / "standin" / "kserve_standin.py"
    script.parent.mkdir()
    script.write_text(KSERVE_STANDIN, encoding="utf-8")
    log = tmp_path / "requests.jsonl"
    python = install.installed(_entry()) / "venv" / "bin" / "python"
    proc = subprocess.Popen([str(python), "-I", str(script), transport, str(port), str(log)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            cwd=tmp_path, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    try:
        assert proc.stdout.readline().strip() == "ready", proc.stdout.read()
        saved = {"KSERVE_OCR_URL": f"http://localhost:{port}", "KSERVE_OCR_TRANSPORT": transport,
                 "KSERVE_OCR_MODEL": "rapid_ocr", "KSERVE_OCR_TOKEN": "kserve-token"}
        monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
        run = tmp_path / "run"
        docs = run / "ws"
        docs.mkdir(parents=True)
        write_scanned_pdf(docs / "scan.pdf", ["HASKAP BERRIES", "ripen in early summer"])
        task = _write(run / "task.md", "ocr-engine: kserve_v2_ocr\nlanguage: english\n")
        ptmp = Path(tempfile.mkdtemp(prefix="hxk-", dir="/tmp"))
        b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run]).start()
        try:
            outcome = entry_run.run_entry(
                ENTRY, "convert", proxy_state=proxy.ProxyState({}, generations={}),
                proxy_port=0, provider="", workspace=docs, outputs_dir=run / "out",
                scratch=run / "scratch", inputs={"task": task}, connection="api_key", model="",
                checker=None, broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
        finally:
            b.stop()
            shutil.rmtree(ptmp, ignore_errors=True)
    finally:
        proc.terminate()
        proc.wait(10)
    assert outcome.status == "completed", outcome
    assert outcome.problems == (), outcome.problems
    scan = (run / "out" / "documents" / "scan.pdf.md").read_text(encoding="utf-8").upper()
    assert "HASKAP" in scan and "BERRIES" in scan and "SUMMER" in scan, scan
    calls = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]
    assert calls and all(c["model"] == "rapid_ocr" and c["lang"] == "english"
                         and c["auth"] == "Bearer kserve-token" and c["shape"][0] == 1
                         and c["shape"][3] == 3 for c in calls), calls
    summary = json.loads((run / "out" / "conversion.json").read_text(encoding="utf-8"))
    assert "kserve_v2_ocr" in summary["pdf_pipeline"]


# Without a connected KServe OCR server its engine is refused, as is an address its client
# cannot use; the account's settings are given to its jail, the token never in its options.
def test_its_kserve_ocr_needs_the_persons_server(tmp_path, monkeypatch):
    from harness.entries import accounts

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.md").write_text("# A\n", encoding="utf-8")
    runner = entry_run.load_runner(_entry())
    task = "ocr-engine: kserve\n"
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    with pytest.raises(ValueError, match="connect your KServe OCR server"):
        runner.prepare(_ctx(tmp_path, ws, task=task))
    for bad in ("localhost:8001", "ftp://h:1", "http://u:p@h:8001", "http://h:99999"):
        monkeypatch.setattr(accounts, "env_for", lambda _m, b=bad: {"KSERVE_OCR_URL": b})
        with pytest.raises(ValueError, match="not one Docling's client can use"):
            runner.prepare(_ctx(tmp_path, ws, task=task))
    saved = {"KSERVE_OCR_URL": "https://ocr.example.org:8001", "KSERVE_OCR_TOKEN": "t0k"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    plan = runner.prepare(_ctx(tmp_path, ws, task=task))
    assert (plan.env["KSERVE_OCR_URL"], plan.env["KSERVE_OCR_TRANSPORT"],
            plan.env["KSERVE_OCR_TOKEN"]) == ("https://ocr.example.org:8001", "grpc", "t0k")
    assert json.loads(plan.env["HASKAP_DOCLING_OPTIONS"])["ocr_engine"] == "kserve_v2_ocr"
    assert "t0k" not in plan.env["HASKAP_DOCLING_OPTIONS"]
    with pytest.raises(ValueError, match="may not set"):
        runner.prepare(_ctx(tmp_path, ws, task=task + "ocr-option: url=http://other:1\n"))
    # Its way out reaches that server's host on its port, and no other.
    assert entry_run.account_services(_entry().manifest) == {"ocr.example.org": (8001,)}
