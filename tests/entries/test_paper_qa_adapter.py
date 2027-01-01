# tests/entries/test_paper_qa_adapter.py
# Purpose: Runs the real, pinned PaperQA through its adapter in its own bubblewrap jail,
#   against a scripted model reached only through Haskap's relay with the run's grant
#   token: its own agent searches the given paper, gathers evidence, answers and completes
#   (each a tool call the scripted model makes), its embeddings are local (no embeddings
#   request is ever sent), and it writes a Markdown report whose answer cites the paper.
#   Also checks its manifest, that its upstream copy is the pinned commit unchanged, and
#   that the release wheels it runs are that commit's source byte for byte; and that each of
#   its PDF readers (pypdf, its default; pypdf-enhanced; PyMuPDF; Docling, on its pinned
#   models; nemotron-parse, its service stood in for by the scripted model) reads a small PDF
#   in the jail and the answer cites what it read.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, project_names, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support.sources import assert_source

PAPER = ("Haskap field notes. The haskap (Lonicera caerulea) is a blue honeysuckle berry. "
         "Its plants survive winters down to about -46 C, and its berries ripen in early "
         "summer, about two weeks before strawberries.\n")
QUESTION = "How cold-hardy is the haskap berry?"
# The text its nemotron reader is answered with for each page (as nemotron-parse would read it).
NEMOTRON_TEXT = "Nemotron read: haskap plants survive winters down to about -46 C."
# The agent's tool calls, in order (PaperQA's default tools).
AGENT_STEPS = [
    ("paper_search", {"query": "haskap cold hardiness", "min_year": None, "max_year": None}),
    ("gather_evidence", {"question": QUESTION}),
    ("gen_answer", {}),
    ("complete", {"has_successful_answer": True}),
]


