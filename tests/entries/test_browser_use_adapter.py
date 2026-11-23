# tests/entries/test_browser_use_adapter.py
# Purpose: browser-use's adapter: its manifest, upstream copy, lockfile and settings, and the
#   real, pinned browser-use run through it in its own bubblewrap jail, its browser the pinned
#   Chrome Headless Shell in a jail of its own behind Haskap's browser relay, against a
#   stand-in model reached only through the run's way out with the run's grant token
#   (scripted: one Python cell that opens a stand-in page and reads its heading, then
#   finish), and a stand-in website on loopback. The page it opened is recorded and counted;
#   its answer is the heading; its telemetry and update check are off; every program it
#   started went through the kernel-level exec check.
# Used by: pytest, one file at a time (it starts a browser). The jailed run is skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot start a
#   sandbox.

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import browser_relay, proxy, risk_checker
from tests.support import grant_probe


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<html><head><title>Stand-in</title></head><body><h1>Example Stand-in</h1></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


# Returns: Arguments for a tool whose JSON schema is ``schema``: each required property given
#   a value of its type (the judge's verdict, when browser-use asks for one).
def fill(schema: dict, defs: dict | None = None):
    defs = defs if defs is not None else schema.get("$defs") or {}
    if "$ref" in schema:
        return fill(defs.get(schema["$ref"].rsplit("/", 1)[-1], {}), defs)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return fill(next(s for s in schema[key] if s.get("type") != "null"), defs)
    t = schema.get("type")
    if t == "object":
        props = schema.get("properties") or {}
        return {k: fill(v, defs) for k, v in props.items() if k in (schema.get("required") or props)}
    return {"string": "the heading was read", "boolean": True, "integer": 0, "number": 0,
            "array": []}.get(t, None)


