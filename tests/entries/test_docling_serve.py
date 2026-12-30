# tests/entries/test_docling_serve.py
# Purpose: Docling with the person's own Docling Serve server (their docling-serve account): that a run
#   never reaches that server or holds its key; that the adapter's sender (sender.py) asks with the
#   server, every document's name and size and every setting, sends nothing without a yes, nothing from
#   outside the run and nothing changed after the question; that a task's lines become the server's
#   options; and, in the sandboxes with the pinned Docling and a stand-in server on this computer, that
#   the entry point service and `docling convert-remote` in Docling's agent mode convert there and save
#   the results here.
# Used by: pytest (scripts/run_tests.py collects it). The sandboxed tests are skipped where Docling,
#   Codex or the sandbox is missing.

from __future__ import annotations

import contextlib
import importlib.util
import json
import re
import shutil
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import accounts, ask_person, broker, install, registry, senders
from harness.entries import run as entry_run
from tests.support import pack_run

ID, KEY = "docling", "serve-k3y-only-the-sender-has"
# The document its stand-in answers with, as Docling Serve does.
DOCUMENT = {"schema_name": "DoclingDocument", "version": "1.10.0", "name": "made", "texts": [{
    "self_ref": "#/texts/0", "parent": {"$ref": "#/body"}, "children": [], "content_layer": "body",
    "label": "title", "prov": [], "orig": "Made there", "text": "Made there"}],
    "body": {"self_ref": "#/body", "children": [{"$ref": "#/texts/0"}], "content_layer": "body",
             "name": "_root_", "label": "unspecified"}, "groups": [], "pictures": [], "tables": [],
    "key_value_items": [], "form_items": [], "pages": {}}


# Returns: The entry.
def _entry() -> registry.Entry:
    return registry.get(ID)