# Returns: The scripted model's reply to a request without tools: a citation, an evidence
#   summary (JSON), or the answer citing the first context key in the prompt.
def text_for(body: dict) -> str:
    prompt = json.dumps(body.get("messages") or [])
    if "Provide the citation" in prompt:
        return "Haskap Growers. Haskap Field Notes. 2026."
    if "relevance_score" in prompt:
        return json.dumps({"summary": "Haskap plants survive winters to about -46 C.",
                           "relevance_score": 9})
    if "Answer the question below with the context" in prompt:
        context = prompt.split("Context:", 1)[1].split("---", 1)[0]
        key = re.search(r"pqac-[0-9a-f]{8}", context)
        return f"The haskap survives winters down to about -46 C ({key.group(0) if key else ''})."
    return "Done."


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    agent_turns: ClassVar[int] = 0
    lock = threading.Lock()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        with ScriptedModel.lock:
            ScriptedModel.seen.append({"path": self.path,
                                       "auth": self.headers.get("Authorization"),
                                       "body": body})
            n = len(ScriptedModel.seen)
            if self.path.endswith("/embeddings"):
                # Its dense embeddings, as Haskap's proxy answers them (a vector a text, the
                # same words nearer).
                texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
                data = [{"object": "embedding", "index": i,
                         "embedding": [float(t.lower().count(w)) + 0.01 for w in
                                       ("haskap", "berry", "cold", "lonicera", "c")]}
                        for i, t in enumerate(texts)]
                emb = json.dumps({"object": "list", "data": data, "model": body["model"],
                                  "usage": {"prompt_tokens": 5, "total_tokens": 5}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(emb)))
                self.end_headers()
                self.wfile.write(emb)
                return
            message: dict = {"role": "assistant", "content": None}
            finish = "stop"
            tools = [t.get("function", {}).get("name") for t in body.get("tools") or ()]
            if "markdown_bbox" in tools or "markdown_no_bbox" in tools:
                # Its nemotron reader's page, as NVIDIA's API answers it: the page's text in
                # one box (markdown_bbox), or as text alone (markdown_no_bbox).
                item = {"text": NEMOTRON_TEXT}
                if "markdown_bbox" in tools:
                    item.update(type="Text", bbox={"xmin": 0.1, "xmax": 0.9, "ymin": 0.1,
                                                   "ymax": 0.2})
                args = [[item]] if "markdown_bbox" in tools else [item]
                message["tool_calls"] = [{"id": f"call_{n}", "type": "function",
                                          "function": {"name": tools[0],
                                                       "arguments": json.dumps(args)}}]
                finish = "tool_calls"
            elif body.get("tools"):
                step = AGENT_STEPS[min(ScriptedModel.agent_turns, len(AGENT_STEPS) - 1)]
                ScriptedModel.agent_turns += 1
                message["tool_calls"] = [{"id": f"call_{n}", "type": "function",
                                          "function": {"name": step[0],
                                                       "arguments": json.dumps(step[1])}}]
                finish = "tool_calls"
            else:
                message["content"] = text_for(body)
        out = json.dumps({
            "id": f"chatcmpl-{n}", "object": "chat.completion", "created": 0,
            "model": body.get("model", "m"),
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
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


# Returns: A one-page PDF whose text is ``text`` (Helvetica, wrapped at about 70 characters),
#   written by hand: its objects, a content stream and its cross-reference table.
def tiny_pdf(text: str) -> bytes:
    import textwrap

    lines = textwrap.wrap(text, 70)
    esc = [x.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for x in lines]
    stream = ("BT /F1 12 Tf 16 TL 72 720 Td " + " ".join(f"({x}) Tj T*" for x in esc)
              + " ET").encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, xref)
    return bytes(out)


# Runs the answer entry point over ``run_dir``/papers with the scripted model: the paper is
#   the text notes, or (``pdf``) the same notes as a PDF; the task's first lines ``head``.
# Returns: (its Outcome, the requests the scripted model saw).
def scenario(run_dir: Path, head: str = "", pdf: bool = False, runner=None, project: str = ""
             ) -> tuple[entry_run.Outcome, list[dict]]:
    ScriptedModel.seen = []
    ScriptedModel.agent_turns = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    task = run_dir / "task.md"
    task.write_text(head + QUESTION + "\n", encoding="utf-8")
    papers = run_dir / "papers"
    papers.mkdir(exist_ok=True)
    if pdf:
        (papers / "haskap-notes.pdf").write_bytes(tiny_pdf(PAPER))
    else:
        (papers / "haskap-notes.txt").write_text(PAPER, encoding="utf-8")
    try:
        outcome = entry_run.run_entry(
            "paper-qa", "answer", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai",
            workspace=run_dir / "ws", outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs={"task": task, "documents": papers},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=runner, project=project)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, ScriptedModel.seen


def test_its_manifest_and_upstream_copy(monkeypatch):
    e = registry.entries()["paper-qa"]
    assert_source(e)
    m = e.manifest
    # One search per question through Haskap's search service, under the run's limits.
    assert m.network.search == "haskap" and m.controls["search"] == "recorded"
    assert m.controls["risky_commands"] == "no-commands"
    assert [o.kind for o in m.entry_points[0].outputs] == ["report", "data"]
    # (It runs on Linux and macOS: on one of them, the connection is what decides.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection
    # Its release wheels, pinned by hash: the versions the pinned tag released, its four PDF
    # readers among them (Docling's in its layer, with PyTorch's CPU-only build).
    lock = (e.adapter_dir / m.install.lockfile).read_text(encoding="utf-8")
    for name in ("paper-qa", "paper-qa-pypdf", "paper-qa-pymupdf", "paper-qa-nemotron"):
        assert f"{name}==2026.8.12 \\" in lock, name
    layer = m.install.environments["docling"]
    assert layer.layered
    docling = (e.adapter_dir / layer.lockfile).read_text(encoding="utf-8")
    assert "paper-qa-docling==2026.8.12 \\" in docling and "docling==2.80.0 \\" in docling
    assert "whl/cpu/torch-2.10.0%2Bcpu-" in docling and "nvidia-" not in docling
    # Docling's models, pinned, fetched the first time its reader is asked for.
    assert {f.to.split("/")[0] for f in m.install.optional_data["docling"].files} == {
        "docling-project--docling-layout-heron", "docling-project--docling-models", "RapidOcr"}
    # Its nemotron reader on NVIDIA's API or the person's own SageMaker endpoint.
    assert "integrate.api.nvidia.com" in m.network.hosts and m.network.input_hosts
    # Its Zotero papers (the person's library on Zotero's API, its files' storage) and its
    # Qdrant server, on the person's own accounts.
    assert {"api.zotero.org", "zoterofilestorage.s3.amazonaws.com"} <= set(m.network.hosts)
    assert set(m.accounts) == {"nvidia", "aws-sagemaker", "zotero", "qdrant",
                               "nemotron-server", "qdrant-server", "zotero-desktop",
                               "semantic-scholar"}
    # Its clinical trials tool's ClinicalTrials.gov API.
    assert "clinicaltrials.gov" in m.network.hosts
    # Its qdrant extra in the main environment; its local extra (sentence-transformers) in
    # the docling layer, on the same PyTorch; its zotero extra in a layer of its own (two of
    # its packages built from source), each the versions its own lockfile pins.
    assert "qdrant-client==1.17.1 \\" in lock
    assert "sentence-transformers==5.3.0 \\" in docling
    zotero = m.install.environments["zotero"]
    assert zotero.layered and zotero.builds
    assert "pyzotero==1.11.0 \\" in (e.adapter_dir / zotero.lockfile).read_text(encoding="utf-8")
    # Its local embedding model, pinned, fetched the first time a task names it.
    assert "model.safetensors" in {f.to for f in
                                   m.install.optional_data["st-all-minilm-l6-v2"].files}


def _installed():
    e = registry.entries().get("paper-qa")
    return install.installed(e) if e is not None else None


@pytest.mark.skipif(_installed() is None, reason="PaperQA is not installed here")
def test_the_wheels_it_runs_are_the_pinned_source():
    e = registry.entries()["paper-qa"]
    site = install.venv_site_packages(_installed() / "venv")[0]
    # (Its Docling layer is installed on x86-64 Linux only.)
    layer = next(iter(install.venv_site_packages(_installed() / "envs" / "docling")), None)
    packages = e.source_dir / "packages"
    for package, src, where in (
            ("paperqa", e.source_dir / "src" / "paperqa", site),
            ("paperqa_pypdf", packages / "paper-qa-pypdf" / "src" / "paperqa_pypdf", site),
            ("paperqa_pymupdf", packages / "paper-qa-pymupdf" / "src" / "paperqa_pymupdf", site),
            ("paperqa_nemotron", packages / "paper-qa-nemotron" / "src" / "paperqa_nemotron",
             site),
            *((("paperqa_docling", packages / "paper-qa-docling" / "src" / "paperqa_docling",
                layer),) if layer is not None else ())):
        built = where / package
        theirs = {p.relative_to(built).as_posix() for p in built.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
        ours = {p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()}
        # The only file the build adds is the version it writes from git.
        assert theirs - ours == {"version.py"}, package
        assert ours <= theirs, package
        assert all(filecmp.cmp(built / f, src / f, shallow=False) for f in ours), package


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_it_runs_jailed_and_answers_from_the_paper_with_citations(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    report = next(o for o in outcome.outputs if o.name == "report")
    assert report.kind == "report" and report.path.name == "report.md"
    text = report.path.read_text(encoding="utf-8")
    assert "-46 C" in text and "## References" in text and "haskap-notes.txt" in text
    record = json.loads(next(o for o in outcome.outputs if o.name == "answer").path.read_text(encoding="utf-8"))
    assert record["status"] == "success" and record["evidence"]
    # Only its model and its dense embeddings (its default text-embedding-3-small, at Haskap's
    # embeddings route), only through the relay, only with the grant token.
    assert seen and {s["path"] for s in seen} == {"/chat/completions", "/embeddings"}
    assert {s["body"]["model"] for s in seen if s["path"] == "/embeddings"} == {
        "text-embedding-3-small"}
    assert all(s["auth"].startswith("Bearer hx-") for s in seen)
    assert any("Lonicera caerulea" in json.dumps(s["body"]) for s in seen)
    # Its own agent ran: it chose each of its tools.
    called = [s["body"] for s in seen if s["body"].get("tools")]
    assert len(called) >= len(AGENT_STEPS)


# Its preset, metadata lookups and settings from the task's first lines; the question follows.
def test_its_preset_details_and_settings_come_from_the_task():
    import importlib.util

    import pytest

    spec = importlib.util.spec_from_file_location(
        "haskap_test_pqa_runner", registry.get("paper-qa").adapter_dir / "runner.py")
    r = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r)
    q, preset, details, settings, reader, roles, index = r.task_settings(
        "preset: high_quality\ndetails: on\npaperqa: answer.evidence_k=15\nreader: Docling\n"
        "What do haskap berries need?")
    assert (q, preset, details, settings, reader, roles, index) == (
        "What do haskap berries need?", "high_quality", True, ["answer.evidence_k=15"],
        "docling", {}, "papers")
    # Its three model roles, each a model on the run's connection, kept with their own case.
    _q, _p, _d, _s, _r, roles, _i = r.task_settings(
        "summary: gpt-4.1-mini\nagent: GPT-4.1\nenrichment: o3\nQ")
    assert roles == {"summary": "gpt-4.1-mini", "agent": "GPT-4.1", "enrichment": "o3"}
    # An "index: answers" line has a later search read its prior answers, not the papers.
    assert r.task_settings("index: answers\nQ")[6] == "answers"
    assert r.task_settings("Q")[6] == "papers"
    for bad in ("preset: turbo\nQ", "paperqa: llm=gpt-x\nQ", "paperqa: agent.agent_llm=x\nQ",
                "reader: grobid\nQ", "index: prior\nQ"):
        with pytest.raises(ValueError):
            r.task_settings(bad)
    assert "api.crossref.org" in registry.get("paper-qa").manifest.network.hosts
    # Its nemotron reader: NVIDIA's API (a host of its manifest's) on the person's key; another
    # server its api_params name, that host (https only); SageMaker in the region named, on
    # their AWS credentials; nothing without the account it needs.
    nvidia = {"NVIDIA_API_KEY": "nvapi-x"}
    assert r.nemotron_hosts({}, nvidia) == ((), nvidia)
    doc = r.settings_doc([('parsing.reader_config.api_params={"api_base": '
                           '"https://nim.example.org/v1"}'), "parsing.reader_config.dpi=200"])
    assert doc["parsing"]["reader_config"]["dpi"] == 200
    assert r.nemotron_hosts(doc["parsing"]["reader_config"]["api_params"], nvidia) == (
        ("nim.example.org",), nvidia)
    aws = {"AWS_ACCESS_KEY_ID": "AKIA", "AWS_SECRET_ACCESS_KEY": "s"}
    assert r.nemotron_hosts({"model_name": "sagemaker/nvidia/nemotron-parse",
                             "aws_region": "eu-west-1"}, aws) == (
        ("runtime.sagemaker.eu-west-1.amazonaws.com",), aws)
    for params, keys in (({}, {}), ({"api_base": "http://10.0.0.2:8000/v1"}, nvidia),
                         ({"model_name": "sagemaker/x"}, nvidia),
                         ({"model_name": "sagemaker/x", "aws_region": "mars"}, aws)):
        with pytest.raises(ValueError):
            r.nemotron_hosts(params, keys)
    assert r.uses("paperqa_docling", "", [
        "parsing.reader_config.failover_parser=paperqa_docling.parse_pdf_to_pages"])
    assert not r.uses("paperqa_docling", "pymupdf", [])


# Zotero desktop's PDFs are copies in its home, which its jail may write: what a run writes there
# never reaches the person's own file, a hard link an older Haskap left there is taken away, and a
# changed file of theirs is copied again.
def test_zotero_desktops_pdfs_are_copies(tmp_path):
    from adapters.paper_qa_adapter import runner

    mine = tmp_path / "Zotero" / "storage" / "ABCD1234" / "My paper.pdf"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"%PDF my paper")
    storage, cache = tmp_path / "Zotero" / "storage", tmp_path / "home" / "zotero-desktop"
    cache.mkdir(parents=True)
    held = cache / "ABCD1234.pdf"
    for left in (held, cache / ".ABCD1234.pdf.part", cache / "GONE1234.pdf"):
        os.link(mine, left)
    for _ in range(2):
        runner.zotero_cache(storage, cache)
        assert [p.name for p in cache.iterdir()] == [held.name]
        assert held.read_bytes() == mine.read_bytes() and mine.stat().st_nlink == 1
    held.write_bytes(b"%PDF by a run")
    assert mine.read_bytes() == b"%PDF my paper"
    mine.write_bytes(b"%PDF my paper, corrected")
    runner.zotero_cache(storage, cache)
    assert held.read_bytes() == mine.read_bytes() and not os.path.samefile(held, mine)
    # A link a run left under the PDF's name is replaced, never written through.
    other = tmp_path / "other.txt"
    other.write_text("theirs")
    held.unlink()
    held.symlink_to(other)
    runner.zotero_cache(storage, cache)
    assert other.read_text() == "theirs" and held.read_bytes() == mine.read_bytes()
    # One it left in the folder's own place is no way to the person's files: one of theirs with two names keeps both.
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    os.link(other, theirs / "again.txt")
    shutil.rmtree(cache)
    cache.symlink_to(theirs, target_is_directory=True)
    runner.zotero_cache(storage, cache)
    assert [p.name for p in theirs.iterdir()] == ["again.txt"]
    assert not cache.is_symlink() and [p.name for p in cache.iterdir()] == [held.name]


# Its local embeddings, Zotero papers and Qdrant vector store, from the task's first lines.
def test_its_local_embeddings_zotero_papers_and_qdrant_come_from_the_task():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "haskap_test_pqa_runner_sources", registry.get("paper-qa").adapter_dir / "runner.py")
    r = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r)
    text = ('embedding: hybrid-st-all-MiniLM-L6-v2\nzotero: q="haskap berries" limit=10 '
            "qmode=everything\nqdrant: https://abc.eu-central.aws.cloud.qdrant.io:443 berries\n"
            "What do haskap berries need?")
    q, _, _, settings, _, _, _ = r.task_settings(text)
    assert q == "What do haskap berries need?"
    assert settings == ["embedding=hybrid-st-all-MiniLM-L6-v2"]
    assert r.st_model("st-sentence-transformers/all-MiniLM-L6-v2") == r.st_model(
        "st-all-MiniLM-L6-v2") == r.ST_MODELS["all-MiniLM-L6-v2"]
    assert r.task_sources(text) == (
        {"q": "haskap berries", "limit": 10, "qmode": "everything"},
        {"where": "https://abc.eu-central.aws.cloud.qdrant.io", "collection": "berries"})
    assert r.task_sources("zotero: on\nqdrant: local\nQ") == (
        {}, {"where": "local", "collection": "paper-qa"})
    assert r.task_sources('zotero: collection="My thesis"\nQ')[0] == {
        "collection_name": "My thesis"}
    # A model that is not pinned (the README's own declares no licence), an option ZoteroDB
    # does not take, a Qdrant server not on https port 443.
    for bad in ("embedding: st-multi-qa-MiniLM-L6-cos-v1\nQ",):
        with pytest.raises(ValueError):
            r.task_settings(bad)
    for bad in ("zotero: format=bibtex\nQ", "zotero: limit=many\nQ",
                "qdrant: http://qdrant.example.org\nQ",
                "qdrant: https://qdrant.example.org:6333\nQ", "qdrant: local a b\nQ"):
        with pytest.raises(ValueError):
            r.task_sources(bad)
    # Its Hugging Face cache for the run: the pinned commit's snapshot a link to its files.
    import tempfile as tf

    with tf.TemporaryDirectory() as d:
        home = r.st_cache(Path(d), r.ST_MODELS["all-MiniLM-L6-v2"], Path(d) / "files")
        repo = home / "hub" / "models--sentence-transformers--all-MiniLM-L6-v2"
        assert (repo / "refs" / "main").read_text(encoding="utf-8") == r.ST_MODELS["all-MiniLM-L6-v2"][2]
        assert (repo / "snapshots" / r.ST_MODELS["all-MiniLM-L6-v2"][2]).readlink() == (
            Path(d) / "files")


