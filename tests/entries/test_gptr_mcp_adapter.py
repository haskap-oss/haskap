# tests/entries/test_gptr_mcp_adapter.py
# Purpose: Checks the GPT Researcher MCP entry ("Research the web with my coding agent"): a
#   skill pack that gives its host agent (Claude Code, Codex or OpenCode) GPT Researcher's own
#   MCP server (assafelovic/gptr-mcp v0.0.1, server.py, stdio) on GPT Researcher 0.17.0. Its
#   manifest (its own repository pinned at its release, its whole tree unchanged; its
#   requirements.txt's packages locked by hash with gpt-researcher 0.17.0; its OpenAI route,
#   Tavily account and hosts); its server named with exactly the tools upstream registers; its
#   shim (as `mcp run server.py` starts it: its routes under their own names, none of its
#   host's grant); its brief; Claude Code, Codex and OpenCode given the server with only those
#   tools; and, where it is installed, the real broker and jail: the MCP handshake, its tools
#   listed, a research on the question (Tavily and the page it finds standing in over TLS
#   through the host's one way out, the model through the relay) and a report written from it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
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
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness.entries import broker, install, packs, registry
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
TOOLS = ("conduct_research", "write_report", "get_research_sources", "get_research_context")
PAGE = ("The haskap (Lonicera caerulea) is a blue honeysuckle berry. Its plants survive "
        "winters down to about -46 C, and its berries ripen in early summer.")
PAGE_URL = "https://api.tavily.com/haskap-notes"
# A grant token of the run's (its route's), as the broker passes one.
GRANT = "hx-" + "g" * 32
REPORT = (f"# Haskap hardiness\n\nThe haskap survives winters to about -46 C "
          f"([Haskap notes]({PAGE_URL})).\n\n## References\n\n- {PAGE_URL}\n")


def _entry() -> registry.Entry:
    e = registry.get("gptr-mcp")
    assert e is not None, "gptr-mcp is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ manifest

def test_it_is_a_sound_pack_on_its_three_hosts():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.models is None
    assert m.outcome == "Research the web with my coding agent" and m.shelf == "research"
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    assert packs.problems(e) == []
    assert m.pack.skills == () and m.pack.tools == {} and m.pack.brief == "brief.md"
    (p,) = m.entry_points
    assert p.id == "research" and p.uses == "change"
    assert [(o.name, o.kind, o.glob) for o in p.outputs] == [("report", "report", "report.md"),
                                                             ("change", "files", "")]
    assert m.risk.tier == "R2" and m.controls["search"] == "recorded"


# Its own repository at its one release, the whole tree; its requirements.txt's packages, with
# the newest gpt-researcher before the lock, every wheel by hash, and the three of GPT
# Researcher's dependencies published only as source built as the gpt-researcher entry builds
# them.
def test_it_is_its_own_repository_at_its_release_with_its_requirements_locked():
    e = _entry()
    m = e.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        "https://github.com/assafelovic/gptr-mcp", "e8ba77d530c468b62af072e9a631ec83aa83ccd3",
        "v0.0.1", "MIT")
    assert_source(e)
    from harness.entries import upstream

    record = upstream.read_record(e.source_dir)
    assert record["commit"] == m.upstream.commit and "paths" not in record
    asked = [ln.split("#")[0].strip() for ln in
             (e.source_dir / "requirements.txt").read_text(encoding="utf-8").splitlines()]
    asked = [a for a in asked if a]
    assert asked == ["gpt-researcher>=0.12.16", "python-dotenv", "mcp>=1.6.0",
                     "fastapi>=0.103.1", "uvicorn>=0.23.2", "pydantic>=2.3.0", "loguru>=0.7.0"]
    lock = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    for name in ("gpt-researcher==0.17.0", "mcp==1.30.0", "python-dotenv==", "loguru==",
                 "fastapi==", "uvicorn==", "langchain-openai=="):
        assert f"\n{name}" in lock, name
    assert "--hash=sha256:01a230e487b24c36810fedf6f02555fb410cc6f46a1288c9940a42333ca2be7c" \
        in lock
    gptr = registry.get("gpt-researcher")
    assert (e.adapter_dir / "source-builds.txt").read_text(encoding="utf-8").splitlines()[-3:] == (
        gptr.adapter_dir / "source-builds.txt").read_text(encoding="utf-8").splitlines()[-3:]
    assert m.install.source_builds == "source-builds.txt"