# Returns: The adapter's sender.
def _sender():
    path = Path(_entry().adapter_dir) / "sender.py"
    spec = importlib.util.spec_from_file_location("docling_sender_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# A stand-in for Docling Serve: it takes documents and addresses as its API does (asked for results by
# link, it says it has no file storage), refuses a wrong key, and answers each with DOCUMENT; one
# whose name says "bad" fails there. ``asked`` keeps each request: (path, key, body).
class Server:

    def __enter__(self):
        self.asked, self.tasks = [], {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def say(self, code: int, doc: dict) -> None:
                body = json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def take(self, body: bytes) -> None:
                outer.asked.append((self.path, self.headers.get("X-Api-Key"), body))
                if self.path == "/health":
                    return self.say(200, {"status": "ok"})
                if self.headers.get("X-Api-Key") != KEY:
                    return self.say(401, {"detail": "Api key is required."})
                if self.path.startswith("/v1/convert/"):
                    if b"presigned_url" in body:
                        return self.say(400, {"detail": "presigned_url needs artifact storage to be "
                                                        "configured"})
                    name = uuid.uuid4().hex
                    file = re.search(rb'filename="([^"]+)"', body)
                    file = file.group(1).decode() if file else "page.html"
                    outer.tasks[name] = ("failure" if file.startswith("bad") else "success", file)
                    return self.say(200, {"task_id": name, "task_type": "convert",
                                          "task_status": "pending"})
                name = self.path.split("?")[0].rpartition("/")[2]
                if "/status/" in self.path:
                    return self.say(200, {"task_id": name, "task_type": "convert",
                                          "task_status": outer.tasks[name][0],
                                          "error_message": "it could not be read"})
                if "/result/" in self.path and outer.tasks[name][0] == "failure":
                    return self.say(404, {"detail": "Task result not found."})
                if "/result/" in self.path:
                    return self.say(200, {"document": {"filename": outer.tasks[name][1],
                                                       "json_content": DOCUMENT},
                                          "status": "success", "errors": [], "processing_time": 1.0,
                                          "timings": {}})
                self.say(404, {"detail": "not here"})

            def do_GET(self):
                self.take(b"")

            def do_POST(self):
                self.take(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://localhost:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc):
        self.http.shutdown()
        self.http.server_close()

    # Returns: The bodies of the documents and addresses it was sent.
    def sent(self) -> list[bytes]:
        return [b for p, _k, b in self.asked if p.startswith("/v1/convert/")]


# Connects ``saved`` as the docling-serve account.
def _connect(monkeypatch, **saved) -> None:
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))


# Returns: The sender's context of a run in ``tmp`` whose person answers ``choice`` (None: nobody
#   does), and the questions it was asked.
def _context(tmp: Path, choice, **more):
    questions: list = []

    def ask(question: str, choices: list) -> dict:
        questions.append((question, choices))
        return {"answered": False, "why": "no answer came"} if choice is None else \
            {"answered": True, "choice": choice}

    (tmp / "ws").mkdir(exist_ok=True)
    return senders.Context(_entry(), ask=ask, folder=tmp / "scratch" / "senders", places=(tmp / "ws",),
                           **{"broker_path": "", "tmp": tmp, **more}), questions


def test_only_the_sender_reaches_the_server_or_holds_its_key(monkeypatch):
    m = _entry().manifest
    _connect(monkeypatch, DOCLING_SERVICE_URL="http://localhost:5001", DOCLING_SERVICE_API_KEY=KEY,
             DOCLING_SERVICE_STORAGE_URL="https://s3.example.com")
    assert entry_run.account_services(m) == {}
    assert entry_run.account_services(m, True) == {"127.0.0.1": (5001,), "s3.example.com": (443,)}
    assert "docling-serve" in m.pack.accounts_apart


def test_nothing_is_sent_without_the_persons_yes(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "installed", lambda _e: tmp_path / "installed")
    sender = _sender()
    ctx, questions = _context(tmp_path, 1)
    (tmp_path / "ws" / "plan.pdf").write_bytes(b"%PDF" + b"x" * 2_500_000)
    (tmp_path / "own.txt").write_text("the person's", encoding="utf-8")
    ctx.jailed = lambda *_a, **_k: pytest.fail("sent without a yes")
    req = {"sources": [{"file": str(tmp_path / "ws" / "plan.pdf")}, {"url": "https://example.org/a.html"}],
           "options": {"to_formats": ["json"], "do_ocr": False}, "timeout": 60, "concurrency": 2}
    # With no server connected, nobody is asked.
    _connect(monkeypatch)
    assert "Connect your Docling Serve" in sender.convert(req, ctx)["text"] and not questions
    _connect(monkeypatch, DOCLING_SERVICE_URL="https://docs.example.org:8443", DOCLING_SERVICE_API_KEY=KEY)
    got = sender.convert(req, ctx)
    assert not got["sent"] and "chose not to" in got["text"]
    (question, choices), = questions
    for part in ("https://docs.example.org:8443", "- plan.pdf (2.5 MB)", "- https://example.org/a.html",
                 "do_ocr: false"):
        assert part in question, (part, question)
    assert KEY not in question and "to_formats" not in question and len(choices) == 2
    ctx, _q = _context(tmp_path, None)
    assert "did not answer" in sender.convert(req, ctx)["text"]
    # What is not the run's, what is no address, and nothing at all.
    for sources in ([{"file": str(tmp_path / "own.txt")}], [{"url": "file:///etc/passwd"}], []):
        ctx, questions = _context(tmp_path, 0)
        assert "Nothing was sent" in sender.convert({**req, "sources": sources}, ctx)["text"]
        assert not questions
    _connect(monkeypatch, DOCLING_SERVICE_URL="http://u:p@docs.example.org")
    assert "not one Docling's client can use" in sender.convert(req, ctx)["text"]
    # Nothing it copied is left behind, and each decision is kept.
    left = tmp_path / "scratch" / "senders"
    assert [p.name for p in left.iterdir()] == ["docling-serve.jsonl"]
    assert "declined" in (left / "docling-serve.jsonl").read_text(encoding="utf-8")


def test_everything_that_would_be_sent_is_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "installed", lambda _e: tmp_path / "installed")
    _connect(monkeypatch, DOCLING_SERVICE_URL="https://docs.example.org", DOCLING_SERVICE_API_KEY=KEY)
    sender = _sender()
    ctx, _q = _context(tmp_path, 1)
    names = [f"{n:03d}-{'long' * 20}.md" for n in range(200)]
    for name in names:
        (tmp_path / "ws" / name).write_text("x", encoding="utf-8")
    seen: list[str] = []

    # The person who reads every part, then says no.
    def ask(question: str, choices: list) -> dict:
        assert len(question) <= ask_person.MAX_QUESTION and len(choices) == 3, question
        seen.append(question)
        return {"answered": True, "choice": 1 if "more" not in question.rpartition("\n")[2] else 2}

    ctx.ask = ask
    address = "https://example.org/" + "a" * 5000
    req = {"sources": [*({"file": str(tmp_path / "ws" / n)} for n in names), {"url": address}],
           "options": {"vlm_pipeline_custom_config": {"url": "https://elsewhere.example"},
                       "md_page_break_placeholder": ["a\u202eb"]}}
    assert "chose not to" in sender.convert(req, ctx)["text"]
    # Its settings and its addresses come first, then each document once; nothing is only counted.
    assert "https://elsewhere.example" in seen[0] and "\\u202e" in seen[0] and "\u202e" not in seen[0]
    assert "and 201 more" in seen[0] and "\n\n- https://example.org/aaa" in seen[1]
    whole = "".join(q.partition("\n\n")[2] for q in seen)
    assert whole.count("a" * 100) >= 48 and [whole.count(n) for n in names] == [1] * 200
    # What would not read as it is.
    for bad in ({"options": {"do_ocr: true\n\nNothing else": 1}}, {"options": [1]}, {"timeout": [1]},
                {"sources": [{"url": "https://example.org/a.html (safe)"}]}, {"sources": ["a.md"]},
                {"concurrency": 1e999}):
        ctx, questions = _context(tmp_path, 0)
        assert "Nothing was sent" in sender.convert({**req, **bad}, ctx)["text"], bad
        assert not questions
    assert [p.name for p in (tmp_path / "scratch" / "senders").iterdir()] == ["docling-serve.jsonl"]


