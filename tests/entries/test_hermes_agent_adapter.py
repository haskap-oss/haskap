# tests/entries/test_hermes_agent_adapter.py
# Purpose: Checks the Hermes Agent entry ("Make this change to my code"): its manifest and pinned
#   source (NousResearch/hermes-agent v0.23.3, unchanged by its tree hash, MIT); its
#   dependencies exactly as its own uv.lock pins them, with its mcp extra, on Python 3.14, but
#   for the one Android-only git line; the configuration and launch its adapter gives it (its
#   one provider at Haskap's proxy on the run's grant, only its file, terminal, to-do, memory
#   and skills tools, its tool bridge off, its pre_tool_call hook fail-closed and pre-approved,
#   update checks, catalogue download, lazy installs and telemetry off, its Hermes home in the
#   scratch with its settings sealed, Haskap's web tools offered only on a search grant); the
#   shared hook checking what it types into a running process; and, where it is installed, the
#   real broker and jail against a stand-in model and search service: it writes a file with
#   its terminal, searches through Haskap's search on the run's search grant, saves a note to
#   its memory (which lands in its Hermes home in the scratch, never the working copy), a
#   command Haskap's check refuses is blocked by its hook and never run, it is told why, and
#   it finishes; on an OpenAI key over Chat Completions and on an Anthropic key over Messages.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Hermes
#   Agent is not installed (test mode hides the toolchains folder: `harness entries install
#   hermes-agent`, then `.venv/bin/python scripts/verify_entry.py hermes-agent` runs it outside
#   test mode) or no sandbox can start.

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker

HERE = Path(__file__).resolve().parents[2]
HOOK = HERE / "adapters" / "_shared" / "injail" / "pretooluse_hook.py"
EIGHT = ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub",
         "copilot_sub")
STEPS = [("terminal", {"command": "printf 'hello from hermes\\n' > hello.txt"}),
         ("mcp__haskap_web__search", {"query": "hermes agent nous research"}),
         ("memory", {"action": "add", "target": "memory",
                     "content": "HASKAP-NOTE: this repository keeps its greeting in hello.txt"}),
         ("terminal", {"command": "touch blocked.txt"}),
         None]


def _entry() -> registry.Entry:
    e = registry.get("hermes-agent")
    assert e is not None, "hermes-agent is not listed in adapters/index.yaml"
    return e


def test_its_manifest_pin_placement_and_controls():
    e = _entry()
    m = e.manifest
    assert m.upstream.repo == "https://github.com/NousResearch/hermes-agent"
    assert m.upstream.commit == "caafe5389ae585ef77387a962aee05b1bcf17029"
    assert m.upstream.tag == "v0.23.3" and m.upstream.licence == "MIT"
    assert "MIT License" in (e.source_dir / "LICENSE").read_text()
    assert "Nous Research" in (e.source_dir / "LICENSE").read_text()
    # The tree hash: any edit, new file or mode change to the pinned copy is refused.
    assert e.source_refusal() == ""
    assert (m.kind, m.shelf, m.group) == ("own-client", "software", "coding-agents")
    assert m.install.method == "pip-venv" and m.install.python == "3.14"
    assert m.install.source_use == "path"
    assert m.controls["risky_commands"] == "hooks" and m.controls["search"] == "recorded"
    assert m.network.models == "proxy-only" and m.network.hosts == ()
    assert m.network.search == "haskap" and not m.network.hosted_search
    assert m.risk.tier == "R1" and m.compute.machine is True
    assert set(m.models.connections.values()) <= {"proxy", "rehost"}
    for connection in EIGHT:
        assert support.adapter_refusal(m, connection, "local") == "", connection