def test_its_tools_are_exactly_those_upstream_registers():
    e = _entry()
    srv = e.manifest.pack.mcp["gptr"]
    assert srv.command == "venv/bin/python"
    assert srv.args == ("-I", "{adapter}/shim/haskap_gptr_mcp.py", "{source}")
    assert srv.tools == TOOLS and srv.code_tools == {}
    code = (e.source_dir / "server.py").read_text(encoding="utf-8")
    assert tuple(re.findall(r"@mcp\.tool\(\)\s+async def (\w+)\(", code)) == TOOLS
    assert srv.env["LANGSMITH_TRACING"] == "false"


# Its search on the person's Tavily account (its default retriever, which its .env.example
# names as required), its pages read from the public web, its models and embeddings OpenAI's
# through the proxy on the run's grant (its tool route).
def test_its_route_account_and_hosts_are_gpt_researchers_defaults():
    from harness.entries import accounts

    e = _entry()
    m = e.manifest
    ((route),) = m.pack.tool_routes
    assert (route.provider, route.base_url_env, route.key_env, route.plan) == (
        "openai", "OPENAI_BASE_URL", "OPENAI_API_KEY", True)
    assert m.accounts == ("tavily",) and m.account_use["tavily"].required
    assert [f.env for f in accounts.ACCOUNTS["tavily"].fields] == ["TAVILY_API_KEY"]
    assert m.network.hosts == ("api.tavily.com",) and m.network.web == "public"
    example = (e.source_dir / ".env.example").read_text(encoding="utf-8")
    assert "TAVILY_API_KEY" in example and "OPENAI_API_KEY" in example


# ------------------------------------------------------------------ server, shim, brief, hosts

def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    # Its environment's interpreter where the platform puts it (Scripts\python.exe on Windows).
    py = install.venv_python(inst / "venv")
    py.parent.mkdir(parents=True)
    py.write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


def test_its_server_is_the_shim_on_its_source(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    e = _entry()
    (srv,) = packs.mcp_servers(e).values()
    assert srv["command"] == str(install.venv_python(inst / "venv"))
    assert srv["args"] == ["-I", f"{e.adapter_dir}/shim/haskap_gptr_mcp.py", str(e.source_dir)]
    assert srv["env"]["TIKTOKEN_CACHE_DIR"].startswith(f"{inst}/venv/lib/")
    assert srv["tools"] == list(TOOLS) and srv["code_tools"] == {}


# Its shim, as `mcp run server.py` starts it: its source's folder first on the import path,
# server.py imported and its FastMCP server run; its routes under their own names, its host's
# own grant removed; what it prints goes to stderr, its stdout (the buffer mcp's stdio transport
# writes to) the protocol's alone.
def test_its_shim_gives_its_routes_and_none_of_its_hosts_grant(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "utils.py").write_text("WHERE = 'its own folder'\n", encoding="utf-8")
    (src / "server.py").write_text(
        "import json, os, sys\nfrom utils import WHERE\n"
        "class M:\n    def run(self):\n        print('a report streamed')\n"
        "        sys.stdout.buffer.write(json.dumps({'where': WHERE, 'base': os.environ.get('OPENAI_BASE_URL'),"
        " 'key': os.environ.get('OPENAI_API_KEY'), 'own': os.environ.get('ANTHROPIC_AUTH_TOKEN'),"
        " 'left': sorted(k for k in os.environ if k.startswith('HASKAP_')),"
        " 'nltk': os.environ.get('NLTK_DATA')}).encode())\n        sys.stdout.flush()\n"
        "mcp = M()\n", encoding="utf-8")
    shim = _entry().adapter_dir / "shim" / "haskap_gptr_mcp.py"
    # The system python3 on Linux; on Windows this Python's own interpreter (a venv's
    # python.exe only starts it), with where Windows is.
    python = getattr(sys, "_base_executable", sys.executable) if sys.platform == "win32" \
        else "/usr/bin/python3"
    windows = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR")}
    proc = subprocess.run(
        [python, "-I", str(shim), str(src)], capture_output=True, text=True,
        env={**windows, "PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
             "HASKAP_TOOL__OPENAI_BASE_URL": "http://127.0.0.1:1",
             "HASKAP_TOOL__OPENAI_API_KEY": "hx-tool", "OPENAI_API_KEY": "hx-host",
             "ANTHROPIC_AUTH_TOKEN": "hx-host",
             "HASKAP_CLIENT_ONLY": "OPENAI_API_KEY,ANTHROPIC_AUTH_TOKEN"},
        timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "a report streamed" in proc.stderr
    assert json.loads(proc.stdout) == {"where": "its own folder", "base": "http://127.0.0.1:1",
                                       "key": "hx-tool", "own": None, "left": [],
                                       "nltk": str(tmp_path / ".cache" / "nltk_data")}


# Its shim names tiktoken's encodings in LiteLLM's wheel where its environment has them when
# the folder its manifest names is not there (Windows keeps site-packages in Lib\site-packages),
# and leaves a folder that is there as it is.
def test_its_shim_finds_the_bundled_tiktoken_encodings(tmp_path, monkeypatch):
    shim = _entry().adapter_dir / "shim" / "haskap_gptr_mcp.py"
    spec = importlib.util.spec_from_file_location("haskap_gptr_mcp_t", shim)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    pkg = tmp_path / "site" / "litellm"
    (pkg / "litellm_core_utils" / "tokenizers").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "venv" / "lib" / "python3.12"))
    mod.tiktoken_cache()
    assert os.environ["TIKTOKEN_CACHE_DIR"] == str(pkg / "litellm_core_utils" / "tokenizers")
    there = tmp_path / "there"
    there.mkdir()
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(there))
    mod.tiktoken_cache()
    assert os.environ["TIKTOKEN_CACHE_DIR"] == str(there)