# Its `pqa search`: the papers' index (built, kept in its home) searched for the task's words.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_search_lists_the_papers_that_match_from_a_kept_index(tmp_path, monkeypatch):
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    (tmp_path / "ws").mkdir()
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "haskap-notes.txt").write_text(PAPER, encoding="utf-8")
    (papers / "other.txt").write_text("Notes on concrete curing times in winter.\n" * 20, encoding="utf-8")
    ScriptedModel.seen = []
    ScriptedModel.agent_turns = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    task = tmp_path / "task.md"
    task.write_text("Lonicera caerulea\n", encoding="utf-8")
    try:
        outcome = entry_run.run_entry(
            "paper-qa", "search", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "documents": papers}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    found = json.loads((tmp_path / "out" / "search.json").read_text(encoding="utf-8"))
    assert [r["file"] for r in found["results"]][:1] == ["haskap-notes.txt"], found
    assert "haskap-notes.txt" in (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    # Its index is kept in its home for the next question or search.
    assert any((tmp_path / "home" / "paper-qa" / "projects" / project_names.of(tmp_path / "ws") / "indexes").iterdir())


# Its prior-answers index ("index: answers"): an answer writes its answer into the index kept
# for the papers folder, and a later search reads those answers back, so earlier work is reused
# (PaperQA's `pqa --index answers search`); the search answers from the index, no model asked. A search on
# another project is given none of them.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_answers_index_lets_a_later_search_reuse_earlier_work(tmp_path, monkeypatch):
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    # First answer a question: its answer is written into the prior-answers index in its home.
    (tmp_path / "a" / "ws").mkdir(parents=True)
    outcome, _ = scenario(tmp_path / "a", project="lab-1")
    assert outcome.status == "completed", outcome
    answers_index = tmp_path / "home" / "paper-qa" / "projects" / "lab-1" / "indexes" / "answers"
    assert answers_index.is_dir(), list((tmp_path / "home").rglob("*"))[:20]
    # Now search those prior answers (no papers index read, no model asked).
    ScriptedModel.seen = []
    ScriptedModel.agent_turns = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    papers = tmp_path / "b" / "papers"
    papers.mkdir(parents=True)
    (papers / "haskap-notes.txt").write_text(PAPER)
    task = tmp_path / "b" / "task.md"
    task.write_text("index: answers\nhaskap\n")

    def search(project: str):
        for d in ("ws", "out", "scratch"):
            shutil.rmtree(tmp_path / "b" / d, ignore_errors=True)
        (tmp_path / "b" / "ws").mkdir()
        return entry_run.run_entry(
            "paper-qa", "search", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=tmp_path / "b" / "ws",
            outputs_dir=tmp_path / "b" / "out", scratch=tmp_path / "b" / "scratch",
            inputs={"task": task, "documents": papers}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(), project=project,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)

    try:
        other = search("other-2")
        said = tmp_path / "b" / "out" / "search.json"
        assert not said.exists() or not json.loads(said.read_text())["results"], other
        outcome = search("lab-1")
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    found = json.loads((tmp_path / "b" / "out" / "search.json").read_text())
    assert found["index"] == "answers" and found["results"], found
    assert any("-46 C" in r["answer"] and QUESTION in r["question"]
               for r in found["results"]), found
    assert ScriptedModel.seen == []


# Runs the answer entry point over the notes as a PDF, read by its PDF reader ``reader`` ("" for
#   its default), and checks it answered from it, citing it.
# Returns: (the requests the scripted model saw, its answer record).
def _reads_the_pdf(tmp_path: Path, reader: str, parse_pdf: str, runner=None):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, head=f"reader: {reader}\n" if reader else "", pdf=True,
                             runner=runner)
    assert outcome.status == "completed", outcome
    text = next(o for o in outcome.outputs if o.name == "report").path.read_text(encoding="utf-8")
    assert "-46 C" in text and "## References" in text and "haskap-notes.pdf" in text
    record = json.loads((tmp_path / "out" / "answer.json").read_text(encoding="utf-8"))
    assert record["status"] == "success" and record["evidence"]
    assert record["parse_pdf"] == parse_pdf, record["parse_pdf"]
    return seen, record


