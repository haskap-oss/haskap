# tests/support/crewai_world.py
# Purpose: Runs the real, pinned crewAI through its adapter in its own jail for a test: a scripted
#   stand-in model (Chat Completions, whole or streamed), Haskap's search and fetch stood in on the
#   same address, the entry broker and the adapter's own run.
# Used by: tests/entries/test_crewai_adapter.py, tests/entries/test_crewai_connections.py,
#   tests/entries/test_crewai_terminal.py.

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from collections.abc import Callable
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from harness.entries import broker, install, registry, search_service
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker

USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def entry():
    return registry.entries()["crewai"]


def ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(entry()) is not None and _bwrap_works()


# Returns: The names of the tools a request offers.
def tools_of(body: dict) -> list[str]:
    return [t["function"]["name"] for t in body.get("tools") or []]


# Returns: Every message of a request as one text.
def text_of(body: dict) -> str:
    return json.dumps(body.get("messages") or [], ensure_ascii=False)


# A scripted reply: text, or calls of tools [(name, arguments)].
def say(text: str) -> dict:
    return {"role": "assistant", "content": text}


def call(*calls: tuple[str, dict]) -> dict:
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"call_{i}_{name}", "type": "function",
         "function": {"name": name, "arguments": json.dumps(args)}}
        for i, (name, args) in enumerate(calls)]}


# Returns: A server answering Chat Completions with ``script(body, n)`` (a message, or an (status,
#   dict) error), and Haskap's search and fetch; ``seen`` keeps every request.
def serve(script: Callable[[dict, int], object], *, pages: dict | None = None):
    seen: list[dict] = []
    lock = threading.Lock()

    class Stand(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                              or b"{}")
            with lock:
                n = sum(1 for s in seen if s["path"].endswith("/chat/completions"))
                seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                             "body": body})
            if self.path == search_service.PATH:
                return self._send({"results": [
                    {"title": "Haskap yields", "url": "https://example.org/yield",
                     "snippet": "Yield is 3 kg a plant."}], "left": None})
            if self.path == search_service.FETCH_PATH:
                url = body.get("url")
                text = (pages or {}).get(url, "Haskap yields 3 kg a plant.")
                return self._send({"url": url, "title": "Haskap", "text": text, "left": 1})
            got = script(body, n)
            if isinstance(got, tuple):
                return self._send(got[1], got[0])
            finish = "tool_calls" if got.get("tool_calls") else got.pop("finish", "stop")
            base = {"id": f"c{n}", "created": 1, "model": body.get("model", "m")}
            if not body.get("stream"):
                return self._send({**base, "object": "chat.completion", "usage": USAGE, "choices": [
                    {"index": 0, "message": got, "finish_reason": finish}]})
            delta = {k: v for k, v in got.items() if v is not None}
            for i, c in enumerate(delta.get("tool_calls") or []):
                c["index"] = i
            chunks = [{**base, "object": "chat.completion.chunk", "choices": [
                          {"index": 0, "delta": delta, "finish_reason": None}]},
                      {**base, "object": "chat.completion.chunk", "usage": USAGE, "choices": [
                          {"index": 0, "delta": {}, "finish_reason": finish}]}]
            out = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
            self._raw(out + b"data: [DONE]\n\n", "text/event-stream")

        def _send(self, doc, status=200):
            self._raw(json.dumps(doc).encode(), "application/json", status)

        def _raw(self, out, ctype, status=200):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Stand)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


class Checker:
    # The run's safety check: allows everything but ``refuse``, and keeps what it was asked.
    def __init__(self, run_dir, refuse=()):
        self.run_dir, self.refuse, self.asked = run_dir, refuse, []

    async def check(self, action, **kw):
        self.asked.append(action)
        no = any(r in str(action) for r in self.refuse)
        return risk_checker.Decision(not no, "refused" if no else "fine")


# The person on the run's page (of run folder ``tmp_path``/record), who answers each question once
#   with the next of ``answers``, then with the last of them again; yields what they were asked.
#   (A question just answered can still be listed as waiting for a moment.)
@contextmanager
def person(tmp_path: Path, *answers: str):
    from harness.entries import ask_person

    asked: list[str] = []
    stop, left = threading.Event(), list(answers)

    def answer():
        rec, done = tmp_path / "record", set()
        while not stop.wait(0.2):
            for q in ask_person.pending(rec):
                if q["id"] in done:
                    continue
                done.add(q["id"])
                asked.append(q["question"])
                ask_person.answer(rec, q["id"], left.pop(0) if len(left) > 1 else left[0])

    threading.Thread(target=answer, daemon=True).start()
    try:
        yield asked
    finally:
        stop.set()


# Runs entry point ``point`` on ``task`` with the scripted model ``script``.
# Returns: what came out: outcome, seen (every request), out (the outputs folder), record
#   (run.json), checker, scratch, ws, log (what its programs printed).
def run(tmp_path: Path, monkeypatch, point: str, task: str, script, *, files: dict | None = None,
        documents: dict | None = None, web: bool = False, pages: dict | None = None,
        refuse=(), timeout_s: int | None = 240, state=None, port: int | None = None,
        provider: str = "openai", connection: str = "api_key", model: str = "openai/gpt-4.1-mini",
        controls=None, cap: dict | None = None, runs_dir: str = "record"):
    from tests.entries.test_entry_search import FakeBackend

    monkeypatch.setattr(search_service, "backend_for", lambda st, route: (
        (FakeBackend(search_service.counter_of(st)), "") if web else (None, "no search here")))
    if web:
        # A page read through Haskap's own proxy (a run on the real proxy) is stood in too.
        from harness.providers.search import fetch as research_fetch

        def fetched(url, **_kw):
            text = (pages or {}).get(url, "Haskap yields 3 kg a plant.")
            return research_fetch.FetchResult(
                requested_url=url, final_url=url, status=200, content_type="text/html",
                byte_count=len(text), sha256="0" * 64, title="Haskap", fetched_at="now",
                truncated=False, text=text, address="127.0.0.1")

        monkeypatch.setattr(research_fetch, "fetch", fetched)
    srv, seen = serve(script, pages=pages)
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir="/tmp"))
    ws, rec = tmp_path / "ws", tmp_path / runs_dir
    for d in (ws, rec):
        d.mkdir(exist_ok=True)
    for rel, text in (files or {}).items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text) if isinstance(text, bytes) else p.write_text(text, encoding="utf-8")
    inputs = {"task": tmp_path / "task.md"}
    inputs["task"].write_text(task, encoding="utf-8")
    if documents is not None:
        docs = tmp_path / "docs"
        for rel, text in documents.items():
            p = docs / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text) if isinstance(text, bytes) else p.write_text(text, encoding="utf-8")
        inputs["documents"] = docs
    checker = Checker(rec, refuse)
    events: list[dict] = []
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "crewai", point, proxy_state=state or proxy.ProxyState({}, generations={}),
            proxy_port=port or srv.server_address[1], provider=provider, workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs=inputs,
            connection=connection, model=model, checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, timeout_s=timeout_s,
            on_event=events.append, cap=cap, **({"controls": controls} if controls else {}))
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    out = tmp_path / "out"
    try:
        record = json.loads((out / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    chats = [s["body"] for s in seen if s["path"].endswith("/chat/completions")]
    return SimpleNamespace(outcome=outcome, seen=seen, chats=chats, out=out, record=record,
                           checker=checker, scratch=tmp_path / "scratch", ws=ws, events=events,
                           runs_dir=rec)
