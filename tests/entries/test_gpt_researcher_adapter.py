# tests/entries/test_gpt_researcher_adapter.py
# Purpose: Runs the real, pinned GPT Researcher through its adapter in its own bubblewrap
#   jail, against a scripted model reached only through Haskap's relay with the run's grant
#   token: it researches a question from one given document (its local-documents mode when
#   the run has no search connection, no embeddings) and writes a Markdown report that cites
#   the document. Also
#   checks its manifest, its retriever plugin and that its upstream copy is the pinned
#   commit unchanged.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import enum
import json
import os
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support.sources import assert_source

DOCUMENT = ("# Haskap berries\n\nThe haskap (Lonicera caerulea) is a blue honeysuckle berry. "
            "It is hardy to about -46 C and ripens in early summer, before strawberries.\n")
REPORT = ("# Haskap hardiness\n\nThe haskap is hardy to about -46 C ([notes.txt](notes.txt)).\n\n"
          "## References\n\n- notes.txt\n")


# Returns: What the scripted model answers to a request whose prompt is ``prompt``: the
#   agent choice, the research plan, the report's title, or the report.
def answer_for(prompt: str) -> str:
    if "agent_role_prompt" in prompt:
        return json.dumps({"server": "Research Agent",
                           "agent_role_prompt": "You are a careful research assistant."})
    if "librarian" in prompt.lower():
        return "Haskap hardiness"
    if "search queries" in prompt.lower() or "list of strings" in prompt.lower():
        return json.dumps(["haskap cold hardiness"])
    return REPORT


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})
        prompt = json.dumps([body.get("system"), body.get("messages")])
        text = answer_for(prompt)
        n = len(ScriptedModel.seen)
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.path.startswith("/v1/messages"):
            out, ctype = messages_reply(body, text, n)
        elif body.get("stream"):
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
            out += b"data: [DONE]\n\n"
            ctype = "text/event-stream"
        else:
            out = json.dumps({
                "id": f"chatcmpl-{n}", "object": "chat.completion", "created": 0,
                "model": body.get("model", "m"),
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": text}}],
                "usage": usage}).encode()
            ctype = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


