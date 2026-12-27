# tests/entries/test_orchestrated_web_tools.py
# Purpose: The web tools of an orchestrator's agents (adapters/_shared/host_agents.py,
#   adapters/_shared/web_tool.py): Haskap's own search and page reading, on the orchestrator's
#   search grant. Each host agent, run by Spec Kit's workflow in its jail against a stand-in
#   model, is offered both, calls both, and gets their answers; the grant is in no file of the
#   run and no command its model runs finds it. And: every orchestrator of host agents asks for
#   the grant, and with no search connection its agents still read pages.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs need Spec Kit and the host
#   agent installed as pinned; each is skipped where its own is not.

from __future__ import annotations

import http.client
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import install, registry, search_service
from harness.entries import run as entry_run
from tests.entries import test_spec_kit_adapter as sk
from tests.support import grant_probe

ORCHESTRATORS = ("ai-scientist-v3", "bernstein", "gascity", "ralph-orchestrator", "spec-kit")
# The run's search grant in these tests.
GRANT = "hx-" + "S" * 32
PAGE = "https://example.com/tides"
STEPS = 3
HOSTS = {**sk.COMMAND_HOSTS, "claude": ("claude-code", "anthropic/claude-sonnet-4-6"),
         "codex": ("codex", "openai/gpt-5.4")}
# Haskap's web tools as Qwen Code names them to its model.
QWENS = ("mcp__haskap-web__search", "mcp__haskap-web__fetch")
FLOW = """schema_version: "1.0"
workflow:
  id: "haskap-web"
  name: "Haskap web check"
  version: "1.0.0"
  author: "Haskap's tests"
  description: "A prompt step whose agent looks something up"
inputs:
  wish:
    type: string
    required: true
steps:
  - id: look
    type: prompt
    integration: {key}
    prompt: "HASKAP-PROMPT-STEP {{{{ inputs.wish }}}}"
"""


# A server on 127.0.0.1 that answers Haskap's search and page reading itself (as the run's one way
# out does), recording each, and passes every other request to the stand-in model at ``port``.
class Front:
    def __init__(self, port: int):
        self.web: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self._pass(b"")

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path not in (search_service.PATH, search_service.FETCH_PATH):
                    self._pass(raw)
                    return
                body = json.loads(raw)
                outer.web.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                  "body": body})
                self._answer(200, json.dumps(
                    {"results": [{"title": "Tide tables", "url": PAGE, "snippet": "TIDESNIPPET"}]}
                    if self.path == search_service.PATH else
                    {"url": PAGE, "final_url": PAGE, "title": "Tides", "text": "TIDEPAGE high at 6",
                     "status": 200, "content_type": "text/html"}).encode(), "application/json")

            def _answer(self, status, data, kind):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _pass(self, raw):
                back = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
                back.request(self.command, self.path, raw, {
                    k: v for k, v in self.headers.items()
                    if k.lower() not in ("host", "connection", "content-length")})
                got = back.getresponse()
                self._answer(got.status, got.read(),
                             got.getheader("Content-Type") or "application/json")
                back.close()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# Returns: (the name of Haskap's tool ``what`` ("search", "fetch") among ``names`` as the agent
#   offers it, or None).
def named(names, what: str):
    return next((n for n in names if n == what or (
        n.endswith(what) and "haskap" in n.replace("_", "-"))), None)


# Returns: The call its model makes after ``done`` tool answers (search, a page, then its shell
#   command looking for a grant), as (tool, arguments), or None when it is finished.
def step(done: int, names, probe: str):
    if done >= STEPS:
        return None
    if done == 2:
        shell = next((n for n in ("Bash", "bash", "shell", "run_shell_command", "Shell",
                                  "exec_command", "execute_command", "developer__shell")
                      if n in names), "")
        key = "cmd" if shell == "exec_command" else "command"
        more = {"description": "probe"} if shell in ("Bash", "bash", "run_shell_command") else {}
        return shell, {key: probe, **more}
    what = ("search", "fetch")[done]
    return named(names, what), ({"query": "tide tables"} if what == "search" else {"url": PAGE})