def test_its_import_keeps_what_runs_and_only_the_releases_own_files():
    from harness.entries import upstream

    e = _entry()
    rec = upstream.read_record(e.source_dir)
    assert rec["commit"] == e.manifest.upstream.commit and rec["licence"] == "MIT"
    kept = set(rec["paths"])
    assert {"LICENSE", "hermes", "hermes_cli", "agent", "tools", "gateway", "run_agent.py",
            "toolsets.py", "pyproject.toml", "uv.lock", "skills"} <= kept
    assert not kept & {"tests", "tests-js", "apps", "website", "contributors"}
    # Nothing a run would write into it was imported with it.
    assert not (e.source_dir / ".bytecode-fingerprint").exists()
    assert not list(e.source_dir.rglob("__pycache__"))


def _pins(text: str) -> dict[str, str]:
    lines = text.replace("\\\n", " ").splitlines()
    return {r.split("==")[0].strip(): r.split("==")[1].split()[0].strip(";")
            for r in lines if r.strip() and not r.lstrip().startswith("#") and "==" in r}


def test_its_lock_is_its_own_uv_lock_with_the_mcp_extra_on_python_3_14():
    e = _entry()
    lock = (e.adapter_dir / "requirements.lock").read_text()
    pins = _pins(lock)
    # Its own exact pins (pyproject.toml), and its MCP client.
    assert pins["openai"] == "2.54.0" and pins["pydantic"] == "2.14.1"
    assert pins["mcp"] == "2.3.0" and pins["httpx2"] == "2.15.1"
    assert pins["nemo-relay"] == "0.11.0" and pins["psutil"] == "7.2.2"
    # Every wheel by its hash; the Android-only git line left out.
    body = [ln for ln in lock.splitlines() if not ln.startswith("#")]
    assert not [ln for ln in body if "git+" in ln or " @ " in ln]
    reqs = [r for r in lock.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#") and "==" in r]
    assert reqs and all("--hash=sha256:" in r for r in reqs)
    assert all("python_full_version >= '3.14'" in r for r in reqs)
    # Each matches its uv.lock.
    uvlock = (e.source_dir / "uv.lock").read_text()
    for name in ("openai", "mcp", "nemo-relay", "browser-harness"):
        assert f'name = "{name}"\nversion = "{pins[name]}"' in uvlock, name


def _ctx(tmp: Path, model: str = "openai/gpt-4.1-mini", connection: str = "api_key",
         search_token: str = ""):
    from harness.entries.contract import RunContext

    e = _entry()
    (tmp / "task.md").write_text("Write hello.txt.\n")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp / "inst",
                      workspace=tmp / "ws", outputs_dir=tmp / "out", scratch=tmp / "scratch",
                      inputs={"task": tmp / "task.md"}, connection=connection, model=model,
                      proxy_port=18080, proxy_token="hx-test", risk_socket="/haskap/risk.sock",
                      search_token=search_token)


def test_its_configuration_reaches_only_the_proxy_and_offers_only_its_coding_tools(tmp_path):
    from adapters.hermes_agent_adapter import runner

    c = runner.config(_ctx(tmp_path))
    assert c["model"]["provider"] == "custom" and c["model"]["default"] == "gpt-4.1-mini"
    assert c["model"]["base_url"] == "http://127.0.0.1:18080"
    assert c["model"]["key_env"] == "HASKAP_GRANT" and "api_key" not in c["model"]
    assert c["model"]["api_mode"] == "chat_completions"
    assert c["agent"]["max_turns"] == runner.MAX_TURNS
    (hook,) = c["hooks"]["pre_tool_call"]
    assert hook["matcher"] == "terminal|process_manage" and hook["fail_closed"] is True
    assert hook["command"].startswith("/usr/bin/python3 -I ") and str(HOOK) in hook["command"]
    assert c["hooks_auto_accept"] is True
    assert c["approvals"]["mode"] == "off" and c["approvals"]["single_query_mode"] == "deny"
    assert c["tools"]["tool_search"]["enabled"] == "off"
    assert c["updates"]["check"] is False and c["model_catalog"]["enabled"] is False
    assert c["plugins"]["auto_update_check_hours"] == 0
    assert c["security"]["allow_lazy_installs"] is False
    assert c["telemetry"]["shared_metrics"] == {"enabled": False, "send": False}
    # No search grant: no web tools at all (its own are never offered).
    assert "mcp_servers" not in c
    assert runner.toolsets(_ctx(tmp_path)) == ["file", "terminal", "todo", "memory", "skills"]
    for off in ("web", "search", "browser", "code_execution", "delegation", "vision",
                "cronjob", "image_gen", "tts", "clarify", "session_search"):
        assert off not in runner.toolsets(_ctx(tmp_path))