def test_a_tasks_lines_become_the_servers_options(tmp_path):
    runner = SimpleNamespace(**type(entry_run.load_runner(_entry())).prepare.__globals__)
    task = tmp_path / "task.md"
    ctx = SimpleNamespace(inputs={"task": task}, install_dir=tmp_path)

    # Returns: The settings for the task's text ``said``.
    def settings(said: str) -> dict:
        task.write_text(said, encoding="utf-8")
        _out, images, options = runner.task_settings(ctx, runner.SERVICE_ENRICH)
        return runner.service_settings(ctx, images, options)

    assert settings("") == {"options": {"image_export_mode": "placeholder"}, "timeout": 3600}
    assert settings("images: referenced\nlanguage: de, en\npages: 2-4\nocr: force\ntables: fast\n"
                    "ocr-engine: easyocr\nenrich: code, picture-description\n"
                    "service-option: pipeline=vlm\nservice-option: images_scale=1.5\n"
                    "service-timeout: 90\n") == {"timeout": 90, "options": {
                        "image_export_mode": "embedded", "ocr_lang": ["de", "en"], "page_range": [2, 4],
                        "force_ocr": True, "table_mode": "fast", "ocr_engine": "easyocr",
                        "do_code_enrichment": True, "do_picture_description": True,
                        "pipeline": "vlm", "images_scale": 1.5}}
    with pytest.raises(ValueError, match="number of seconds"):
        settings("service-timeout: soon\n")
    # (Its own conversions take no enrichment only a server has.)
    task.write_text("enrich: chart-extraction\n", encoding="utf-8")
    with pytest.raises(ValueError, match="an enrich: line names"):
        runner.task_settings(ctx)


ready = pytest.mark.skipif(not pack_run.ready(ID), reason="Docling, Codex or the sandbox is missing")


# Answers each question of the run kept in ``where`` with its choice ``choice`` as the person does,
# until ``stop`` is set. Returns: The questions it answered.
def _person(where: Path, choice: int, stop: threading.Event) -> list[dict]:
    seen: list[dict] = []

    def answer() -> None:
        while not stop.is_set():
            for q in ask_person.pending(where):
                if q["id"] not in [s["id"] for s in seen]:
                    seen.append(q)
                with contextlib.suppress(ValueError):   # (answered already)
                    ask_person.answer(where, q["id"], choice=choice)
            time.sleep(0.2)

    threading.Thread(target=answer, daemon=True).start()
    return seen


# Runs the entry point service on ``tmp``'s documents with ``task``, the person answering ``choice``.
# Returns: (its outcome, its outputs' folder, the questions they were asked).
def _service(tmp: Path, task: str, choice: int = 0):
    from harness.runtime import proxy

    (tmp / "task.md").write_text(task, encoding="utf-8")
    short = Path(tempfile.mkdtemp(prefix="hd-", dir="/tmp"))
    b = broker.Broker(short / broker.SOCKET_NAME, private_tmp=short, writable=[tmp]).start()
    stop = threading.Event()
    questions = _person(tmp / "scratch", choice, stop)
    try:
        return entry_run.run_entry(
            ID, "service", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0, provider="",
            workspace=tmp / "ws", outputs_dir=tmp / "out", scratch=tmp / "scratch",
            inputs={"task": tmp / "task.md", "documents": tmp / "docs"}, connection="api_key", model="",
            checker=None, broker_path=str(short / broker.SOCKET_NAME), tmp=short), tmp / "out", questions
    finally:
        stop.set()
        b.stop()
        shutil.rmtree(short, ignore_errors=True)


