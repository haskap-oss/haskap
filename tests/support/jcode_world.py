# tests/support/jcode_world.py
# Purpose: What jcode's jailed tests share: a scripted model standing in for the provider, a
#   safety check standing in for Haskap's, a person who answers its questions, and one real run
#   of the pinned jcode through Haskap's run and broker.
# Used by: tests/entries/test_jcode_*.py.

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from harness.entries import broker, install, registry

MISSING = "jcode, bubblewrap or the exec check is missing"


# Returns: What each tool call of one request's messages gave, in order, as text.
def results(body: dict) -> list[str]:
    out = []
    for m in body.get("messages") or []:
        if m.get("role") == "tool":
            c = m.get("content")
            out.append(c if isinstance(c, str) else "\n".join(
                str(p.get("text") or "") for p in c or [] if isinstance(p, dict)))
    return out


# Its scripted model: each agent of the run, told apart by its first words, is answered with the
# steps of ``scripts`` (the first key found in its first message), one a request. A step is
# (a tool, its arguments), ("text", its answer), or a function of the results so far giving one.
class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    searched: ClassVar[list[tuple]] = []
    scripts: ClassVar[dict[str, list]] = {}
    turns: ClassVar[dict[str, int]] = {}
    lock: ClassVar[threading.Lock] = threading.Lock()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path.endswith("/haskap/search"):
            self._search(body)
            return
        first = json.dumps([m for m in body["messages"] if m["role"] == "user"])
        with self.lock:
            self.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                              "body": body})
            who = next(k for k in self.scripts if k in first)
            n = self.turns[who] = self.turns.get(who, 0) + 1
            step = self.scripts[who][min(n, len(self.scripts[who])) - 1]
        if callable(step):
            step = step(results(body))
        base = {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "m"}
        if step[0] == "text":
            deltas = [({"role": "assistant", "content": step[1]}, None), ({}, "stop")]
        else:
            deltas = [({"role": "assistant", "tool_calls": [{
                "index": 0, "id": f"call_{who[:4]}_{n}", "type": "function",
                "function": {"name": step[0], "arguments": json.dumps(step[1])}}]}, None),
                ({}, "tool_calls")]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for d, fin in deltas:
            self.wfile.write(b"data: " + json.dumps({**base, "choices": [
                {"index": 0, "delta": d, "finish_reason": fin}]}).encode() + b"\n\n")
        self.wfile.write(b"data: " + json.dumps({**base, "choices": [], "usage": {
            "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
            + b"\n\ndata: [DONE]\n\n")

    # Haskap's search service, standing in: one result for any query, kept in ``searched``.
    def _search(self, body: dict):
        self.searched.append((self.headers.get("Authorization"), body))
        out = json.dumps({"results": [{"title": "A page", "url": "https://example.org/a",
                                       "snippet": "What it says"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


# Haskap's check, standing in: refuses a download fed to a shell, keeping what it was shown.
class Checker:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        Checker.asked.append(action.command)
        ok = "| sh" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "a download fed to a shell")


# Returns: Whether the pinned jcode is installed and can be run in its jail here.
def ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works, _exec_check_works

    return (install.installed(registry.get("jcode")) is not None and _bwrap_works()
            and _exec_check_works())


# Answers each question of the run whose folder is ``folder`` with ``choose`` (question -> the
# choice's index, or None to leave it), until ``stop`` is set; each question is kept in ``asked``.
def _person(folder: Path, choose, asked: list, stop: threading.Event) -> None:
    from harness.entries import ask_person

    seen = set()
    while not stop.wait(0.05):
        for q in ask_person.pending(folder):
            if q["id"] in seen:
                continue
            seen.add(q["id"])
            asked.append(q)
            n = choose(q)
            if n is not None:
                ask_person.answer(folder, q["id"], choice=n)


# Runs the pinned jcode on ``task`` in its jail, against ScriptedModel (its scripts already set),
# in ``folder``/ws. ``choose``: the person's answers (none is asked without it). Its questions are
# in ``asked``, its record in ``folder``/record. ``point``: the entry point it starts.
# Returns: Its outcome.
def run(folder: Path, task: str, *, choose=None, asked: list | None = None,
        point: str = "change", **more):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ScriptedModel.seen, ScriptedModel.turns, Checker.asked = [], {}, []
    ScriptedModel.searched = []
    model = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    n = len(list(folder.glob("task*.md")))
    (folder / "ws").mkdir(exist_ok=True)
    (folder / "record").mkdir(exist_ok=True)
    (folder / f"task{n}.md").write_text(task, encoding="utf-8")
    checker = Checker()
    checker.run_dir = folder / "record"
    ptmp = Path(tempfile.mkdtemp(prefix="hxj-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[folder]).start()
    stop = threading.Event()
    if choose is not None:
        threading.Thread(target=_person, daemon=True, args=(
            folder / "record", choose, asked if asked is not None else [], stop)).start()
    try:
        return entry_run.run_entry(
            "jcode", point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=model.server_address[1], provider="openai", workspace=folder / "ws",
            outputs_dir=folder / "out", scratch=folder / f"scratch{n}",
            inputs={"task": folder / f"task{n}.md"}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, **more)
    finally:
        stop.set()
        b.stop()
        model.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
        # (What the broker keeps beside it for the jail's login shell.)
        for left in ptmp.parent.glob(f"{ptmp.name}.*"):
            left.unlink(missing_ok=True)