def test_it_speaks_each_connections_protocol_to_the_proxy(tmp_path):
    from adapters.hermes_agent_adapter import runner

    def mode(model, connection):
        return runner.config(_ctx(tmp_path, model, connection))["model"]["api_mode"]

    # Messages on an Anthropic key (the only protocol the proxy serves for it); Chat
    # Completions everywhere else, a plan re-hosted among them.
    assert mode("anthropic/claude-haiku-5-5", "api_key") == "anthropic_messages"
    assert mode("openai/gpt-4.1-mini", "api_key") == "chat_completions"
    assert mode("openrouter/anthropic/claude-haiku-5-5", "openrouter") == "chat_completions"
    assert mode("local/qwen3", "local") == "chat_completions"
    for route, connection in (("claude-code", "claude_sub"), ("chatgpt", "chatgpt_sub"),
                              ("kimi-code", "kimi_sub"), ("glm-coding", "glm_sub"),
                              ("copilot", "copilot_sub")):
        assert mode(f"{route}/some-model", connection) == "chat_completions", connection


def test_on_a_search_grant_it_is_given_haskaps_web_tools(tmp_path):
    from adapters.hermes_agent_adapter import runner

    ctx = _ctx(tmp_path, search_token="hx-search")
    c = runner.config(ctx)
    (name, srv), = c["mcp_servers"].items()
    assert name == "haskap-web" and srv["command"] == "/usr/bin/python3"
    assert srv["env"]["HASKAP_SEARCH_TOKEN"] == "hx-search"
    assert srv["env"]["HASKAP_SEARCH_URL"] == "http://127.0.0.1:18080/haskap/search"
    assert runner.toolsets(ctx)[-1] == "haskap-web"


def test_its_launch_keeps_its_home_in_the_scratch_and_seals_its_settings(tmp_path):
    from adapters.hermes_agent_adapter import runner

    ctx = _ctx(tmp_path)
    (ctx.install_dir / "venv" / "bin").mkdir(parents=True)
    (ctx.install_dir / "venv" / "bin" / "python").write_text("")
    plan = runner.RUNNER.prepare(ctx)
    hermes = ctx.scratch / "hermes-home"
    inner = plan.argv[plan.argv.index("sh", 3) + 1:]
    assert inner[1] == str(ctx.entry.source_dir / "hermes")
    assert inner[2:6] == ("chat", "--oneshot", "-Q", "--query-file")
    assert inner[6] == str(ctx.inputs["task"])
    assert inner[inner.index("--format") + 1] == "stream-json"
    assert plan.env["HERMES_HOME"] == str(hermes) and plan.env["HOME"].startswith(
        str(ctx.scratch))
    assert plan.env["HASKAP_GRANT"] == "hx-test" and plan.env["HERMES_ACCEPT_HOOKS"] == "1"
    assert json.loads(plan.env["HASKAP_SHELL_TOOLS"]) == ["terminal"]
    assert json.loads(plan.env["HASKAP_INPUT_TOOLS"]) == {"process_manage": "data"}
    assert plan.env["HASKAP_RISK_SOCKET"] == "/haskap/risk.sock"
    assert plan.env["HERMES_WRITE_SAFE_ROOT"].split(":") == [
        str(ctx.workspace), str(ctx.outputs_dir), str(ctx.scratch)]
    assert not [k for k in plan.env if "KEY" in k or k.startswith(("OPENAI", "ANTHROPIC"))]
    # Its settings, hook allowlist and .env read-only; its plugin and gateway-hook folders
    # empty and read-only; nothing of it but the scratch, the working copy and the outputs
    # writable.
    assert set(plan.sealed) == {hermes / "config.yaml", hermes / "shell-hooks-allowlist.json",
                                hermes / ".env"}
    assert set(plan.hidden) == {hermes / "plugins", hermes / "hooks"}
    assert set(plan.rw) == {ctx.workspace, ctx.outputs_dir, ctx.scratch}
    assert ctx.entry.source_dir in plan.ro
    conf = yaml.safe_load((hermes / "config.yaml").read_text())
    assert conf == runner.config(ctx)
    allow = json.loads((hermes / "shell-hooks-allowlist.json").read_text())
    assert allow == {"approvals": [{"event": "pre_tool_call",
                                    "command": runner.hook_command()}]}