def test_its_brief_says_how_to_research_and_where_the_report_goes(tmp_path):
    text = packs.brief(_entry(), tmp_path / "out")
    assert "<!--" not in text and "{outputs}" not in text
    for said in (*TOOLS, "research_id", f"{(tmp_path / 'out').as_posix()}/report.md", "Tavily"):
        assert said in text, said
    assert text.rstrip().endswith("## The task")


def _runner(name: str):
    path = HERE / "adapters" / f"{name}_adapter" / "runner.py"
    spec = importlib.util.spec_from_file_location(f"haskap_test_gptr_{name}_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_its_hosts_are_given_the_server_and_only_its_tools(tmp_path, monkeypatch):
    _installed(tmp_path, monkeypatch)
    claude = _runner("claude_code")
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, code = claude._pack_mcp(SimpleNamespace(pack="gptr-mcp", scratch=tmp_path),
                                  settings, "HOOK")
    assert args[2:] == [f"mcp__gptr__{t}" for t in TOOLS] and code == {}
    ctx = SimpleNamespace(pack="gptr-mcp", workspace=tmp_path, web_grant="", ask_grant="")
    over, _hooks, _code = _runner("codex")._mcp(ctx, "HOOK")
    enabled = next(s for s in over if s.startswith("mcp_servers.gptr.enabled_tools="))
    assert all(f'"{t}"' in enabled for t in TOOLS)
    opencode = _runner("opencode")
    got = opencode._mcp(ctx)
    allowed = {r["action"] for r in got["permissions"] if r["effect"] == "allow"}
    assert allowed == {opencode.mcp_tool_id("gptr", t) for t in TOOLS}


# A run of it gives its host its OpenAI route beside the host's own.
def test_a_run_gives_its_host_its_route():
    from harness.entries import run as entry_run

    host = registry.get("claude-code").manifest
    routes, _hosts = entry_run._tool_routes(host, _entry())
    assert "openai" in {r.provider for r in routes}


# ------------------------------------------------------------------ the real jail

def _jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("gptr-mcp")
    return e is not None and install.installed(e) is not None and _bwrap_works()


# The model standing in for OpenAI's, as GPT Researcher's openai provider (langchain-openai)
# asks it, through the relay: its agent choice, its sub-queries, and the report.
class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})
        n = len(ScriptedModel.seen)
        if self.path.endswith("/embeddings"):
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            out = json.dumps({"object": "list", "model": body.get("model", "m"),
                              "data": [{"object": "embedding", "index": i,
                                        "embedding": [0.1, 0.2, 0.3]}
                                       for i, _t in enumerate(texts)],
                              "usage": {"prompt_tokens": 1, "total_tokens": 1}}).encode()
            return self._send(out, "application/json")
        prompt = json.dumps(body.get("messages") or []).lower()
        if "agent_role_prompt" in prompt:
            text = json.dumps({"server": "Research Agent",
                               "agent_role_prompt": "You are a careful research assistant."})
        elif "search queries" in prompt or "list of strings" in prompt:
            text = json.dumps(["haskap cold hardiness"])
        else:
            text = REPORT
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if body.get("stream"):
            chunks = [{"id": f"c{n}", "object": "chat.completion.chunk", "created": 0,
                       "model": body.get("model", "m"),
                       "choices": [{"index": 0, "delta": {"role": "assistant", "content": text},
                                    "finish_reason": None}]},
                      {"id": f"c{n}", "object": "chat.completion.chunk", "created": 0,
                       "model": body.get("model", "m"),
                       "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                      {"id": f"c{n}", "object": "chat.completion.chunk", "created": 0,
                       "model": body.get("model", "m"), "choices": [], "usage": usage}]
            out = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
            return self._send(out + b"data: [DONE]\n\n", "text/event-stream")
        out = json.dumps({"id": f"chatcmpl-{n}", "object": "chat.completion", "created": 0,
                          "model": body.get("model", "m"),
                          "choices": [{"index": 0, "finish_reason": "stop",
                                       "message": {"role": "assistant", "content": text}}],
                          "usage": usage}).encode()
        self._send(out, "application/json")

    def _send(self, out: bytes, ctype: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


# A stand-in for Tavily's API (gpt_researcher/retrievers/tavily: POST /search with its key in
# the body) answering each search with one result of its own (PAGE_URL-<n>, as each sub-query
# finds pages of its own), and for those pages, over TLS with a certificate
# for api.tavily.com; every search and page asked for kept.
class _TavilyStandIn:

    def __init__(self, cert: Path, key: Path) -> None:
        import http.server
        import ssl

        self.searches: list[dict] = []
        self.pages: list[str] = []
        stand_in = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def _send(self, body: bytes, ctype: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                stand_in.searches.append(json.loads(self.rfile.read(n) or b"{}"))
                url = f"{PAGE_URL}-{len(stand_in.searches)}"
                self._send(json.dumps({"results": [
                    {"url": url, "title": "Haskap notes", "content": PAGE[:80],
                     "score": 0.9}]}).encode(), "application/json")

            def do_GET(self) -> None:
                stand_in.pages.append(self.path)
                self._send(f"<html><head><title>Haskap notes</title></head><body><p>{PAGE}"
                           "</p></body></html>".encode(), "text/html; charset=utf-8")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


CLIENT = r'''
import json, os, subprocess, sys
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
stray = []
def rpc(i, method, params):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method,
                              "params": params}) + "\n")
    p.stdin.flush()
    while True:
        line = p.stdout.readline()
        if not line:
            raise SystemExit("the server ended")
        try:
            m = json.loads(line)
        except ValueError:
            stray.append(line)
            continue
        if m.get("id") == i:
            return m
def out(m):
    print(json.dumps(m), flush=True)
def text(m):
    return "".join(c.get("text", "") for c in m["result"]["content"])
out(rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                          "clientInfo": {"name": "test", "version": "0"}}))
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
out(rpc(2, "tools/list", {}))
done = rpc(3, "tools/call", {"name": "conduct_research",
                             "arguments": {"query": "How cold-hardy is the haskap berry?"}})
out(done)
found = json.loads(text(done))
out(rpc(4, "tools/call", {"name": "write_report",
                          "arguments": {"research_id": found.get("research_id", "")}}))
out(rpc(5, "tools/call", {"name": "get_research_sources",
                          "arguments": {"research_id": found.get("research_id", "")}}))
p.stdin.close()
p.wait(60)
out({"stray": stray})
'''


# The real broker and jail, the server as its host starts it: GPT Researcher MCP's handshake
# and exactly its four tools; conduct_research on the question searches Tavily (standing in
# over TLS, its key the person's, through the host's one way out), reads the page it found,
# and gathers its context, its models at the relay with its route's grant; write_report writes
# the report from it; its sources are that page; only api.tavily.com reached.
@pytest.mark.skipif(not _jail_ready(), reason="GPT Researcher MCP or bubblewrap is not "
                    "installed")
def test_the_jail_researches_and_reports_with_its_tools(tmp_path, monkeypatch):
    from harness.entries import accounts, way_out
    from harness.entries import run as entry_run
    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_scanner_entries import _stand_in_certs

    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _stand_in_certs("api.tavily.com")
    (certs / "leaf.pem").write_bytes(leaf)
    (certs / "leaf.key").write_bytes(key)
    tavily = _TavilyStandIn(certs / "leaf.pem", certs / "leaf.key")
    ScriptedModel.seen = []
    model = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    run = tmp_path / "run"
    ws = run / "ws"
    ws.mkdir(parents=True)
    (ws / "ca.pem").write_bytes(ca)
    (ws / "client.py").write_text(CLIENT, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxg-", dir="/tmp"))
    gates = []
    real_gate = way_out.HostsGate

    def resolve(host: str, port: int):
        if host != "api.tavily.com":
            raise OSError(f"{host} is not reachable in this test")
        return ("127.0.0.1", tavily.port)

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=resolve)
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)
    # Its scraper looks the page's host up first (it reads only public addresses): the jail's
    # resolver asks the way out, which answers with the host's public address (one stood in
    # here; its connection, by name, still reaches the stand-in).
    import socket

    from harness.runtime import browser_gate

    real_vetted = browser_gate.vetted
    monkeypatch.setattr(browser_gate, "vetted", lambda host, port, *, local: (
        ((socket.AF_INET, ("93.184.216.34", port)),), "") if host == "api.tavily.com"
        else real_vetted(host, port, local=local))
    # The person's Tavily account, which the broker gives its host's jail for the pack.
    monkeypatch.setattr(accounts, "env_for", lambda m: (
        {"TAVILY_API_KEY": "tvly-person"} if m.id == "gptr-mcp" else {}))
    (srv,) = packs.mcp_servers(_entry()).values()
    host_m = registry.get("claude-code").manifest
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    try:
        with entry_run._way_out(host_m, "api_key", False, ptmp, lambda _e: None, "g",
                                model.server_address[1], record=run / way_out.RECORD,
                                web_limit=20,
                                extra_hosts=_entry().manifest.network.hosts) as relay:
            req = {"entry": "claude-code", "pack": "gptr-mcp",
                   "proxy_socket": entry_run._as_tmp(relay, ptmp),
                   "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"),
                                     srv["command"], *srv["args"]],
                            "env": {"HOME": str(ws), "TMPDIR": str(ws), **srv["env"],
                                    "OPENAI_BASE_URL": f"http://127.0.0.1:{broker.PROXY_PORT}",
                                    "OPENAI_API_KEY": GRANT,
                                    "REQUESTS_CA_BUNDLE": str(ws / "ca.pem"),
                                    "SSL_CERT_FILE": str(ws / "ca.pem")},
                            "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
            cmd, jail_env, tok = b.command(req)
            proc = subprocess.run(cmd, env={**subprocess_env(jail_env, harness_tools=False),
                                            **tok},
                                  capture_output=True, text=True, timeout=900, check=False)
    finally:
        tavily.close()
        model.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0, proc.stderr[-3000:]
    hello, listed, research, report, sources, stray = (
        json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{"))
    assert hello["result"]["serverInfo"]["name"] == "GPT Researcher"
    assert {t["name"] for t in listed["result"]["tools"]} == set(TOOLS)
    found = json.loads("".join(c["text"] for c in research["result"]["content"]))
    assert found["status"] == "success", found
    assert "-46 C" in found["context"], (found, tavily.searches, tavily.pages)
    assert found["source_urls"] and all(u.startswith(PAGE_URL) for u in found["source_urls"])
    written = json.loads("".join(c["text"] for c in report["result"]["content"]))
    assert written["status"] == "success" and "-46 C" in written["report"], written
    listed_sources = json.loads("".join(c["text"] for c in sources["result"]["content"]))
    assert listed_sources["source_urls"] == found["source_urls"]
    assert stray == {"stray": []}, stray
    # Tavily was asked with the person's key; the page was read; the model only with the
    # route's grant.
    assert tavily.searches and all(s.get("api_key") == "tvly-person" for s in tavily.searches)
    assert tavily.pages and all(p.startswith("/haskap-notes-") for p in tavily.pages)
    chats = [s for s in ScriptedModel.seen if s["path"].endswith("/chat/completions")]
    assert chats and all(s["auth"] == f"Bearer {GRANT}" for s in ScriptedModel.seen)
    (g,) = gates
    assert set(g.reached()) == {"api.tavily.com:443"}
    assert_source(_entry(), "the jail wrote into the pinned source")
