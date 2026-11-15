# tests/entries/test_docling_adapter.py
# Purpose: Runs the real, pinned Docling through its adapter in its own bubblewrap jail
#   (Haskap's entry broker) over a folder of documents made here (a Word file and a PDF
#   written byte by byte, an HTML page, a Markdown note, a file that is not what its name
#   says): each readable one comes out as Markdown and as Docling's JSON with its text and
#   tables, the unreadable one is named, the documents are left unchanged, and nothing
#   reaches a network (its one way out is a socket nothing answers). Also checks its
#   manifest (no model, no commands, read-only workspace, no torch or model in its
#   lockfile), that its upstream copy is the pinned commit unchanged, and the runner's
#   refusals.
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

def test_its_manifest_calls_no_model_and_runs_no_commands():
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
    assert all(i.kind == "files" and not i.required for i in point.inputs)


def test_its_upstream_copy_is_the_pinned_commit_unchanged():
    e = _entry()
    assert e.source_refusal() == ""
    assert (e.source_dir / "LICENSE").read_text().startswith("MIT License")


# Its lockfile carries no model runtime and no model: no torch, no Hugging Face client,
# no OCR engine, no ONNX runtime; and every requirement is hash-pinned.
def test_its_lockfile_has_no_model_runtime_and_every_package_is_hashed():
    lock = (_entry().adapter_dir / "requirements.lock").read_text()
    names = {ln.split("==")[0].strip().lower() for ln in lock.splitlines()
             if ln and not ln.startswith((" ", "#"))}
    assert not names & {"torch", "torchvision", "transformers", "docling-ibm-models",
                        "huggingface-hub", "onnxruntime", "rapidocr", "easyocr",
                        "tesserocr", "docling-slim", "docling"}
    assert {"docling-core", "docling-parse", "python-docx", "python-pptx", "openpyxl",
            "beautifulsoup4", "hatchling"} <= names
    pins = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    assert all("==" in ln and ln.rstrip().endswith("\\") for ln in pins)


# An entry that calls no model needs no connection, so it works on every one
# (harness.entries.support treats ``models.protocol: none`` so).
def test_an_entry_that_calls_no_model_works_on_every_connection():
    m = _entry().manifest
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(CONNECTIONS, "")


def _ctx(tmp_path: Path, workspace: Path, documents: Path | None = None) -> RunContext:
    e = _entry()
    for d in ("out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=tmp_path / "install", workspace=workspace,
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs={"documents": documents} if documents else {},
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
    assert Path(plan.env["DOCLING_ARTIFACTS_PATH"]).is_relative_to(tmp_path / "scratch")
    assert not any(k.endswith(("_KEY", "_TOKEN")) for k in plan.env)
    assert plan.rw == (tmp_path / "out", tmp_path / "scratch")
    assert ws in plan.ro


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
    assert summary["pdf_pipeline"] == "native"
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