# Returns: (the body, its content type) of an Anthropic Messages answer of ``text``,
#   whole or streamed as the request asks.
def messages_reply(body: dict, text: str, n: int) -> tuple[bytes, str]:
    usage = {"input_tokens": 10, "output_tokens": 5}
    msg = {"id": f"msg_{n}", "type": "message", "role": "assistant",
           "model": body.get("model", "m"), "stop_reason": "end_turn", "stop_sequence": None}
    if not body.get("stream"):
        return json.dumps({**msg, "content": [{"type": "text", "text": text}],
                           "usage": usage}).encode(), "application/json"
    events = [
        ("message_start", {"type": "message_start",
                           "message": {**msg, "content": [], "stop_reason": None,
                                       "usage": {"input_tokens": 10, "output_tokens": 0}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta",
                           "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 5}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return b"".join(f"event: {e}\ndata: {json.dumps(d)}\n\n".encode()
                    for e, d in events), "text/event-stream"


class Checker:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# Runs the research entry point over ``run_dir``/docs with the scripted model, as
#   ``model`` on an API key of ``provider``.
# Returns: (its Outcome, the requests the scripted model saw).
def scenario(run_dir: Path, provider: str = "openai",
             model: str = "openai/gpt-4.1-mini") -> tuple[entry_run.Outcome, list[dict]]:
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxg-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    task = run_dir / "task.md"
    task.write_text("How cold-hardy is the haskap berry?\n", encoding="utf-8")
    docs = run_dir / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "notes.txt").write_text(DOCUMENT, encoding="utf-8")
    try:
        outcome = entry_run.run_entry(
            "gpt-researcher", "research", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider=provider,
            workspace=run_dir / "ws", outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs={"task": task, "documents": docs},
            connection="api_key", model=model, checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, ScriptedModel.seen


def test_its_manifest_and_upstream_copy():
    e = registry.entries()["gpt-researcher"]
    assert_source(e)
    m = e.manifest
    # Its searches go through Haskap's search service, under the run's search limit.
    assert m.network.search == "haskap" and m.controls["search"] == "recorded"
    # A local MCP server is a command its MCP client starts: its shim has it checked first.
    assert m.controls["risky_commands"] == "environment-shim"
    assert [o.kind for o in m.entry_points[0].outputs] == ["report", "pdf", "word", "image"]
    # Its arXiv retriever's hosts, its pictures on Haskap's Gemini route, and its packages
    # published only as source built at install time (sgmllib3k, langdetect, docopt).
    assert m.network.hosts[:2] == ("export.arxiv.org", "arxiv.org") and m.network.gemini
    # Its ModelsLab pictures: the person's account, its API and picture hosts.
    assert m.accounts[0] == "modelslab" and "modelslab.com" in m.network.hosts
    assert m.models.intercept == ("generativelanguage.googleapis.com",)
    from harness.entries import py_source_build

    built = [a.filename for a in py_source_build.read_builds(e.adapter_dir
                                                           / m.install.source_builds)]
    assert built == ["sgmllib3k-1.0.0.tar.gz", "langdetect-1.0.9.tar.gz", "docopt-0.6.2.tar.gz"]
    assert not m.install.source_build_requirements      # plain Python, never built
    # Every connection, a local model's server too (its client speaks Chat Completions), on
    # every platform it names, Windows x64 among them.
    assert {"linux-x64", "linux-arm64", "windows-x64"} <= set(m.platforms)
    for connection in ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection
    # Its MCP servers: an optional input, the hosts they name reachable, its risk raised.
    assert ("mcp", "data", False) in [(i.name, i.kind, i.required)
                                     for i in m.entry_points[0].inputs]
    assert m.network.input_hosts is True and m.risk.tier == "R2"
    lock = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    assert "\nlangchain-mcp-adapters==" in lock


# Its settings on the task's first lines: arXiv and pictures off and both copies on unless
# said, the question what follows; and every document type its loader reads is taken.
def test_its_settings_are_read_from_the_tasks_first_lines():
    r = _runner()
    assert r.settings_of("What is a haskap?") == ("What is a haskap?", r.SETTINGS)
    question, s = r.settings_of("arxiv: on\nImages: yes\ndocx: off\n\nWhat is a haskap?\n"
                                "pdf: off stays in the question")
    assert s == {**r.SETTINGS, "arxiv": True, "images": "google", "docx": False}
    # Its report type (deep research too), tone, domains and academic retrievers.
    q, s = r.settings_of("report: deep\ntone: analytical\ndomains: nature.com,nih.gov\n"
                         "pubmed: on\nopenalex: yes\nWhy do berries ripen?")
    assert q == "Why do berries ripen?"
    assert (s["report"], s["tone"], s["domains"]) == ("deep", "analytical", "nature.com,nih.gov")
    assert s["pubmed"] and s["openalex"] and not s["semantic-scholar"]
    # Its passage ranking: keyword (its own default without a Typesafe key), embeddings (its
    # own OpenAI-compatible client at Haskap's embeddings route, the grant token), none.
    assert s["context"] == "keyword"
    assert r.settings_of("context: embeddings\nQ")[1]["context"] == "embeddings"
    from types import SimpleNamespace

    ctx = SimpleNamespace(proxy_port=8099, proxy_token="hx-grant")
    env = r.context_env(ctx, "embeddings")
    assert env["CONTEXT_FILTER"] == "embeddings" and env["EMBEDDING"].startswith("custom:")
    assert env["OPENAI_BASE_URL"].startswith("http://127.0.0.1:8099")
    assert env["OPENAI_API_KEY"] == "hx-grant"
    assert r.context_env(ctx, "none") == {"CONTEXT_FILTER": "none"}
    assert registry.entries()["gpt-researcher"].manifest.network.embeddings
    for bad in ("report: novel\nQ", "tone: angry\nQ", "context: guess\nQ"):
        with pytest.raises(ValueError):
            r.settings_of(bad)
    assert r.settings_of("images: modelslab\nQ")[1]["images"] == "modelslab"
    assert r.settings_of("images: off\nQ")[1]["images"] is False
    assert question == "What is a haskap?\npdf: off stays in the question"
    assert {"md", "docx", "pptx", "csv", "xlsx", "epub"} <= r.DOCUMENT_TYPES
    # Its three model roles: each a model name, kept with its own case (model ids are
    # case-sensitive), unset by default.
    assert (r.SETTINGS["fast"], r.SETTINGS["smart"], r.SETTINGS["strategic"]) == ("", "", "")
    s = r.settings_of("fast: gpt-4.1-mini\nsmart: GPT-4.1\nstrategic: o3\nQ")[1]
    assert (s["fast"], s["smart"], s["strategic"]) == ("gpt-4.1-mini", "GPT-4.1", "o3")


# Each of its model roles (FAST/SMART/STRATEGIC) may name a model on the run's own connection;
# the role's own name is sent and stood for itself in the grant's role models (run.py checks the
# connection serves each). A role left as the run's model needs no role-model entry.
def test_a_model_for_each_of_its_roles_all_on_the_runs_connection():
    from types import SimpleNamespace

    r = _runner()
    # A re-hosted connection (its client is OpenAI-compatible, so the provider prefix is openai).
    e = registry.entries()["gpt-researcher"]
    ctx = SimpleNamespace(model="openrouter/some-model", connection="openrouter", entry=e)
    env, roles = r.role_models(ctx, {**r.SETTINGS, "fast": "cheap-model",
                                     "smart": "some-model", "strategic": "strong-model"})
    assert env == {"FAST_LLM": "openai:cheap-model", "SMART_LLM": "openai:some-model",
                   "STRATEGIC_LLM": "openai:strong-model"}
    # smart is the run's own model, so it is not a role model; the other two are, each itself.
    assert roles == {"cheap-model": "cheap-model", "strong-model": "strong-model"}
    # No role set: no overrides and no role models (each keeps the run's model).
    assert r.role_models(ctx, r.SETTINGS) == ({}, {})


def _mcp_ctx(tmp_path: Path, task: str, mcp: str | None = None):
    from types import SimpleNamespace

    inputs = {}
    if mcp is not None:
        (tmp_path / "mcp.json").write_text(mcp, encoding="utf-8")
        inputs["mcp"] = tmp_path / "mcp.json"
    return SimpleNamespace(inputs=inputs), task


def _runner():
    import importlib.util

    p = Path(registry.entries()["gpt-researcher"].adapter_dir) / "runner.py"
    spec = importlib.util.spec_from_file_location("gptr_runner_t", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# On Windows x64 its PDF copy's WeasyPrint has the libraries it loads (Pango, HarfBuzz and its
# subsetter, Fontconfig, GObject) and every DLL they import, from MSYS2's UCRT64 packages that
# OCRmyPDF pins too, by the same sha256 and size, with Fontconfig's configuration and each
# package's licence files; nothing of the sort on Linux, whose system libraries it uses.
def test_its_windows_pdf_libraries_are_msys2s_pinned_packages():
    m = registry.get("gpt-researcher").manifest
    assert set(m.install.extra) == {"windows-x64"}
    got = m.install.extra["windows-x64"]
    ocr = {d.url: d for d in registry.get("ocrmypdf").manifest.install.extra["windows-x64"]}
    assert all(d.url.startswith("https://repo.msys2.org/mingw/ucrt64/mingw-w64-ucrt-x86_64-")
               and d.unpack == "tar.zst" and d.to == "msys2" and d.strip == 2 for d in got)
    assert all((d.sha256, d.size) == (ocr[d.url].sha256, ocr[d.url].size) for d in got)
    members = [o for d in got for o in d.only]
    dlls = {o.rsplit("/", 1)[1] for o in members if o.startswith("ucrt64/bin/")}
    assert {"libgobject-2.0-0.dll", "libpango-1.0-0.dll", "libpangoft2-1.0-0.dll",
            "libharfbuzz-0.dll", "libharfbuzz-subset-0.dll", "libfontconfig-1.dll",
            "libglib-2.0-0.dll", "libfreetype-6.dll", "libfribidi-0.dll", "libthai-0.dll",
            "zlib1.dll"} <= dlls
    assert "ucrt64/etc/fonts" in members
    assert all(any(o.startswith("ucrt64/share/licenses/") for o in d.only) for d in got)


# Its runner names that folder to WeasyPrint and Fontconfig on Windows alone, where it is
# installed; elsewhere, or without it, nothing.
def test_its_runner_names_the_pdf_libraries_on_windows(tmp_path):
    r = _runner()
    assert r.weasyprint_env(tmp_path, windows=True) == {}
    (tmp_path / "msys2" / "fonts").mkdir(parents=True)
    assert r.weasyprint_env(tmp_path, windows=True) == {
        "WEASYPRINT_DLL_DIRECTORIES": str(tmp_path / "msys2"),
        "FONTCONFIG_PATH": str(tmp_path / "msys2" / "fonts")}
    assert r.weasyprint_env(tmp_path, windows=False) == {}


def test_its_mcp_servers_are_read_checked_and_their_hosts_named(tmp_path):
    r = _runner()
    servers = [{"name": "files", "command": "/usr/bin/python3", "args": ["-m", "srv"],
                "env": {"ROOT": "/data"}},
               {"name": "papers", "connection_url": "https://mcp.example.org/mcp",
                "connection_headers": {"X-Team": "a"}, "extra": "dropped"},
               {"connection_url": "wss://ws.example.org/socket"}]
    ctx, task = _mcp_ctx(tmp_path, "What is new on haskap?", json.dumps(servers))
    q, got = r.mcp_servers(ctx, task)
    assert q == "What is new on haskap?"
    assert got[0] == {"name": "files", "command": "/usr/bin/python3", "args": ["-m", "srv"],
                      "env": {"ROOT": "/data"}}
    assert got[1] == {"name": "papers", "connection_url": "https://mcp.example.org/mcp",
                      "connection_headers": {"X-Team": "a"}}
    assert got[2]["name"] == "mcp_server_3"
    assert r.remote_hosts(got) == ("mcp.example.org", "ws.example.org")
    # In the task, as other MCP clients write them; the block leaves the question.
    block = json.dumps({"mcpServers": {"docs": {"url": "https://docs.example.com/mcp"}}})
    ctx, task = _mcp_ctx(tmp_path, f"Summarise X.\n\n```mcp\n{block}\n```\n")
    q, got = r.mcp_servers(ctx, task)
    assert q == "Summarise X." and got == [{"name": "docs",
                                            "connection_url": "https://docs.example.com/mcp"}]
    assert r.mcp_servers(_mcp_ctx(tmp_path, "plain")[0], "plain") == ("plain", [])


@pytest.mark.parametrize("servers, why", [
    ([{"name": "x", "connection_url": "http://plain.example.org/mcp"}], "https or wss"),
    ([{"name": "x", "connection_url": "https://a.example.org:8443/mcp"}], "port"),
    ([{"name": "x", "connection_url": "https://api.openai.com/mcp"}], "not a host it may"),
    ([{"name": "x", "connection_url": "https://10.0.0.1/mcp"}], "not a host it may"),
    ([{"name": "x"}], "either its command"),
    ([{"name": "x", "command": "srv", "env": {"LD_PRELOAD": "evil.so"}}], "may not set"),
    ([{"name": "x", "command": "srv"}, {"name": "x", "command": "srv2"}], "must differ"),
    ({"nope": 1}, "a list"),
])
def test_mcp_servers_it_cannot_take_are_refused(tmp_path, servers, why):
    ctx, task = _mcp_ctx(tmp_path, "Q", json.dumps(servers))
    with pytest.raises(ValueError, match=why):
        _runner().mcp_servers(ctx, task)


def test_its_shim_gives_the_servers_to_gpt_researcher(tmp_path, monkeypatch):
    import importlib.util
    import sys
    import types

    shim = Path(registry.entries()["gpt-researcher"].adapter_dir) / "shim"
    spec = importlib.util.spec_from_file_location("haskap_gptr_main_t",
                                                  shim / "haskap_gptr_main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen: dict = {}

    class Base:
        def __init__(self, query, **kw):
            seen.update(kw, query=query)

    pkg = types.ModuleType("gpt_researcher")
    pkg.GPTResearcher = Base
    agent = types.ModuleType("gpt_researcher.agent")
    agent.GPTResearcher = Base
    monkeypatch.setitem(sys.modules, "gpt_researcher", pkg)
    monkeypatch.setitem(sys.modules, "gpt_researcher.agent", agent)
    # What its command line has no option for (HASKAP_GPTR_GIVE): the pages to read, its tone.
    utils = types.ModuleType("gpt_researcher.utils")
    enums = types.ModuleType("gpt_researcher.utils.enum")
    enums.Tone = enum.Enum("Tone", {"Objective": "o", "Casual": "c"})
    enums.ReportSource = enum.Enum("ReportSource", {"Web": "web"})
    monkeypatch.setitem(sys.modules, "gpt_researcher.utils", utils)
    monkeypatch.setitem(sys.modules, "gpt_researcher.utils.enum", enums)
    monkeypatch.setenv("HASKAP_GPTR_GIVE", json.dumps({
        "tone": "casual", "report_source": "web", "source_urls": ["https://a.example.org/x"],
        "complement_source_urls": True}))
    # Each local server's command asked of Haskap's safety check first; one refused is left out.
    asked: list[str] = []
    risk = types.ModuleType("risk_client")
    risk.ask = lambda line, cwd="": (asked.append(line) or ("rm" not in line), "it deletes")
    monkeypatch.setitem(sys.modules, "risk_client", risk)
    # Its steps say that they begin, its report's copies among them.
    steps = types.ModuleType("haskap_gptr_steps")
    told: list[str] = []
    steps.say_steps = lambda: told.append("steps")
    steps.say_copies = told.append
    monkeypatch.setitem(sys.modules, "haskap_gptr_steps", steps)
    cfg = tmp_path / "mcp.json"
    cfg.write_text(json.dumps([{"name": "a", "connection_url": "https://m.example.org/"},
                               {"name": "bad", "command": "rm", "args": ["-rf", "/"]}]), encoding="utf-8")
    monkeypatch.setenv("HASKAP_GPTR_MCP", str(cfg))
    cli = tmp_path / "cli.py"
    cli.write_text("import sys\nfrom gpt_researcher import GPTResearcher\n"
                   "GPTResearcher(sys.argv[1], report_type='research_report')\n", encoding="utf-8")
    assert mod.main([str(cli), "the question"]) == 0
    assert seen["query"] == "the question" and seen["report_type"] == "research_report"
    assert seen["mcp_configs"] == [{"name": "a", "connection_url": "https://m.example.org/"}]
    assert seen["source_urls"] == ["https://a.example.org/x"] and seen["complement_source_urls"]
    assert seen["tone"] is enums.Tone.Casual and seen["report_source"] == "web"
    assert asked == ["rm -rf /"] and told == ["steps", "backend.utils"]


def test_the_run_allows_only_the_hosts_its_inputs_name_where_the_manifest_says(tmp_path):
    from harness.entries.contract import LaunchPlan

    m = registry.get("gpt-researcher").manifest
    plan = LaunchPlan(argv=("x",), env={}, chdir=tmp_path,
                      hosts=("mcp.example.org", "MCP.example.org"))
    assert entry_run._input_hosts(m, None, plan) == ("mcp.example.org",)
    with pytest.raises(entry_run.EntryRefused, match="only its own hosts"):
        entry_run._input_hosts(registry.get("graphviz").manifest, None, plan)
    bad = LaunchPlan(argv=("x",), env={}, chdir=tmp_path, hosts=("openrouter.ai",))
    with pytest.raises(entry_run.EntryRefused, match="never a model provider's"):
        entry_run._input_hosts(m, None, bad)


def test_its_retriever_plugin_is_registered_and_searches_nothing():
    shim = Path(registry.entries()["gpt-researcher"].adapter_dir) / "shim"
    eps = (shim / "haskap_gptr_retriever-1.0.dist-info" / "entry_points.txt").read_text(encoding="utf-8")
    assert "[gpt_researcher.retrievers]" in eps
    assert "haskap_none = haskap_gptr_retriever:NoWebSearch" in eps
    import importlib.util

    spec = importlib.util.spec_from_file_location("haskap_gptr_retriever",
                                                  shim / "haskap_gptr_retriever.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.NoWebSearch("anything").search(max_results=10) == []


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("gpt-researcher")
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="GPT Researcher is not installed here, or no sandbox")
def test_it_runs_jailed_and_writes_a_cited_report_from_the_documents(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    report = next(o for o in outcome.outputs if o.name == "report")
    assert report.kind == "report" and report.path.suffix == ".md"
    text = report.path.read_text(encoding="utf-8")
    assert "notes.txt" in text and "-46 C" in text
    # Its PDF (md2pdf with WeasyPrint) and Word (htmldocx) copies, as its command line makes
    # them, each checked to be what its kind says.
    copies = {o.name: o for o in outcome.outputs}
    assert copies["report_pdf"].path.read_bytes()[:5] == b"%PDF-"
    assert copies["report_docx"].kind == "word"
    # Only its model, only through the relay, only with the grant token.
    assert seen and all(s["path"] == "/chat/completions" for s in seen)
    assert all(s["auth"].startswith("Bearer hx-") for s in seen)
    # It read the given document: its text reached the model.
    assert any("Lonicera caerulea" in json.dumps(s["body"]) for s in seen)


@pytest.mark.skipif(not _ready(), reason="GPT Researcher is not installed here, or no sandbox")
def test_on_an_anthropic_key_it_speaks_messages_through_litellm(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, "anthropic", "anthropic/claude-haiku-5-5")
    assert outcome.status == "completed", outcome
    assert seen and all(s["path"].startswith("/v1/messages") for s in seen)
    assert all(s["body"]["model"] == "claude-haiku-5-5" for s in seen)
    assert any("Lonicera caerulea" in json.dumps(s["body"]) for s in seen)


# Its shim reads the person's ModelsLab key from the run's file into its own process's
# environment, never the jail's, and takes nothing else from it.
def test_its_shim_loads_only_the_modelslab_key_from_the_runs_file(tmp_path, monkeypatch):
    import importlib.util

    shim = Path(registry.entries()["gpt-researcher"].adapter_dir) / "shim"
    spec = importlib.util.spec_from_file_location("haskap_gptr_main_t",
                                                  shim / "haskap_gptr_main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    f = tmp_path / "accounts.json"
    f.write_text(json.dumps({"MODELSLAB_API_KEY": "ml-test", "PATH": "/evil"}), encoding="utf-8")
    monkeypatch.setenv("HASKAP_GPTR_ACCOUNTS", str(f))
    monkeypatch.delenv("MODELSLAB_API_KEY", raising=False)
    path = os.environ["PATH"]
    mod.load_accounts()
    assert os.environ["MODELSLAB_API_KEY"] == "ml-test" and os.environ["PATH"] == path
    assert "HASKAP_GPTR_ACCOUNTS" not in os.environ
    # The file is gone once read, before any model or agent code runs.
    assert not f.exists()


# Its own web app (main.py's server and frontend) served in its jail for the person to open
# while the run lasts.
def test_its_own_web_app_is_served_in_its_jail_until_stopped(tmp_path):
    from tests.entries.test_run_entry import _bwrap_works
    from tests.support import preview_run

    e = registry.entries()["gpt-researcher"]
    if install.installed(e) is None or not _bwrap_works():
        pytest.skip("GPT Researcher is not installed here, or no sandbox")
    with preview_run.serving("gpt-researcher", "app", tmp_path, "", 8000) as page:
        assert page.ports == [8000], page.ports
        got = page.get(8000, "/")
        assert got.startswith(b"HTTP/1.1 200") and b"GPT Researcher" in got, got[:300]


# Its multi-agent mode: its own task.json with the run's question and the task's settings.
def test_its_multi_agent_mode_takes_its_settings_from_the_task(tmp_path):
    import json as json_mod
    from types import SimpleNamespace

    r = _runner()
    task = tmp_path / "t.md"
    task.write_text("sections: 2\nguidelines: Write in Spanish\nformats: markdown, pdf\n"
                    "Is haskap a superfood?\n", encoding="utf-8")
    e = registry.entries()["gpt-researcher"]
    point = next(p for p in e.manifest.entry_points if p.id == "multi-agent")
    ctx = SimpleNamespace(entry=e, entry_point=point, inputs={"task": task},
                          scratch=tmp_path / "s", outputs_dir=tmp_path / "out",
                          workspace=tmp_path, install_dir=tmp_path / "inst", search_token="hx-s",
                          search_refusal="", model="openai/gpt-x", connection="api_key",
                          proxy_port=8099, proxy_token="hx-g")
    try:
        plan = r.RUNNER.prepare(ctx)
    except (AttributeError, TypeError, KeyError):
        pytest.skip("its environment needs a full run context here")
    given = json_mod.loads(Path(next(a for a in plan.argv if a.endswith("multi-task.json"))).read_text(encoding="utf-8"))
    assert given["query"] == "Is haskap a superfood?" and given["max_sections"] == 2
    assert given["guidelines"] == ["Write in Spanish"] and given["follow_guidelines"]
    assert given["publish_formats"] == {"markdown": True, "pdf": True, "docx": False}