# Runs FLOW on host ``key`` in ``tmp_path``, its model a stand-in in the host's own protocol.
# Returns: (the Outcome, the Front, every request body the model saw, the names it was offered).
def _look_up(tmp_path: Path, key: str, monkeypatch):
    from tests.entries import test_gemini_cli_adapter as gm
    from tests.entries import test_opencode_adapter as oc
    from tests.entries.test_ralph_orchestrator_adapter import Messages
    from tests.support import standin_responses as rs

    host, model = HOSTS[key]
    if install.installed(registry.get(host)) is None:
        pytest.skip(f"{host} is not installed here")
    probe = f"{grant_probe.command()} > probe.txt; env | grep -c hx- >> probe.txt; true"
    names: set[str] = set()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "haskap-web.yml").write_text(FLOW.format(key=key), encoding="utf-8")

    # Chat Completions: the step after this conversation's tool answers.
    def chat(body):
        offered = [t["function"]["name"] for t in body.get("tools") or ()]
        names.update(offered)
        if "HASKAP-PROMPT-STEP" not in json.dumps(body) or not offered:
            return "Done."
        done = sum(1 for m in body.get("messages") or () if m.get("role") == "tool")
        if "tool_search" in offered:
            # (Qwen Code tells its model of a server's tools once it looks for them.)
            if not done:
                return "tool_search", {"query": "select:" + ",".join(QWENS)}
            done -= 1
            got = step(done, [*offered, *QWENS], probe)
            return "Done." if not got else ("tool_call", {"name": got[0], "arguments": got[1]}) \
                if got[0] in QWENS else got
        return step(done, offered, probe) or "Done."

    # Messages: the same.
    def messages(body):
        offered = [t.get("name") for t in body.get("tools") or ()]
        names.update(offered)
        done = sum(1 for m in body.get("messages") or () if isinstance(m.get("content"), list)
                   for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")
        got = step(done, offered, probe) if "HASKAP-PROMPT-STEP" in json.dumps(body) and offered \
            else None
        content = [{"type": "tool_use", "id": f"toolu_{done}", "name": got[0], "input": got[1]}] \
            if got else [{"type": "text", "text": "Done."}]
        return {"id": "msg_1", "type": "message", "role": "assistant",
                "model": str(body.get("model") or ""), "content": content,
                "stop_reason": "tool_use" if got else "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 100, "output_tokens": 10}}

    # Responses: the same, an MCP server's tools in a namespace of their own.
    def responses(body, _n):
        spaces = {t["name"]: t.get("name") for t in body.get("tools") or ()
                  if t.get("type") == "namespace"}
        offered = [t.get("name") for t in body.get("tools") or () if t.get("type") == "function"]
        for t in body.get("tools") or ():
            if t.get("type") == "namespace":
                offered += [f"{t['name']}__{x['name']}" for x in t.get("tools") or ()]
        names.update(o for o in offered if o)
        done = sum(1 for i in body.get("input") or () if isinstance(i, dict)
                   and str(i.get("type")).endswith("_call_output"))
        got = step(done, [o for o in offered if o], probe) \
            if "HASKAP-PROMPT-STEP" in json.dumps(body) else None
        if not got:
            return rs.text("Done.")
        space = next((s for s in spaces if got[0].startswith(s + "__")), None)
        return rs.call(got[0][len(space) + 2:] if space else got[0], got[1],
                       **({"namespace": space} if space else {}))

    seen: list[dict] = []

    # Gemini's own API: the same.
    class Gemini(gm.ScriptedGemini):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                              or b"{}")
            seen.append(body)
            offered = [f["name"] for t in body.get("tools") or ()
                       for f in t.get("functionDeclarations") or ()]
            names.update(offered)
            done = sum(1 for c in body.get("contents") or () for p in c.get("parts") or ()
                       if "functionResponse" in p)
            got = step(done, offered, probe) \
                if offered and "HASKAP-PROMPT-STEP" in json.dumps(body) else None
            part = {"functionCall": {"name": got[0], "args": got[1]}} if got else {"text": "Done."}
            out = json.dumps({"candidates": [{"content": {"role": "model", "parts": [part]},
                                              "finishReason": "STOP", "index": 0}],
                              "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5,
                                                "totalTokenCount": 15}}).encode()
            stream = ":streamGenerateContent" in self.path
            data = b"data: " + out + b"\r\n\r\n" if stream else out
            self.send_response(200)
            self.send_header("Content-Type",
                             "text/event-stream" if stream else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    if key == "claude":
        stand = Messages(messages)
        port, close = stand.port, stand.close
        bodies = lambda: [r["body"] for r in stand.requests]
    elif key == "codex":
        stand = rs.Responses(responses)
        port, close = stand.port, stand.close
        bodies = stand.responses
    else:
        if key == "gemini":
            srv = ThreadingHTTPServer(("127.0.0.1", 0), Gemini)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            bodies = lambda: seen
        else:
            srv = oc._serve(chat)
            bodies = lambda: [s["body"] for s in oc.ScriptedChat.seen]
        port, close = srv.server_address[1], srv.shutdown
    front = Front(port)
    monkeypatch.setattr(entry_run, "_search_grant", lambda *a, **kw: (GRANT, "g-search", ""))
    try:
        outcome, _checker = sk._run_workflow(
            tmp_path, ws, f"workflow: haskap-web.yml\nintegration: {key}\nA tidy one.\n",
            front.port, lambda run_dir: None, model=model)
        said = [json.dumps(b) for b in bodies()]
        (tmp_path / "bodies.json").write_text("[" + ",\n".join(said) + "]", encoding="utf-8")
        return outcome, front, said, names
    finally:
        front.close()
        close()


@sk.needs_workflow_run
@pytest.mark.parametrize("key", sorted(HOSTS))
def test_an_orchestrators_agent_searches_and_reads_pages_through_haskap(tmp_path, monkeypatch, key):
    outcome, front, bodies, names = _look_up(tmp_path, key, monkeypatch)
    assert outcome.status == "completed", outcome.detail
    # The run's own model, whatever the agent's default is.
    if key == "codex":
        assert all('"gpt-5.4"' in b for b in bodies), [json.loads(b).get("model") for b in bodies]
    assert [(w["path"], w["auth"]) for w in front.web] == [
        (search_service.PATH, f"Bearer {GRANT}"), (search_service.FETCH_PATH, f"Bearer {GRANT}")], \
        sorted(names)
    assert front.web[0]["body"]["query"] == "tide tables"
    assert front.web[1]["body"]["url"] == PAGE
    # Both answers reached its model.
    assert any("TIDESNIPPET" in b for b in bodies) and any("TIDEPAGE" in b for b in bodies)
    # A command its model ran found no grant, in its own environment or any process of the jail.
    probed = (tmp_path / "ws" / "probe.txt").read_text(encoding="utf-8")
    assert grant_probe.found(probed) == "none" and probed.split()[-1] == "0", probed
    # And no file of the run holds the search grant.
    kept = [p for top in tmp_path.iterdir() if top.is_dir() for p in top.rglob("*")
            if p.is_file() and not p.is_symlink() and GRANT.encode() in p.read_bytes()]
    assert not kept


@pytest.mark.parametrize("entry", ORCHESTRATORS)
def test_every_orchestrator_asks_for_its_agents_web_tools(entry):
    m = registry.get(entry).manifest
    assert m.agents and m.network.search == "haskap" and m.controls["search"] == "recorded"


# With no search connection to use, an orchestrator's agents still read pages, as a host agent's
# own run does.
def test_with_no_search_connection_its_agents_read_pages(tmp_path, monkeypatch):
    from tests.entries.test_host_web_tools import _prepared

    asked, ctx = _prepared(tmp_path, monkeypatch, "spec-kit", lambda kw: (
        ("hx-" + "p" * 32, "g", "") if kw.get("fetch_only") else ("", "", "no search connection")),
        point="workflow")
    assert [a.get("fetch_only", False) for a in asked] == [False, True]
    assert re.fullmatch(r"hx-p{32}", ctx.search_token) and ctx.search_refusal
