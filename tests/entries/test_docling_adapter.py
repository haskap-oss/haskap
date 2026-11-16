# tests/entries/test_docling_adapter.py
# Purpose: Runs the real, pinned Docling through its adapter in its own bubblewrap jail
#   (Haskap's entry broker) over a folder of documents made here (a Word file and a PDF
#   written byte by byte, an HTML page, a Markdown note, a file that is not what its name
#   says): each readable one comes out as Markdown and as Docling's JSON with its text and
#   tables, the unreadable one is named, the documents are left unchanged, and nothing
#   reaches a network (its one way out is a socket nothing answers); and a PDF with a ruled
#   table and a scanned page (a picture of words, no text), whose table its pinned TableFormer
#   recovers and whose words its pinned Tesseract reads, offline on the CPU. Also checks its
#   manifest (no hosted model, no commands, read-only workspace), its lockfile (PyTorch as
#   the CPU-only builds, no other OCR engine), its pinned models and Tesseract (by revision
#   and sha256, Tesseract's the pins OCRmyPDF uses), that its upstream copy is the pinned
#   commit unchanged, and the runner's refusals and OCR language.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the
#   entry is not installed (`harness entries install docling`) or bubblewrap cannot start
#   a sandbox.

from __future__ import annotations

import hashlib
import json
import shutil
import socket
import tempfile
import zipfile
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from tests.entries.test_run_entry import _bwrap_works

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
def convert(workspace: Path, run_dir: Path, documents: Path | None = None):
    entry = registry.entries()[ENTRY]
    point = entry.manifest.entry_points[0]
    out, scratch = run_dir / "out", run_dir / "scratch"
    for d in (out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(entry=entry, entry_point=point, install_dir=install.installed(entry),
                     workspace=workspace, outputs_dir=out, scratch=scratch,
                     inputs={"documents": documents} if documents else {},
                     connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                     proxy_token="")
    plan = entry_run.load_runner(entry).prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxd-", dir="/tmp"))
    # The jail's one way out is a socket nothing answers: Docling reaches nothing.
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(ptmp / "relay.sock"))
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
    assert m.models.protocol == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "no-commands"
    assert m.controls["search_cap"] == "blocked" and m.network.hosts == ()
    assert m.sandbox.workspace == "ro"
    assert m.install.method == "pip-venv" and m.install.source_use == "package"
    point = m.entry_points[0]
    assert [(o.name, o.kind) for o in point.outputs] == [
        ("markdown", "document"), ("structure", "data"), ("summary", "data")]
    assert [(i.name, i.kind, i.required) for i in point.inputs] == [
        ("task", "task", False), ("documents", "files", False)]


def test_its_upstream_copy_is_the_pinned_commit_unchanged():
    e = _entry()
    assert e.source_refusal() == ""
    assert (e.source_dir / "LICENSE").read_text().startswith("MIT License")


# Its lockfile carries its models' runtime on the CPU only: PyTorch and torchvision as the
# PyTorch project's CPU builds (no CUDA libraries), docling-ibm-models and transformers; no
# other OCR engine and no ONNX runtime; and every requirement is hash-pinned.
def test_its_lockfile_has_cpu_models_only_and_every_package_is_hashed():
    lock = (_entry().adapter_dir / "requirements.lock").read_text()
    pins = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    names = {ln.split("==")[0].split(" @ ")[0].strip().lower() for ln in pins}
    assert not names & {"onnxruntime", "onnxruntime-gpu", "rapidocr", "easyocr",
                        "tesserocr", "docling-slim", "docling"}
    assert not any(n.startswith(("nvidia-", "triton")) for n in names), names
    assert {"docling-core", "docling-parse", "python-docx", "python-pptx", "openpyxl",
            "beautifulsoup4", "hatchling", "docling-ibm-models", "transformers", "pandas",
            "torch", "torchvision"} <= names
    for name in ("torch", "torchvision"):
        (line,) = [ln for ln in pins if ln.startswith(name + " @ ")]
        assert line.startswith(f"{name} @ https://download-r2.pytorch.org/whl/cpu/")
        assert "%2Bcpu-cp312" in line
    assert all(("==" in ln or " @ https://" in ln) and ln.rstrip().endswith("\\")
               for ln in pins)


@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_every_installed_package_is_open_source():
    import re

    from tests.entries.test_pr_agent_adapter import OPEN

    site = next((install.installed(_entry()) / "venv" / "lib").glob("python3*/site-packages"))
    closed = [info.name for info in site.glob("*.dist-info")
              if not OPEN.search(" ".join(re.findall(
                  r"^(?:License-Expression|License|Classifier: License ::.*?)[: ]+(.*)$",
                  (info / "METADATA").read_text(errors="replace"), re.MULTILINE)))]
    assert closed == []