# Its PDF readers that read the PDF's own text: pypdf (its default, as a plain install of
# PaperQA reads), pypdf with pdfplumber (its enhanced extra) and PyMuPDF; each read the paper's
# text in the jail (the scripted model is asked about what it read).
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
@pytest.mark.parametrize("reader, parse_pdf", [
    ("", "paperqa_pypdf.reader.parse_pdf_to_pages"),
    ("pypdf-enhanced", "paperqa_pypdf.reader.parse_pdf_to_pages"),
    ("pymupdf", "paperqa_pymupdf.reader.parse_pdf_to_pages")])
def test_its_pdf_readers_read_a_pdf_in_the_jail(tmp_path, reader, parse_pdf):
    seen, _ = _reads_the_pdf(tmp_path, reader, parse_pdf)
    assert any("Lonicera caerulea" in json.dumps(s["body"]) for s in seen)


# Its Docling reader: its layer's Docling, its pinned layout, table and OCR models on the CPU
# (from its artifacts path; the jail has no other network), reading the PDF in the jail.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_docling_reader_reads_a_pdf_in_the_jail_on_its_pinned_models(tmp_path):
    e = registry.get("paper-qa")
    if install.optional_ready(e, "docling") is None:
        pytest.skip("Docling's models are not fetched here (they are the first time a task "
                    "asks for reader: docling)")
    seen, _ = _reads_the_pdf(tmp_path, "docling", "paperqa_docling.reader.parse_pdf_to_pages")
    assert any("Lonicera caerulea" in json.dumps(s["body"]) for s in seen)


# Its nemotron reader: each page rendered and sent to nemotron-parse (its service stood in for
# by the scripted model, at the address its api_params name, as a server of the person's own
# would be), on the person's NVIDIA key, and what it answered is the paper PaperQA cites.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_nemotron_reader_reads_a_pdf_through_nemotron_parse(tmp_path, monkeypatch):
    from dataclasses import replace

    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda m: {"NVIDIA_API_KEY": "nvapi-test"})
    real = entry_run.load_runner(registry.get("paper-qa"))

    class StoodIn:
        def prepare(self, ctx):
            plan = real.prepare(ctx)
            # NVIDIA's API (its default api_base) stood in for by the scripted model.
            # Its key in a private file of the run's scratch, never in its environment.
            keys = Path(plan.env["HASKAP_PQA_ACCOUNTS"])
            assert plan.hosts == () and json.loads(keys.read_text(encoding="utf-8")) == {
                "NVIDIA_API_KEY": "nvapi-test"}
            if os.name != "nt":  # Windows has no permission bits: its access lists decide
                assert keys.stat().st_mode & 0o777 == 0o600
            assert "nvapi-test" not in json.dumps([plan.env, plan.argv])
            base = json.dumps({"api_base": plan.env["OPENAI_API_BASE"]})
            return replace(plan, argv=(*plan.argv,
                                       f"--setting=parsing.reader_config.api_params={base}"))

        def interpret(self, *a, **kw):
            return real.interpret(*a, **kw)

    seen, _ = _reads_the_pdf(tmp_path, "nemotron", "paperqa_nemotron.reader.parse_pdf_to_pages",
                             runner=StoodIn())
    parsed = [s for s in seen if s["body"].get("model") == "nvidia/nemotron-parse"]
    assert parsed and all(s["auth"] == "Bearer nvapi-test" for s in parsed)
    # Each page went as a picture (a data URI), and what it answered is what PaperQA read.
    assert all("data:image/" in json.dumps(s["body"]["messages"]) for s in parsed)
    assert any(NEMOTRON_TEXT in json.dumps(s["body"]) for s in seen if s not in parsed)


# Returns: Whether ``host`` can be reached from this suite (HASKAP_NETWORK_ALLOW names it).
def _online(host: str) -> bool:
    import os
    import socket

    if host not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


# Its nemotron reader reaches NVIDIA's API itself, through the run's one way out (the jail's
# proxy setting, its TLS its own): what answers is NVIDIA, not Haskap (a key that is not one
# refused; since 2026-11-16 NVIDIA answers that its hosted nemotron-parse has reached its end
# of life, 410, so its reader is used on a server of the person's own or on SageMaker).
@pytest.mark.skipif(not _ready() or not _online("integrate.api.nvidia.com"),
                    reason="PaperQA, bubblewrap or integrate.api.nvidia.com is missing")
def test_its_nemotron_reader_reaches_nvidias_api_through_its_way_out(tmp_path, monkeypatch):
    from harness.entries import accounts

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "env_for", lambda m: {"NVIDIA_API_KEY": "not-a-key"})
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, head="reader: nemotron\n", pdf=True)
    assert outcome.status == "failed"
    assert re.search(r"Error code: (401|403|404|410)", outcome.detail), outcome.detail
    assert not any(s["body"].get("model") == "nvidia/nemotron-parse" for s in seen)


# Its nemotron reader on SageMaker: aiobotocore reaches the region's SageMaker runtime itself
# (the run's host of its own, named by its api_params), on the person's AWS credentials read
# from its private file; credentials that are not ones are refused by AWS, not by Haskap.
@pytest.mark.skipif(not _ready() or not _online("runtime.sagemaker.us-west-2.amazonaws.com"),
                    reason="PaperQA, bubblewrap or SageMaker's runtime is missing")
def test_its_nemotron_reader_reaches_sagemaker_on_the_persons_credentials(tmp_path,
                                                                          monkeypatch):
    from harness.entries import accounts

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "AWS_ACCESS_KEY_ID": "AKIAEXAMPLENOTAKEY00", "AWS_SECRET_ACCESS_KEY": "not-a-secret"})
    (tmp_path / "ws").mkdir()
    head = ('reader: nemotron\npaperqa: parsing.reader_config.api_params='
            '{"model_name": "sagemaker/nvidia/nemotron-parse"}\n')
    outcome, _ = scenario(tmp_path, head=head, pdf=True)
    assert outcome.status == "failed"
    assert re.search(r"UnrecognizedClient|InvalidSignature|security token", outcome.detail), \
        outcome.detail