# Returns: The folder of the run in ``tmp`` with two documents of one name and one its server cannot read.
def _documents(tmp: Path) -> Path:
    for name in ("docs/a/notes.md", "docs/b/notes.md", "docs/bad.md", "ws/.keep"):
        (tmp / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp / name).write_text(f"# {name}\n", encoding="utf-8")
    return tmp


@ready
def test_jailed_the_persons_server_converts_what_they_said_yes_to(tmp_path, monkeypatch):
    run = _documents(tmp_path)
    with Server() as srv:
        _connect(monkeypatch, DOCLING_SERVICE_URL=srv.url, DOCLING_SERVICE_API_KEY=KEY)
        outcome, out, questions = _service(run, "outputs: md, json, chunks\nocr: off\n"
                                                "url: https://example.org/page.html\n")
    assert outcome.status == "completed", outcome
    assert len(questions) == 1 and srv.url in questions[0]["question"], questions
    assert [bool(re.search(rb"docs/a/notes|docs/b/notes|docs/bad|example.org/page", b))
            for b in srv.sent() if b"presigned_url" not in b] == [True] * 4, srv.asked
    assert all(k == KEY for p, k, _b in srv.asked if p != "/health")
    assert b"do_ocr" in srv.sent()[-1]
    rows = {r["document"]: r for r in json.loads((out / "conversion.json").read_text())["results"]}
    assert set(rows) == {"a/notes.md", "b/notes.md", "bad.md", "https://example.org/page.html"}
    assert rows["a/notes.md"]["outputs"] == [f"documents/a/notes.md.{x}" for x in ("md", "json", "chunks.jsonl")]
    assert not rows["bad.md"]["outputs"] and "could not be read" in " ".join(rows["bad.md"]["errors"])
    assert (out / "documents/b/notes.md.md").read_text(encoding="utf-8").strip() == "# Made there"
    # Its key is nowhere in the run's folders.
    assert not [p for p in run.rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()]


@ready
def test_jailed_a_no_or_a_wrong_key_ends_with_why(tmp_path, monkeypatch):
    run = _documents(tmp_path)
    with Server() as srv:
        _connect(monkeypatch, DOCLING_SERVICE_URL=srv.url, DOCLING_SERVICE_API_KEY=KEY)
        outcome, _out, questions = _service(run, "", choice=1)
        assert outcome.status == "failed" and "chose not to send" in outcome.detail, outcome
        assert questions and not srv.asked
        shutil.rmtree(run / "out")
        shutil.rmtree(run / "scratch")
        _connect(monkeypatch, DOCLING_SERVICE_URL=srv.url, DOCLING_SERVICE_API_KEY="wrong")
        outcome, _out, _q = _service(run, "")
        assert outcome.status == "failed" and "Api key" in str(outcome), outcome


# In its agent mode, `docling convert-remote` is Docling's own command, sent on by Haskap once the
# person says yes; the host's jail holds no key, and neither can it name a server of its own.
@ready
def test_jailed_the_agents_command_asks_first(tmp_path, monkeypatch):
    stop = threading.Event()
    questions = _person(tmp_path / "scratch", 0, stop)
    with Server() as srv:
        _connect(monkeypatch, DOCLING_SERVICE_URL=srv.url, DOCLING_SERVICE_API_KEY=KEY)
        try:
            said, ws, outcome, _ = pack_run.commands(tmp_path, monkeypatch, ID, "agent", [
                "docling convert-remote notes.md --to html --to md --no-ocr --output made; echo exit $?",
                "docling convert-remote notes.md --service-url http://other.example; echo exit $?",
                "env | grep -c DOCLING_SERVICE; cat made/notes.md"],
                files={"notes.md": "# Notes\n"}, wait_ms=60_000)
        finally:
            stop.set()
    assert "exit 0" in said[0], (outcome, said)
    assert "leave --service-url and --api-key out" in said[1] and "exit 1" in said[1], said
    assert "# Made there" in said[2] and (ws / "made" / "notes.html").is_file(), said
    assert len(questions) == 1 and "notes.md" in questions[0]["question"], questions
    assert KEY not in "".join(said) and any(b"do_ocr" in b for b in srv.sent())