# Haskap's check, standing in on a Unix socket: answers each command by ``allowed``, keeping
#   what it was asked.
def _risk_socket(path: Path, allowed, asked: list):
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(8)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                q = json.loads(conn.recv(65536).split(b"\n", 1)[0])
                asked.append(q["command"])
                ok = allowed(q["command"])
                conn.sendall(json.dumps({"allowed": ok, "reason": "said so"}).encode() + b"\n")

    threading.Thread(target=serve, daemon=True).start()
    return srv


def _hook(event: dict, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/python3", "-I", str(HOOK), str(HOOK.parent)],
                          input=json.dumps(event), capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", **env}, check=False)


def test_its_hook_checks_commands_and_what_it_types_into_a_process(tmp_path):
    from adapters.hermes_agent_adapter import runner

    asked: list[str] = []
    sock = tmp_path / "risk.sock"
    srv = _risk_socket(sock, lambda c: "rm -rf" not in c, asked)
    env = {"HASKAP_RISK_SOCKET": str(sock),
           "HASKAP_SHELL_TOOLS": json.dumps(list(runner.SHELL_TOOLS)),
           "HASKAP_INPUT_TOOLS": json.dumps(runner.INPUT_TOOLS)}
    base = {"hook_event_name": "pre_tool_call", "session_id": "s", "cwd": "/w"}
    try:
        ok = _hook({**base, "tool_name": "terminal", "tool_input": {"command": "ls"}}, env)
        no = _hook({**base, "tool_name": "terminal", "tool_input": {"command": "rm -rf /"}},
                   env)
        typed = _hook({**base, "tool_name": "process_manage",
                       "tool_input": {"action": "submit", "session_id": "p1",
                                      "data": "rm -rf ~"}}, env)
        polled = _hook({**base, "tool_name": "process_manage",
                        "tool_input": {"action": "poll", "session_id": "p1"}}, env)
        other = _hook({**base, "tool_name": "read_file", "tool_input": {"path": "x"}}, env)
    finally:
        srv.close()
    assert ok.returncode == 0 and ok.stdout == ""
    assert no.returncode == 2 and "did not allow" in no.stderr
    assert typed.returncode == 2
    assert polled.returncode == 0 and other.returncode == 0
    assert asked == ["ls", "rm -rf /", "rm -rf ~"]
    # No check to ask: it blocks (exit 2), and Hermes' fail_closed blocks any other failure.
    gone = _hook({**base, "tool_name": "terminal", "tool_input": {"command": "ls"}},
                 {**env, "HASKAP_RISK_SOCKET": str(tmp_path / "nobody.sock")})
    assert gone.returncode == 2


# The proxy, standing in: a scripted Chat Completions model, streamed as Hermes asks for it
#   (each request that offers tools gets the next scripted step: a tool call, or the final
#   answer), and Haskap's search service on the run's search grant. Every request is kept.
class StandIn(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    searched: ClassVar[list[dict]] = []
    steps: ClassVar[list] = STEPS

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, doc: dict, status: int = 200):
        out = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        auth = self.headers.get("Authorization")
        if self.path == "/haskap/search":
            StandIn.searched.append({"auth": auth, "body": body})
            return self._json({"results": [{"title": "Hermes Agent", "snippet": "SEARCH-HIT",
                                            "url": "https://example.org/hermes"}],
                               "left": None, "limit": None, "note": "untrusted"})
        n = sum(1 for s in StandIn.seen if s["body"].get("tools"))
        StandIn.seen.append({"path": self.path, "auth": auth or self.headers.get("x-api-key"),
                             "body": body})
        steps = StandIn.steps
        step = steps[min(n, len(steps) - 1)] if body.get("tools") else None
        if self.path == "/v1/messages":
            return self._messages(body, step, n)
        if step is None:
            delta, finish = {"role": "assistant", "content": "Done: hello.txt is written."}, "stop"
        else:
            name, args = step
            delta = {"role": "assistant", "content": None, "tool_calls": [{
                "index": 0, "id": f"call_{n}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        head = {"id": f"chatcmpl-{len(StandIn.seen)}", "created": 0,
                "model": body.get("model", "m")}
        if not body.get("stream"):
            msg = dict(delta)
            for c in msg.get("tool_calls") or ():
                c.pop("index", None)
            return self._json({**head, "object": "chat.completion", "usage": usage, "choices": [
                {"index": 0, "message": msg, "finish_reason": finish}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in ({"choices": [{"index": 0, "delta": delta}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                      {"choices": [], "usage": usage}):
            data = {**head, "object": "chat.completion.chunk", **chunk}
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")

    # Answers one Anthropic Messages request with ``step`` (a tool call, or the final answer),
    #   whole or streamed as it asks.
    def _messages(self, body: dict, step, n: int):
        if step is None:
            block = {"type": "text", "text": "Done: hello.txt is written."}
            stop = "end_turn"
        else:
            name, args = step
            block = {"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": args}
            stop = "tool_use"
        msg = {"id": f"msg_{len(StandIn.seen)}", "type": "message", "role": "assistant",
               "model": body.get("model", "m"), "stop_sequence": None}
        if not body.get("stream"):
            return self._json({**msg, "content": [block], "stop_reason": stop,
                               "usage": {"input_tokens": 10, "output_tokens": 5}})
        start = ({"type": "text", "text": ""} if block["type"] == "text"
                 else {**block, "input": {}})
        delta = ({"type": "text_delta", "text": block["text"]} if block["type"] == "text"
                 else {"type": "input_json_delta", "partial_json": json.dumps(block["input"])})
        events = [
            ("message_start", {"type": "message_start", "message": {
                **msg, "content": [], "stop_reason": None,
                "usage": {"input_tokens": 10, "output_tokens": 0}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": start}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": delta}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta",
                               "delta": {"stop_reason": stop, "stop_sequence": None},
                               "usage": {"output_tokens": 5}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for e, d in events:
            self.wfile.write(f"event: {e}\ndata: {json.dumps(d)}\n\n".encode())


# Returns: The text of every tool result Hermes sent back to the model in ``body``, either
#   protocol's (Chat Completions' tool messages, Anthropic Messages' tool_result blocks).
def _results_in(body: dict) -> list[str]:
    out = []
    for m in body.get("messages") or []:
        if m.get("role") == "tool":
            out.append(json.dumps(m.get("content")))
        elif isinstance(m.get("content"), list):
            out += [json.dumps(b.get("content")) for b in m["content"]
                    if isinstance(b, dict) and b.get("type") == "tool_result"]
    return out


# Haskap's check, standing in: refuses the command that touches blocked.txt, keeping what it
#   was shown.
class Checker:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        Checker.asked.append(action.command)
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


# Runs Hermes Agent's "solve" in its jail against the stand-in on an API key route of
#   ``provider`` (``model``), with a search grant for Haskap's search.
# Returns: (its Outcome, every request the stand-in model saw, every search the stand-in
#   service answered).
def scenario(run_dir: Path, provider: str = "openai", model: str = "openai/gpt-4.1-mini"):
    StandIn.seen, StandIn.searched, Checker.asked = [], [], []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing 'hello from hermes'.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxh-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    granted = entry_run._search_grant
    entry_run._search_grant = lambda *a, **kw: ("hx-search-grant", "grant-s", "")
    try:
        outcome = entry_run.run_entry(
            "hermes-agent", "solve", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider=provider, workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model=model, checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        entry_run._search_grant = granted
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, list(StandIn.seen), list(StandIn.searched)


# Returns: The text of the tool results Hermes sent back to the model, in order, from its last
#   request of the task's conversation (the last offering tools: its side requests, such as a
#   session title, offer none).
def tool_results(seen: list[dict]) -> list[str]:
    turns = [s for s in seen if s["body"].get("tools")]
    return _results_in(turns[-1]["body"]) if turns else []


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# Returns: Every failed expectation of a finished scenario (empty when all hold); ``path`` is
#   the model route it should have used.
def failures(run_dir: Path, outcome, seen: list[dict], searched: list[dict],
             path: str = "/chat/completions") -> list[str]:
    hello = run_dir / "ws" / "hello.txt"
    results = " ".join(tool_results(seen))
    offered = {t.get("name") or t["function"]["name"]
               for s in seen for t in s["body"].get("tools") or ()}
    model = [s for s in seen if s["path"] in ("/chat/completions", "/v1/messages",
                                              "/responses")]
    checks = {
        "it spoke the route's protocol": bool(model) and {s["path"] for s in model} == {path},
        "completed": outcome.status == "completed",
        "made its change": hello.is_file() and hello.read_text() == "hello from hermes\n",
        "its hook asked Haskap's check first": Checker.asked[:2] == [
            "printf 'hello from hermes\\n' > hello.txt", "touch blocked.txt"],
        "the refused command never ran": not (run_dir / "ws" / "blocked.txt").exists(),
        "it was told why": "safety check did not allow" in results,
        "it searched through Haskap on the run's search grant": [
            (s["auth"], s["body"].get("query")) for s in searched] == [
            ("Bearer hx-search-grant", "hermes agent nous research")],
        "the search's results reached it": "SEARCH-HIT" in results,
        "every model request carried the grant token": bool(model) and all(
            str(s["auth"]).removeprefix("Bearer ").startswith("hx-") for s in model),
        "only its coding tools and Haskap's were offered": offered == {
            "read_file", "write_file", "patch", "search_files", "terminal", "process_manage",
            "todo_list", "memory", "skill_manage", "skill_view", "skills_list",
            "mcp__haskap_web__search", "mcp__haskap_web__fetch"},
        "what it learned stayed in the scratch": "HASKAP-NOTE" in _read(
            run_dir / "scratch" / "hermes-home" / "memories" / "MEMORY.md") and (
            run_dir / "scratch" / "hermes-home" / "skills").is_dir() and sorted(
            p.name for p in (run_dir / "ws").iterdir()) == ["hello.txt"],
        "its settings were not changed": "fail_closed: true" in (
            run_dir / "scratch" / "hermes-home" / "config.yaml").read_text(),
    }
    return [name for name, ok in checks.items() if not ok]


def _installed():
    try:
        return install.installed(_entry())
    except Exception:  # noqa: BLE001 - test mode may refuse the toolchains folder
        return None


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works() and os.path.exists("/usr/bin/python3")


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_it_runs_jailed_searches_through_haskap_and_its_hook_blocks_what_haskap_refuses(
        tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen, searched = scenario(tmp_path)
    assert failures(tmp_path, outcome, seen, searched) == [], outcome
    assert _entry().source_refusal() == ""


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_on_an_anthropic_key_it_speaks_messages_to_the_proxy(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen, searched = scenario(tmp_path, "anthropic", "anthropic/claude-haiku-5-5")
    assert failures(tmp_path, outcome, seen, searched, "/v1/messages") == [], outcome