# Its local extra: a sentence-transformers model (its pinned all-MiniLM-L6-v2, read offline
# from the run's Hugging Face cache) embeds the paper and the question on the CPU in the jail,
# so no embeddings request is sent anywhere.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_local_embeddings_run_in_the_jail_on_its_pinned_model(tmp_path):
    e = registry.get("paper-qa")
    if install.optional_ready(e, "st-all-minilm-l6-v2") is None or not (
            _installed() / "envs" / "docling").is_dir():
        pytest.skip("its local embedding model is not fetched here (it is the first time a "
                    "task names it), or its PyTorch layer is not installed")
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, head="embedding: st-all-MiniLM-L6-v2\n")
    assert outcome.status == "completed", outcome
    assert "-46 C" in (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert seen and "/embeddings" not in {s["path"] for s in seen}


# Its qdrant extra in Qdrant's local mode: the paper added to a Docs whose texts index is its
# QdrantVectorStore, kept in its home, and answered from (its Docs API); a second question
# loads the collection again (QdrantVectorStore.load_docs), so the paper it already holds is
# not read or cited again.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_qdrant_vector_store_is_kept_in_its_home(tmp_path, monkeypatch):
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    for run in ("a", "b"):
        (tmp_path / run / "ws").mkdir(parents=True)
        outcome, seen = scenario(tmp_path / run, head="qdrant: local berries\n", project="lab-1")
        assert outcome.status == "completed", outcome
        record = json.loads((tmp_path / run / "out" / "answer.json").read_text(encoding="utf-8"))
        assert record["qdrant"] == {"where": "local", "collection": "berries"}
        assert "-46 C" in record["answer"] and "haskap-notes.txt" in (
            tmp_path / run / "out" / "report.md").read_text(encoding="utf-8")
        asked_citation = any("Provide the citation" in json.dumps(s["body"]) for s in seen)
        assert asked_citation == (run == "a"), run
    assert (tmp_path / "home/paper-qa/projects/lab-1/qdrant/collection/berries").is_dir()


# A stand-in for Zotero's web API: the library's one item with its PDF attached, and that file.
class StandInZotero(ScriptedModel):
    keys: ClassVar[list[str]] = []

    def do_GET(self):
        StandInZotero.keys.append(self.headers.get("Authorization") or "")
        path, _, query = self.path.partition("?")
        if path == "/users/4242/items/top":
            first = "start=0" in query or "start=" not in query
            item = {"key": "ITEM0001", "version": 1, "library": {"type": "user", "id": 4242},
                    "links": {"attachment": {
                        "href": "https://api.zotero.org/users/4242/items/PDF00001",
                        "type": "application/json", "attachmentType": "application/pdf"}},
                    "data": {"key": "ITEM0001", "itemType": "journalArticle",
                             "title": "Haskap field notes", "date": "2026",
                             "creators": [{"creatorType": "author", "lastName": "Grower"}]}}
            body, kind = json.dumps([item] if first else []).encode(), "application/json"
        elif path == "/users/4242/items/PDF00001/file":
            body, kind = tiny_pdf(PAPER), "application/pdf"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Total-Results", "1")
        self.end_headers()
        self.wfile.write(body)


# Its zotero extra, as its README shows: paperqa.contrib.ZoteroDB lists the person's library
# with their key, downloads each item's PDF once into its storage, and each is added to the
# Docs it answers from under its Zotero citation key (the ask program run on its installation,
# Zotero's API and the model stood in for on loopback).
@pytest.mark.skipif(_installed() is None, reason="PaperQA is not installed here")
def test_its_zotero_papers_are_read_from_the_persons_library(tmp_path):
    import subprocess

    from adapters._shared import offline

    root = _installed()
    if not (root / "envs" / "zotero").is_dir():
        pytest.skip("its zotero layer is installed on Linux only")
    ScriptedModel.seen, StandInZotero.keys = [], []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), StandInZotero)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    keys = tmp_path / "accounts.json"
    keys.write_text(json.dumps({"ZOTERO_API_KEY": "zot-key", "ZOTERO_LIBRARY_ID": "4242"}), encoding="utf-8")
    for d in ("papers", "index", "out", "storage"):
        (tmp_path / d).mkdir()
    shim = registry.get("paper-qa").adapter_dir / "shim"
    stand_in = ("import os, runpy\nfrom pyzotero import _client\n"
                "real = _client.Zotero.__init__\n"
                "def init(self, *a, **k):\n    real(self, *a, **k)\n"
                "    self.endpoint = os.environ['HASKAP_TEST_ZOTERO']\n"
                "_client.Zotero.__init__ = init\n"
                "runpy.run_module('haskap_pqa_ask', run_name='__main__')\n")
    env = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": "/usr/bin:/bin",
           "PYTHONPATH": str(shim), "PYTHONDONTWRITEBYTECODE": "1", "OPENAI_API_KEY": "hx-test",
           "OPENAI_API_BASE": base, "OPENAI_BASE_URL": base, "HF_HUB_OFFLINE": "1",
           "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False",
           "HASKAP_PQA_ACCOUNTS": str(keys), "HASKAP_TEST_ZOTERO": base,
           **offline.tiktoken_env(root)}
    try:
        done = subprocess.run(
            [str(root / "venv" / "bin" / "python"), "-c", stand_in,
             "--question", QUESTION, "--papers", str(tmp_path / "papers"),
             "--index", str(tmp_path / "index"), "--out", str(tmp_path / "out"),
             "--model", "openai/gpt-4.1-mini", "--api-base", base,
             "--zotero", json.dumps({"limit": 5}), "--zotero-storage",
             str(tmp_path / "storage")], env=env, cwd=tmp_path, capture_output=True,
            text=True, timeout=600, check=False)
    finally:
        srv.shutdown()
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-3000:]
    record = json.loads((tmp_path / "out" / "answer.json").read_text(encoding="utf-8"))
    key = "Grower_Haskapfieldnotes_2026_ITEM0001"
    assert record["zotero_papers"] == {key: {"title": "Haskap field notes",
                                             "file": "PDF00001.pdf"}}
    assert record["evidence"] and record["evidence"][0]["document"] == key
    assert (tmp_path / "storage" / "PDF00001.pdf").read_bytes().startswith(b"%PDF")
    assert set(StandInZotero.keys) == {"Bearer zot-key"}
    assert "-46 C" in (tmp_path / "out" / "report.md").read_text(encoding="utf-8")