class Model(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    site: ClassVar[str] = ""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        Model.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                           "body": body})
        tools = {t["function"]["name"]: t["function"] for t in body.get("tools") or []}
        results = [m for m in body.get("messages") or [] if m.get("role") == "tool"]
        if "python" in tools and not results:
            # (And the run's grant looked for everywhere a program in the jail could:
            # tests/support/grant_probe.py, its answer printed.)
            call = ("python", {"code": f"goto_url({Model.site + '/'!r})\nwait_for_load()\n"
                                       "print(js(\"document.querySelector('h1').textContent\"))\n"
                                       + grant_probe.code()})
        elif "finish" in tools:
            text = json.dumps(results[-1].get("content")) if results else ""
            call = ("finish", {"result": "Example Stand-in" if "Example Stand-in" in text
                               else "not found", "success": "Example Stand-in" in text})
        elif tools:
            name, fn = next(iter(tools.items()))
            call = (name, fill(fn.get("parameters") or {}))
        else:
            call = None
        return self._answer(body, call)

    def _answer(self, body, call):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        message = {"role": "assistant", "content": None if call else "done"}
        if call:
            message["tool_calls"] = [{"id": f"call_{len(Model.seen)}", "type": "function",
                                      "function": {"name": call[0],
                                                   "arguments": json.dumps(call[1])}}]
        if body.get("stream"):
            base = {"id": "c", "object": "chat.completion.chunk", "created": 0,
                    "model": body.get("model", "m")}
            delta = {"role": "assistant", **({"tool_calls": [{"index": 0, **message["tool_calls"][0]}]}
                                             if call else {"content": "done"})}
            chunks = [{**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                      {**base, "choices": [{"index": 0, "delta": {},
                                            "finish_reason": "tool_calls" if call else "stop"}],
                       "usage": usage}]
            out = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
            out += b"data: [DONE]\n\n"
            ctype = "text/event-stream"
        else:
            out = json.dumps({"id": "c", "object": "chat.completion", "created": 0,
                              "model": body.get("model", "m"),
                              "choices": [{"index": 0, "message": message,
                                           "finish_reason": "tool_calls" if call else "stop"}],
                              "usage": usage}).encode()
            ctype = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Checker:
    # The run's safety check: allows everything (the programs the exec check escalates), and
    # keeps what it was asked.
    def __init__(self, run_dir):
        self.run_dir = run_dir
        self.asked: list = []

    async def check(self, action, **kw):
        self.asked.append(action)
        return risk_checker.Decision(True, "fine")


def test_its_manifest_upstream_copy_lockfile_and_support():
    e = registry.entries()["browser-use"]
    assert e.source_refusal() == ""
    m = e.manifest
    assert (m.upstream.tag, m.upstream.licence, m.upstream.commit[:8]) == ("1.0.5", "MIT",
                                                                           "e717df18")
    # Its browser is Haskap's pinned relay browser, on every platform it runs on: every one
    # but macOS on Intel, which cryptography publishes no wheel for.
    assert m.sandbox.needs == ("browser",) and m.sandbox.browser == ""
    assert m.platforms == ("linux-x64", "linux-arm64", "darwin-arm64")
    assert m.controls["risky_commands"] == "execve-audit" and m.risk.tier == "R2"
    # Every connection and compute: the browser stays on this computer with its relay, and a
    # run on a machine reaches it through the tunnel home.
    assert not any(why for row in support.adapter_matrix(m).values() for why in row.values())
    lock = (Path(e.adapter_dir) / "requirements.lock").read_text()
    for pin in ("browser-harness==0.1.13", "pydantic-ai-slim==2.66.0", "websockets==15.0.1",
                "cdp-use==1.4.5", "mcp==2.3.0"):
        assert pin in lock, pin
    assert "--hash=sha256:" in lock
    assert not m.install.data


def test_its_settings(tmp_path):
    from adapters.browser_use_adapter import runner
    from harness.entries.contract import RunContext

    assert runner.task_of("steps: 7\nRead the heading") == ("Read the heading", 7)
    assert runner.task_of("Read it") == ("Read it", runner.MAX_STEPS)
    assert runner.task_of("steps: 999\nx")[1] == runner.MOST_STEPS
    e = registry.entries()["browser-use"]
    task = tmp_path / "task.md"
    task.write_text("Read the heading of example.com\n")

    def plan(connection, model):
        return runner.RUNNER.prepare(RunContext(
            entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
            workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
            inputs={"task": task}, connection=connection, model=model,
            proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))

    p = plan("api_key", "anthropic/claude-haiku-4-5")
    assert p.argv[p.argv.index("--provider") + 1] == "anthropic"
    assert p.env["OPENAI_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert p.env["OPENAI_API_KEY"] == "hx-grant"
    assert p.env["ANONYMIZED_TELEMETRY"] == "false" and p.env["BROWSER_USE_NO_UPDATE_CHECK"] == "1"
    p = plan("claude_sub", "claude-code/claude-haiku-5-5")
    assert p.argv[p.argv.index("--provider") + 1] == "openai"
    assert p.argv[p.argv.index("--model") + 1] == "claude-haiku-5-5"
    task.write_text("   \n")
    with pytest.raises(ValueError, match="empty"):
        plan("api_key", "openai/gpt-x")


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("browser-use")
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or no sandbox")
def test_it_runs_jailed_and_reads_a_page_through_the_relay(tmp_path):
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    for s in (site, model):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    Model.seen, Model.site = [], f"http://127.0.0.1:{site.server_address[1]}"
    ptmp = Path(tempfile.mkdtemp(prefix="hxbu-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    task = tmp_path / "task.md"
    task.write_text(f"steps: 5\nOpen {Model.site}/ and tell me its main heading.\n")
    (tmp_path / "ws").mkdir()
    record = tmp_path / "record"
    record.mkdir()
    checker = Checker(record)
    try:
        outcome = entry_run.run_entry(
            "browser-use", "browse", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=model.server_address[1], provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-x", checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        site.shutdown()
        model.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert (tmp_path / "out" / "result.md").read_text().strip() == "Example Stand-in"
    run = json.loads((tmp_path / "out" / "run.json").read_text())
    assert run["done"] is True and run["success"] is True
    # The Python its model wrote could not find the run's grant anywhere.
    told = json.dumps([m for s in Model.seen for m in s["body"].get("messages") or []
                       if m.get("role") == "tool"])
    assert grant_probe.found(told) == "none", told[-2000:]
    # Its page, through the relay: checked, counted and recorded.
    rows = browser_relay.rows(record / browser_relay.RECORD)
    opened = [r for r in rows if r["kind"] == "page" and r["status"] == "opened"]
    assert [r["url"] for r in opened] == [Model.site + "/"]
    assert any(r["status"] == "answered" and r["http_status"] == 200 for r in rows)
    # Its model only through its way out, with its grant: no other address, no telemetry.
    assert Model.seen and all(s["auth"] == Model.seen[0]["auth"] for s in Model.seen)
    assert Model.seen[0]["auth"].startswith("Bearer hx-")
    assert {s["path"] for s in Model.seen} == {"/chat/completions"}
    # Every program it started went through the kernel-level exec check.
    audit = [json.loads(ln) for ln in (record / "execve-audit.jsonl").read_text().splitlines()
             if ln.strip()]
    assert audit and all(r.get("decision") == "allow" for r in audit), audit
    started = " ".join(" ".join(r.get("argv") or []) for r in audit)
    assert "browser_harness.daemon" in started and "browser_use.repl.worker" in started


# Its search() is answered by Haskap's search service on the run's search grant, in the shape
# browser-use's own search answers ({"results": [{"title", "url", "content"}]}), each search
# noted in its record; the run's searches are Haskap's, nothing is charged.
def test_its_search_is_haskaps_recorded_search(monkeypatch):
    import json as _json
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append((self.headers.get("Authorization"),
                         _json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            out = _json.dumps({"results": [{"title": "Haskap", "url": "https://e.org/h",
                                            "snippet": "A berry."}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("HASKAP_SEARCH_URL", f"http://127.0.0.1:{srv.server_port}/search")
    monkeypatch.setenv("HASKAP_SEARCH_TOKEN", "hx-search")
    shim_dir = str(Path(__file__).resolve().parents[2] / "adapters" / "browser_use_adapter"
                   / "shim")
    sys.path.insert(0, shim_dir)
    try:
        import haskap_browser_use_run as shim
    finally:
        sys.path.remove(shim_dir)
    try:
        s = shim.HaskapWebSearch()
        got = s("haskap berry", num_results=3)
    finally:
        srv.shutdown()
        srv.server_close()
    assert got == {"results": [{"title": "Haskap", "url": "https://e.org/h",
                                "content": "A berry."}]}
    assert seen == [("Bearer hx-search", {"query": "haskap berry", "max_results": 3})]
    assert s.searches == [{"query": "haskap berry", "results": ["https://e.org/h"]}]
    assert s.preflight() is None and s.charges == []
    m = registry.load_one("browser-use").manifest
    assert m.network.search == "haskap" and m.controls["search"] == "recorded"