# Its models: the layout model and TableFormer at the revisions Docling names, each file by
# its sha256, where Docling reads them; its Tesseract and language data are the very pins
# OCRmyPDF uses.
def test_its_models_and_tesseract_are_pinned():
    data = _entry().manifest.install.data
    models = {d.to: d for d in data if d.to.startswith("models/")}
    assert set(models) == {
        "models/docling-project--docling-layout-heron/" + f
        for f in ("config.json", "preprocessor_config.json", "model.safetensors")} | {
        f"models/docling-project--docling-models/model_artifacts/tableformer/{m}/{f}"
        for m in ("accurate", "fast") for f in ("tm_config.json", f"tableformer_{m}.safetensors")}
    for d in models.values():
        assert d.url.startswith("https://huggingface.co/docling-project/") and d.size
        assert ("/resolve/8f39ad3c0b4c58e9c2d2c84a38465abf757272d8/" in d.url
                or "/resolve/fc0f2d45e2218ea24bce5045f58a389aed16dc23/" in d.url)
    o = registry.get("ocrmypdf").manifest.install
    theirs = {(d.url, d.sha256) for d in (o.release["linux-x64"], *o.extra["linux-x64"],
                                          *o.data)}
    ours = {(d.url, d.sha256) for d in data if not d.to.startswith("models/")}
    assert ours == theirs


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
        (tmp_path / "task.md").write_text(task)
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
    (ws / "a.md").write_text("# A\n")
    plan = entry_run.load_runner(_entry()).prepare(_ctx(tmp_path, ws))
    assert plan.env["HF_HUB_OFFLINE"] == "1"
    assert plan.env["DOCLING_ARTIFACTS_PATH"] == str(tmp_path / "install" / "models")
    assert plan.env["PATH"].startswith(str(tmp_path / "install" / "tesseract" / "usr" / "bin"))
    assert plan.env["HASKAP_DOCLING_OCR_LANG"] == "eng"
    assert not any(k.endswith(("_KEY", "_TOKEN")) for k in plan.env)
    assert plan.rw == (tmp_path / "out", tmp_path / "scratch")
    assert ws in plan.ro


def test_its_ocr_language_is_the_tasks_and_only_one_it_holds(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.md").write_text("# A\n")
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
    md = {p.relative_to(out / "documents").as_posix(): p.read_text()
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
        doc = json.loads((out / "documents" / name).read_text())
        assert doc.get("schema_name") == "DoclingDocument" and doc.get("texts"), name
    summary = json.loads((out / "conversion.json").read_text())
    assert summary["pdf_pipeline"].startswith("standard") and summary["ocr_language"] == "eng"
    assert {r["document"] for r in summary["results"]} == {
        "broken.docx", "field.pdf", "harvest.docx", "notes/todo.md", "page.html"}
    kinds = {o.name for o in outcome.outputs}
    assert kinds == {"markdown", "structure", "summary"}
    assert _tree(docs) == before


@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_without_a_documents_input_it_reads_its_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "page.html").write_text(HTML, encoding="utf-8")
    outcome, out, _plan = convert(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    assert (out / "documents" / "page.html.md").read_text().startswith("# Haskap notes")


@pytest.mark.skipif(not _ready(), reason="docling is not installed here, or no sandbox")
def test_when_nothing_converts_it_fails_and_says_so(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "broken.docx").write_bytes(b"not a zip")
    (ws / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    outcome, out, _plan = convert(ws, tmp_path)
    assert outcome.status == "failed"
    assert "could not convert any" in outcome.detail
    assert json.loads((out / "conversion.json").read_text())["converted"] == 0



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


# Writes a scanned page at ``path``: a picture of words, with no text in the PDF.
def write_scanned_pdf(path: Path, lines: list[str]) -> None:
    from PIL import Image, ImageDraw, ImageFont

    page = Image.new("L", (1700, 2200), 255)
    draw = ImageDraw.Draw(page)
    font = ImageFont.load_default(size=80)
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
    table = (out / "documents" / "yields.pdf.md").read_text()
    assert "Haskap yields by variety" in table, table
    rows = [ln for ln in table.splitlines() if ln.startswith("|")]
    assert len(rows) >= 5, table
    for cell in ("Variety", "Borealis", "3.2 kg", "Tundra"):
        assert any(cell in r for r in rows), (cell, table)
    doc = json.loads((out / "documents" / "yields.pdf.json").read_text())
    assert len(doc.get("tables") or []) == 1
    scan = (out / "documents" / "scan.pdf.md").read_text().upper()
    assert "HASKAP" in scan and "BERRIES" in scan and "SUMMER" in scan, scan
    summary = json.loads((out / "conversion.json").read_text())
    assert summary["converted"] == 2 and summary["ocr_language"] == "eng"
    assert _entry().source_refusal() == ""