# Its shim deletes the runs file of account keys as soon as it has read it, before any model or
# agent code runs, and takes only its own keys from it.
def test_its_shim_deletes_the_runs_account_file_once_read(tmp_path, monkeypatch):
    import importlib.util
    import os

    shim = registry.get("paper-qa").adapter_dir / "shim"
    spec = importlib.util.spec_from_file_location("haskap_pqa_ask_t", shim / "haskap_pqa_ask.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    f = tmp_path / "accounts.json"
    f.write_text(json.dumps({"NVIDIA_API_KEY": "nv-test", "PATH": "/evil"}), encoding="utf-8")
    monkeypatch.setenv("HASKAP_PQA_ACCOUNTS", str(f))
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    path = os.environ["PATH"]
    mod.load_accounts()
    assert os.environ["NVIDIA_API_KEY"] == "nv-test" and os.environ["PATH"] == path
    monkeypatch.delenv("NVIDIA_API_KEY")
    assert not f.exists() and "HASKAP_PQA_ACCOUNTS" not in os.environ
    # Each model role gets its own LiteLLM config at Haskap's proxy; an OpenAI-route model keeps
    # its tool-call parameters, an Anthropic-route one does not need them.
    oai = mod._llm_config("openai/gpt-4.1-mini", "http://127.0.0.1:9/v1", 60.0)
    assert oai["model_list"][0]["litellm_params"] == {
        "model": "openai/gpt-4.1-mini", "api_base": "http://127.0.0.1:9/v1",
        "allowed_openai_params": ["tools", "tool_choice"]}
    ant = mod._llm_config("anthropic/claude-x", "http://127.0.0.1:9", 60.0)
    assert "allowed_openai_params" not in ant["model_list"][0]["litellm_params"]


# Its Zotero papers reach Zotero's web API itself, through the run's one way out: a key that
# is not one is refused by Zotero, not by Haskap.
@pytest.mark.skipif(not _ready() or not _online("api.zotero.org"),
                    reason="PaperQA, bubblewrap or api.zotero.org is missing")
def test_its_zotero_papers_reach_zoteros_api_through_its_way_out(tmp_path, monkeypatch):
    from harness.entries import accounts, homes

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "ZOTERO_API_KEY": "notakeynotakeynotakey000", "ZOTERO_LIBRARY_ID": "1"})
    (tmp_path / "ws").mkdir()
    outcome, _ = scenario(tmp_path, head="zotero: limit=1\n")
    assert outcome.status == "failed"
    assert re.search(r"403|Forbidden|Invalid key|UserNotAuthorised", outcome.detail), \
        outcome.detail


# The person's own servers, each on its account (network.account_ports: the address's host on
# its port, on this computer's loopback listened for in the jail): a "qdrant: server" line, a
# "zotero: desktop" line and its nemotron reader's own server, from the task and the accounts;
# the more local embedding models pinned, each one whose licence is declared.
def test_its_own_servers_and_more_local_models_come_from_the_task_and_accounts():
    import importlib.util

    from harness.entries import accounts

    spec = importlib.util.spec_from_file_location(
        "haskap_test_pqa_runner_servers", registry.get("paper-qa").adapter_dir / "runner.py")
    r = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r)
    m = registry.get("paper-qa").manifest
    assert m.network.account_ports == {"NEMOTRON_PARSE_URL": (8000,),
                                       "QDRANT_SERVER_URL": (6333,),
                                       "ZOTERO_LOCAL_URL": (23119,)}
    for acc, url_var, other in (r.QDRANT_SERVER, r.ZOTERO_DESKTOP, r.NEMOTRON_SERVER):
        assert acc in m.accounts and m.account_use[acc].why
        assert [f.env for f in accounts.ACCOUNTS[acc].fields] == [url_var, other]
    assert r.task_sources('zotero: desktop q="haskap" limit=3\nqdrant: server berries\nQ') == (
        {"desktop": True, "q": "haskap", "limit": 3},
        {"where": "server", "collection": "berries"})
    assert r.task_sources("zotero: desktop\nQ")[0] == {"desktop": True}
    assert r.server_url("http://localhost:6333/", "Qdrant server") == "http://localhost:6333"
    for bad in ("ftp://localhost:6333", "http://u:p@localhost:6333", "http://localhost:6333/?a=1"):
        with pytest.raises(ValueError, match="not one PaperQA can use"):
            r.server_url(bad, "Qdrant server")
    # Its nemotron reader on the person's server: reached at the account's address, with its
    # key, or the placeholder its reader needs to send when the server asks for none.
    own = {"NEMOTRON_PARSE_URL": "http://localhost:8000/v1"}
    assert r.nemotron_hosts({"api_base": "http://localhost:8000/v1"}, own) == (
        (), {"NVIDIA_API_KEY": r.NO_KEY})
    assert r.nemotron_hosts({"api_base": "http://localhost:8000/v1"},
                            {**own, "NEMOTRON_PARSE_API_KEY": "k"})[1] == {"NVIDIA_API_KEY": "k"}
    with pytest.raises(ValueError):
        r.nemotron_hosts({"api_base": "http://localhost:9999/v1"}, own)
    # Every pinned local model has its optional set, and only declared-open ones are pinned.
    sets = m.install.optional_data
    for name, (set_id, repo, commit) in r.ST_MODELS.items():
        assert set_id in sets and r.st_model(f"st-{name}") == r.ST_MODELS[name]
        assert all(f"/{repo}/resolve/{commit}/" in f.url for f in sets[set_id].files)
        assert {f.to for f in sets[set_id].files} >= {"config.json", "modules.json",
                                                      "model.safetensors"}
    assert "multi-qa-MiniLM-L6-cos-v1" not in r.ST_MODELS


# A stand-in for the person's own Qdrant server: its REST API (the calls qdrant-client's
# AsyncQdrantClient makes for PaperQA's QdrantVectorStore: its version, a collection's
# existence, creation and info, points upserted, queried and scrolled), each answered by
# qdrant-client's own local mode in memory, run on the installed PaperQA's Python; each request
# (its method, path and api-key header) recorded as a JSON line. Run as: python -I STANDIN PORT LOG.
QDRANT_STANDIN = r"""
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from qdrant_client import QdrantClient, models

port, log = int(sys.argv[1]), sys.argv[2]
db = QdrantClient(":memory:")


def dump(x):
    return x.model_dump(mode="json") if hasattr(x, "model_dump") else x


class H(BaseHTTPRequestHandler):
    def _answer(self, result, status=200):
        body = json.dumps({"result": result, "status": "ok", "time": 0.0}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _go(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        path = self.path.split("?", 1)[0].rstrip("/")
        with open(log, "a") as f:
            f.write(json.dumps({"method": self.command, "path": path,
                                "key": self.headers.get("api-key")}) + "\n")
        parts = path.strip("/").split("/")
        if path == "":
            return self._raw({"title": "qdrant", "version": "1.17.1"})
        name = parts[1]
        if parts[2:] == ["exists"]:
            return self._answer({"exists": db.collection_exists(name)})
        if parts[2:] == [] and self.command == "PUT":
            db.create_collection(name, vectors_config=models.VectorParams(**body["vectors"]))
            return self._answer(True)
        if parts[2:] == [] and self.command == "GET":
            return self._answer(dump(db.get_collection(name)))
        if parts[2:] == [] and self.command == "DELETE":
            return self._answer(db.delete_collection(name))
        if parts[2:] == ["points"]:
            db.upsert(name, points=[models.PointStruct(**p) for p in body["points"]])
            return self._answer({"operation_id": 0, "status": "completed"})
        if parts[2:] == ["points", "query"]:
            q = models.QueryRequest(**body)
            got = db.query_points(name, query=q.query, using=q.using, limit=q.limit or 10,
                                  with_payload=True if q.with_payload is None else q.with_payload,
                                  with_vectors=True if q.with_vector is None else q.with_vector)
            return self._answer(dump(got))
        if parts[2:] == ["points", "scroll"]:
            points, nxt = db.scroll(name, limit=body.get("limit", 10),
                                    offset=body.get("offset"),
                                    with_payload=body.get("with_payload", True),
                                    with_vectors=body.get("with_vector", True))
            return self._answer({"points": [dump(p) for p in points], "next_page_offset": nxt})
        self._answer({"error": path}, 404)

    def _raw(self, doc):
        body = json.dumps(doc).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_PUT = do_POST = do_DELETE = _go

    def log_message(self, *a):
        pass


print("ready", flush=True)
ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
"""


def _free_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# Its Qdrant vector store on the person's own Qdrant server (a "qdrant: server" line, their
# qdrant-server account's address and key), in its jail: the paper's passages upserted into the
# collection on the server (the stand-in, on this computer's loopback, reached through the
# run's way out and listened for in the jail) and queried back for the answer, with its key.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_qdrant_vector_store_is_on_the_persons_own_server(tmp_path, monkeypatch):
    import subprocess

    from harness.entries import accounts

    port = _free_port()
    script = tmp_path / "standin" / "qdrant_standin.py"
    script.parent.mkdir()
    script.write_text(QDRANT_STANDIN, encoding="utf-8")
    log = tmp_path / "qdrant.jsonl"
    python = install.venv_python(_installed() / "venv")
    # (Windows' Python needs SYSTEMROOT for its sockets.)
    env = {"HOME": str(tmp_path), "PATH": os.environ.get("PATH", "") if sys.platform == "win32"
           else "/usr/bin:/bin", **({"SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows")}
                                   if sys.platform == "win32" else {})}
    proc = subprocess.Popen([str(python), "-I", str(script), str(port), str(log)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            cwd=tmp_path, env=env)
    try:
        assert proc.stdout.readline().strip() == "ready", proc.stdout.read()
        monkeypatch.setattr(accounts, "env_for", lambda _m: {
            "QDRANT_SERVER_URL": f"http://localhost:{port}", "QDRANT_SERVER_API_KEY": "qk-1"})
        (tmp_path / "run" / "ws").mkdir(parents=True)
        outcome, _seen = scenario(tmp_path / "run", head="qdrant: server berries\n")
    finally:
        proc.terminate()
        proc.wait(10)
    assert outcome.status == "completed", outcome
    record = json.loads((tmp_path / "run" / "out" / "answer.json").read_text(encoding="utf-8"))
    assert record["qdrant"] == {"where": "server", "collection": "berries"}
    assert "-46 C" in record["answer"]
    calls = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]
    done = {(c["method"], c["path"]) for c in calls}
    assert {("PUT", "/collections/berries"), ("PUT", "/collections/berries/points"),
            ("POST", "/collections/berries/points/query")} <= done, done
    assert {c["key"] for c in calls if c["path"].startswith("/collections")} == {"qk-1"}


# A stand-in for Zotero desktop's local API (Zotero 7's, at /api: the same as its web API for
# the person's own library, users/0), which answers an attachment's file with a redirect to
# the file in the Zotero data folder's storage/, as Zotero desktop does.
class StandInZoteroDesktop(BaseHTTPRequestHandler):
    seen: ClassVar[list[str]] = []
    storage: ClassVar[Path] = Path("/nonexistent")

    def do_GET(self):
        path, _, query = self.path.partition("?")
        StandInZoteroDesktop.seen.append(path)
        if path == "/api/users/0/items/top":
            first = "start=0" in query or "start=" not in query
            item = {"key": "ITEM0001", "version": 1, "library": {"type": "user", "id": 0},
                    "links": {"attachment": {
                        "href": "http://localhost:23119/api/users/0/items/PDF00001",
                        "type": "application/json", "attachmentType": "application/pdf"}},
                    "data": {"key": "ITEM0001", "itemType": "journalArticle",
                             "title": "Haskap field notes", "date": "2026",
                             "creators": [{"creatorType": "author", "lastName": "Grower"}]}}
            body = json.dumps([item] if first else []).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Total-Results", "1")
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/users/0/items/PDF00001/file":
            self.send_response(302)
            self.send_header("Location", (StandInZoteroDesktop.storage / "PDF00001"
                                          / "haskap-notes.pdf").as_uri())
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def log_message(self, *a):
        pass


# Its Zotero papers from Zotero desktop on this computer (a "zotero: desktop" line, the person's
# zotero-desktop account: its local API's address and their data folder), in its jail: the
# library listed through the local API (the stand-in, on loopback, reached through the run's
# way out), its attachment the PDF of the data folder's storage/ (put where ZoteroDB keeps the
# PDFs it has, in its home), added under its citation key and answered from; no key is sent.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_zotero_papers_come_from_zotero_desktop_on_this_computer(tmp_path, monkeypatch):
    from harness.entries import accounts, homes

    if not (_installed() / "envs" / "zotero").is_dir():
        pytest.skip("its zotero layer is installed on Linux only")
    data = tmp_path / "Zotero"
    (data / "storage" / "PDF00001").mkdir(parents=True)
    (data / "storage" / "PDF00001" / "haskap-notes.pdf").write_bytes(tiny_pdf(PAPER))
    StandInZoteroDesktop.seen, StandInZoteroDesktop.storage = [], data / "storage"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), StandInZoteroDesktop)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "ZOTERO_LOCAL_URL": f"http://localhost:{srv.server_address[1]}",
        "ZOTERO_DATA_DIR": str(data)})
    try:
        (tmp_path / "run" / "ws").mkdir(parents=True)
        outcome, _seen = scenario(tmp_path / "run", head="zotero: desktop limit=5\n")
    finally:
        srv.shutdown()
    assert outcome.status == "completed", outcome
    record = json.loads((tmp_path / "run" / "out" / "answer.json").read_text(encoding="utf-8"))
    key = "Grower_Haskapfieldnotes_2026_ITEM0001"
    assert record["zotero_papers"] == {key: {"title": "Haskap field notes",
                                             "file": "PDF00001.pdf"}}
    assert any(e["document"] == key and e["file"] == "zotero/PDF00001.pdf"
               for e in record["evidence"]), record["evidence"]
    assert "-46 C" in record["answer"]
    assert "/api/users/0/items/top" in StandInZoteroDesktop.seen
    [kept] = (tmp_path / "home" / "paper-qa" / "projects").glob("*/zotero-desktop/PDF00001.pdf")
    assert kept.read_bytes() == (data / "storage" / "PDF00001" / "haskap-notes.pdf").read_bytes()


# Its nemotron reader on the person's own nemotron-parse server (their nemotron-server account's
# address, no key: a NIM on this computer), in its jail: each page sent to that server (the
# scripted model standing in, on loopback, reached through the run's way out), its api_base the
# account's, and what it read is the paper PaperQA cites.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_nemotron_reader_reads_on_the_persons_own_server(tmp_path, monkeypatch):
    from harness.entries import accounts

    nim = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=nim.serve_forever, daemon=True).start()
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "NEMOTRON_PARSE_URL": f"http://localhost:{nim.server_address[1]}/v1"})
    try:
        seen, _ = _reads_the_pdf(tmp_path, "nemotron",
                                 "paperqa_nemotron.reader.parse_pdf_to_pages")
    finally:
        nim.shutdown()
    parsed = [s for s in seen if s["body"].get("model") == "nvidia/nemotron-parse"]
    assert parsed and all(s["auth"] == "Bearer no-key" for s in parsed)
    assert all(s["path"] == "/v1/chat/completions" for s in parsed)
    assert any(NEMOTRON_TEXT in json.dumps(s["body"]) for s in seen if s not in parsed)


# More of its local extra's models: all-MiniLM-L12-v2 (Apache-2.0, pinned as optional data,
# fetched the first time a task names it) embeds the paper and the question on the CPU in the
# jail, from the run's Hugging Face cache; no embeddings request is sent.
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_other_local_embedding_models_run_in_the_jail(tmp_path):
    e = registry.get("paper-qa")
    if install.optional_ready(e, "st-all-minilm-l12-v2") is None or not (
            _installed() / "envs" / "docling").is_dir():
        pytest.skip("all-MiniLM-L12-v2 is not fetched here (it is the first time a task names "
                    "it), or its PyTorch layer is not installed")
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, head="embedding: st-all-MiniLM-L12-v2\n")
    assert outcome.status == "completed", outcome
    assert "-46 C" in (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert seen and "/embeddings" not in {s["path"] for s in seen}


# Its clinical trials tool (its clinical_trials preset's clinical_trials_search): its agent
# searches the live, public ClinicalTrials.gov API itself from the jail, through the run's one
# way out (clinicaltrials.gov, a host of its manifest's), reads each trial it found, gathers
# evidence from them and answers citing them (ClinicalTrials.gov's identifiers in its
# references), the model and embeddings stood in for.
@pytest.mark.skipif(not _ready() or not _online("clinicaltrials.gov"),
                    reason="PaperQA, bubblewrap or clinicaltrials.gov is missing")
def test_its_clinical_trials_tool_searches_clinicaltrials_gov(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(sys.modules[__name__], "AGENT_STEPS", [
        ("clinical_trials_search", {"query": "honeysuckle"}),
        ("gather_evidence", {"question": QUESTION}),
        ("gen_answer", {}),
        ("complete", {"has_successful_answer": True}),
    ])
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, head="preset: clinical_trials\n")
    assert outcome.status == "completed", outcome
    record = json.loads((tmp_path / "out" / "answer.json").read_text(encoding="utf-8"))
    assert re.search(r"ClinicalTrials\.gov Identifier: NCT\d{8}", record["references"]), record
    assert any(e["document"].startswith("NCT") or "Clinical Trial" in e["document"]
               for e in record["evidence"]), record["evidence"]
    # The trials it read were embedded and summarised by the run's model (through the relay).
    assert any("CLINICAL TRIAL" in json.dumps(s["body"]) or "NCT" in json.dumps(s["body"])
               for s in seen if s["path"] == "/chat/completions")


# The person's Semantic Scholar key: given to a run whose papers' metadata is looked up
# (details: on, or its parsing.use_doc_details setting), from the run's private file only
# (never its environment or command line), and read in the jail by PaperQA's own Semantic
# Scholar client as its x-api-key; with the suite online, api.semanticscholar.org itself
# answers the key (one that is not a key refused, 403).
@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_its_metadata_lookups_send_the_persons_semantic_scholar_key(tmp_path, monkeypatch):
    from dataclasses import replace

    from harness.entries import accounts

    r = entry_run.load_runner(registry.get("paper-qa"))
    assert accounts.ACCOUNTS["semantic-scholar"].fields[0].env == "SEMANTIC_SCHOLAR_API_KEY"
    m = registry.get("paper-qa").manifest
    assert "semantic-scholar" in m.accounts and m.account_use["semantic-scholar"].why
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "haskap_test_pqa_runner_s2", registry.get("paper-qa").adapter_dir / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.looks_up(True, []) and not mod.looks_up(False, [])
    assert mod.looks_up(False, ["parsing.use_doc_details=true"])
    assert not mod.looks_up(True, ["parsing.use_doc_details=false"])
    online = _online("api.semanticscholar.org")
    if online:
        monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "env_for",
                        lambda _m: {"SEMANTIC_SCHOLAR_API_KEY": "s2-not-a-key"})
    probe = (
        "import json, os, sys\n"
        "import haskap_pqa_ask as h\n"
        "h.load_accounts()\n"
        "from paperqa.clients.semantic_scholar import (SEMANTIC_SCHOLAR_BASE_URL,\n"
        "    semantic_scholar_headers)\n"
        "out = {'headers': semantic_scholar_headers(), 'status': None}\n"
        "if sys.argv[2] == 'online':\n"
        "    import httpx\n"
        "    out['status'] = httpx.get(SEMANTIC_SCHOLAR_BASE_URL + '/graph/v1/paper/search',\n"
        "        params={'query': 'haskap', 'limit': 1}, headers=out['headers'],\n"
        "        timeout=30).status_code\n"
        "open(os.path.join(sys.argv[1], 'answer.json'), 'w').write(json.dumps(out))\n"
        "open(os.path.join(sys.argv[1], 'report.md'), 'w').write('# probe\\n\\n## References\\n')\n")
    plans = []

    written = []

    class Probe:
        def prepare(self, ctx):
            plan = r.prepare(ctx)
            plans.append(plan)
            # The run's key file, as the shim will find it (it deletes it once read).
            if "HASKAP_PQA_ACCOUNTS" in plan.env:
                keys = Path(plan.env["HASKAP_PQA_ACCOUNTS"])
                written.append((json.loads(keys.read_text(encoding="utf-8")), keys.stat().st_mode & 0o777))
            out = plan.argv[plan.argv.index("--out") + 1]
            return replace(plan, argv=(plan.argv[0], "-c", probe, out,
                                       "online" if online else "offline"))

        def interpret(self, *a, **kw):
            return r.interpret(*a, **kw)

    (tmp_path / "ws").mkdir()
    outcome, _ = scenario(tmp_path, head="details: on\n", runner=Probe())
    plan = plans[0]
    # (Private by its mode on Linux and macOS; on Windows, which has no mode bits, by the
    # access list it inherits from the run's private scratch folder.)
    assert [(keys, mode if sys.platform != "win32" else 0o600) for keys, mode in written] == [
        ({"SEMANTIC_SCHOLAR_API_KEY": "s2-not-a-key"}, 0o600)]
    # Gone once the shim has read it, before any of PaperQA's own code ran.
    assert not Path(plan.env["HASKAP_PQA_ACCOUNTS"]).exists()
    assert "s2-not-a-key" not in json.dumps([plan.env, plan.argv])
    got = json.loads((tmp_path / "out" / "answer.json").read_text(encoding="utf-8"))
    assert got["headers"] == {"x-api-key": "s2-not-a-key"}, (outcome, got)
    if online:
        assert got["status"] == 403, got
    # Without metadata lookups, no key is given.
    plans.clear()
    (tmp_path / "b" / "ws").mkdir(parents=True)
    scenario(tmp_path / "b", runner=Probe())
    assert "HASKAP_PQA_ACCOUNTS" not in plans[0].env


# Its steps are watched in the package as PaperQA lays it out: paperqa.agents has a function "main"
# besides its module of that name (its __init__.py), and it is the module that is watched.
def test_its_steps_are_said_from_the_module_its_agent_runs_in(tmp_path):
    files = {
        "paperqa/__init__.py": "",
        "paperqa/agents/__init__.py": "from .main import run\n\n\ndef main():\n    pass\n",
        "paperqa/agents/main.py": "async def get_directory_index():\n    return 'index'\n\n\n"
                                  "async def run():\n    return await get_directory_index()\n",
        "paperqa/agents/env.py": "class PaperQAEnvironment:\n    async def reset(self):\n"
                                 "        pass\n\n    async def step(self, action):\n"
                                 "        return None, 0, True\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    shim = registry.get("paper-qa").adapter_dir / "shim"
    got = subprocess.run(
        [sys.executable, "-c", (
            f"import sys; sys.path[:0] = [{str(tmp_path)!r}, {str(shim)!r}]\n"
            "import asyncio\nimport haskap_pqa_ask as h\nh.say_steps()\n"
            "from paperqa.agents import run\nprint(asyncio.run(run()))\n")],
        capture_output=True, text=True, timeout=60, check=False)
    assert got.stdout.splitlines() == ["Reading the papers into its index", "index"], got.stderr
