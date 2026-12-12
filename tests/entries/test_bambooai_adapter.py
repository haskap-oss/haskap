# tests/entries/test_bambooai_adapter.py
# Purpose: Runs the real, pinned BambooAI through its adapter in its own bubblewrap jail,
#   against a stand-in model reached only through the run's way out with the run's grant
#   token, scripted for its seats: the Analyst searches the web once (answered by the stand-in
#   of Haskap's search service and fetch, on the run's search grant), runs one cell in its
#   kernel, reports; the Figures seat draws one Plotly figure; the Rewriter rewrites. Its
#   replay reproduces the cited result, and the run writes its report, the figure as PNG and as
#   the Plotly figure, its reproduction script and its record. Also checks its manifest, its
#   upstream copy, its lockfile, its settings and its refusals.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where the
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

from harness.entries import broker, install, registry, search_service, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support import grant_probe

NOTE = ("###NOTE###\n- Question as understood: the mean of y\n- Best estimate so far: none yet\n"
        "- Held fixed: nothing yet\n- Open doubts: none\n- Plan: search, compute, report\n"
        "- Names: m\n- Standing instructions from the person: none\n")
SEARCH = "###STEP###\nI look up what y measures.\n" + NOTE + "###ACTION###\nSEARCH haskap yield units\n"
# The figure code its model writes also looks for the run's grant everywhere a program in the jail
# could (tests/support/grant_probe.py), into $HOME/grant-probe.txt.
# (Written out, not exec'd: its kernel runs no exec.)
PROBE = ("import contextlib as _c, io as _io, os as _os\n_b = _io.StringIO()\n"
         "with _c.redirect_stdout(_b):\n"
         + "".join("    " + ln + "\n" for ln in grant_probe.code().splitlines() if ln.strip())
         + "open(_os.path.join(_os.environ['HOME'], 'grant-probe.txt'), 'w').write(_b.getvalue())\n")
CELL = ("###STEP###\nI compute the mean of y.\n" + NOTE + "###ACTION###\n```python\n" +
        "m = float(df[\"y\"].mean())\nRESULT(\"mean of y over all rows\", m, m, m, \"kg\", \"none\")"
        "\nprint(m)\n```\n")
REPORT = ("###STEP###\nThe mean is computed; I report it.\n" + NOTE + "###ACTION###\nREPORT\n"
          "# The mean yield is 2.5 kg\n\n## Summary\nThe mean of y over the 4 rows is 2.5 kg "
          "[cell 1].\n")
FIGURE = ("```python\n" + PROBE + "import plotly.express as px\nfig = px.bar(df, x=\"x\", y=\"y\", "
          "title=\"Yield by plot\")\nfig.show()\n```\nCAPTION: Yield for each plot, as bars.\n")
REWRITE = "# The mean yield is 2.5 kg\n\nThe mean of y over the 4 rows is 2.5 kg."


# Returns: What the stand-in answers a seat's request (messages) as its ``n``-th Analyst turn.
def answer_for(messages: list, n: int) -> str:
    last = str(messages[-1].get("content") if messages else "")
    first = json.dumps(messages[:1])
    if "Then the text, and nothing else" in last:
        return REWRITE
    if "CAPTION" in last or "CAPTION" in first:
        return FIGURE
    return (SEARCH, CELL)[n] if n < 2 else REPORT


class Stand(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    analyst: ClassVar[int] = 0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        Stand.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                           "body": body})
        if self.path == search_service.PATH:
            doc = {"results": [{"title": "Haskap yields", "url": "https://example.org/yield",
                                "snippet": "Yield is in kg per plot."}], "left": 2}
        elif self.path == search_service.FETCH_PATH:
            doc = {"url": body.get("url"), "title": "Haskap yields",
                   "text": "Haskap yield is measured in kilograms (kg) per plot.", "left": 0}
        else:
            msgs = body.get("messages") or []
            analyst = "You are the analyst" in json.dumps(msgs[:1]) and not any(
                k in str(msgs[-1].get("content")) for k in ("CAPTION", "Then the text"))
            text = answer_for(msgs, Stand.analyst)
            Stand.analyst += analyst
            return self._chat(body, text)
        out = json.dumps(doc).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def _chat(self, body, text):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if body.get("stream"):
            base = {"id": "c", "object": "chat.completion.chunk", "created": 0,
                    "model": body.get("model", "m")}
            chunks = [{**base, "choices": [{"index": 0, "delta": {"role": "assistant",
                                                                  "content": text},
                                            "finish_reason": None}]},
                      {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                       "usage": usage}]
            out = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
            out += b"data: [DONE]\n\n"
            ctype = "text/event-stream"
        else:
            out = json.dumps({"id": "c", "object": "chat.completion", "created": 0,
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


class Checker:
    # The run's safety check: allows everything, and keeps what it was asked (the programs
    # the kernel-level exec check escalated to it). Its run_dir is where that check records
    # every program the jail started (execve-audit.jsonl).
    def __init__(self, run_dir=None):
        self.run_dir = run_dir
        self.asked: list = []

    async def check(self, action, **kw):
        self.asked.append(action)
        return risk_checker.Decision(True, "fine")


def test_its_manifest_upstream_copy_and_lockfile():
    e = registry.entries()["bambooai"]
    assert e.source_refusal() == ""
    m = e.manifest
    assert (m.upstream.tag, m.upstream.licence) == ("v2.7.4", "MIT")
    assert m.network.search == "haskap" and m.controls["search"] == "recorded"
    assert m.controls["risky_commands"] == "execve-audit"
    assert {o.kind for o in m.entry_points[0].outputs} == {"report", "image", "data"}
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection
    lock = (Path(e.adapter_dir) / "requirements.lock").read_text(encoding="utf-8")
    assert "plotly==5.24.1" in lock and "kaleido==0.2.1" in lock and "--hash=sha256:" in lock
    # Its whole declared environment: its web app, readers, integrations, every provider's
    # client, its "analysis" extra.
    for present in ("flask==", "gunicorn==", "google-genai==", "groq==", "newspaper3k==",
                    "pdfplumber==", "geopandas==", "yfinance=="):
        assert present in lock, present
    builds = (Path(e.adapter_dir) / "source-builds.txt").read_text(encoding="utf-8")
    assert all(f"{n}-" in builds for n in ("tinysegmenter", "feedfinder2", "jieba3k"))
    # Its own Anthropic client, pinned and hash-locked, for an Anthropic model on an API key.
    assert "anthropic==2.8.0" in lock


def test_its_settings_and_refusals(tmp_path):
    from types import SimpleNamespace

    from adapters.bambooai_adapter import runner

    assert runner.question_of("mode: deep\nWhy?") == ("Why?", "deep")
    assert runner.question_of("Why?") == ("Why?", "quick")
    cfg = runner.llm_config("claude-haiku-5-5")
    assert {s["details"]["provider"] for s in cfg["agent_configs"]} == {"openai"}
    assert {s["agent"] for s in cfg["agent_configs"]} >= {"Analyst", "Figures", "Rewriter"}
    e = registry.entries()["bambooai"]
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Mean of y?\n", encoding="utf-8")
    ctx = SimpleNamespace(entry=e, inputs={"task": task}, connection="api_key",
                          model="openai/gpt-x", workspace=tmp_path / "ws")
    with pytest.raises(ValueError, match="no data file"):
        runner.RUNNER.prepare(ctx)


# Its own Gemini search (search: gemini): its "Google Search Executor" seat on Gemini (its own
# google-genai client, intercepted to Haskap's Gemini route), the shim told to keep it.
def test_its_own_gemini_search_is_a_setting(tmp_path):
    from adapters.bambooai_adapter import runner
    from harness.entries.contract import RunContext

    got = runner.settings_of("search: gemini\nmode: deep\nWhy?")
    assert got == {"question": "Why?", "mode": "deep", "search": "gemini",
                   "prompts": ""}
    with pytest.raises(ValueError, match="haskap .* or gemini"):
        runner.settings_of("search: bing\nWhy?")
    cfg = runner.llm_config("gpt-x", "openai", gemini_search=True)
    seats = {s["agent"]: s["details"] for s in cfg["agent_configs"]}
    assert seats["Google Search Executor"]["provider"] == "gemini"
    assert seats["Google Search Executor"]["model"] == runner.GEMINI_SEARCH_MODEL
    assert seats["Analyst"]["provider"] == "openai"
    from harness.runtime import gemini

    assert gemini.price_of(runner.GEMINI_SEARCH_MODEL) is not None
    e = registry.entries()["bambooai"]
    m = e.manifest
    assert m.models.intercept == ("generativelanguage.googleapis.com",) and m.network.gemini
    ws, scratch = tmp_path / "ws", tmp_path / "scratch"
    ws.mkdir()
    (ws / "yield.csv").write_text("x,y\na,1\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("search: gemini\nWhat is new about haskap yields?\n", encoding="utf-8")
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
                     workspace=ws, outputs_dir=tmp_path / "out", scratch=scratch,
                     inputs={"task": task}, connection="api_key", model="openai/gpt-x",
                     proxy_port=8099, proxy_token="hx-grant-token")
    plan = runner.RUNNER.prepare(ctx)
    assert "--web" in plan.argv and "--gemini-search" in plan.argv
    assert plan.env["GEMINI_API_KEY"] == "hx-grant-token"
    written = json.loads((scratch / "LLM_CONFIG.json").read_text(encoding="utf-8"))
    assert any(s["details"]["provider"] == "gemini" for s in written["agent_configs"])


# An Anthropic model on an API key: every seat on its own Anthropic client, at the proxy with
# the grant token (its SDK reads ANTHROPIC_BASE_URL); on a plan, re-hosted, its OpenAI one.
def test_an_anthropic_model_on_a_key_uses_its_own_anthropic_client_at_the_proxy(tmp_path):
    from adapters.bambooai_adapter import runner
    from harness.entries.contract import RunContext

    e = registry.entries()["bambooai"]
    ws, scratch = tmp_path / "ws", tmp_path / "scratch"
    ws.mkdir()
    (ws / "yield.csv").write_text("x,y\na,1\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Mean of y?\n", encoding="utf-8")

    def plan(connection, model):
        return runner.RUNNER.prepare(RunContext(
            entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
            workspace=ws, outputs_dir=tmp_path / "out", scratch=scratch, inputs={"task": task},
            connection=connection, model=model, proxy_port=broker.PROXY_PORT,
            proxy_token="hx-grant"))

    p = plan("api_key", "anthropic/claude-haiku-4-5")
    cfg = json.loads((scratch / "LLM_CONFIG.json").read_text(encoding="utf-8"))
    assert {s["details"]["provider"] for s in cfg["agent_configs"]} == {"anthropic"}
    assert p.env["ANTHROPIC_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert p.env["ANTHROPIC_API_KEY"] == "hx-grant"
    # Its synthesis infographic is on: its own SVG renderer, no image model.
    assert p.env["SYNTHESIS_INFOGRAPHIC"] == "true"
    plan("claude_sub", "claude-code/claude-haiku-5-5")
    cfg = json.loads((scratch / "LLM_CONFIG.json").read_text(encoding="utf-8"))
    assert {s["details"]["provider"] for s in cfg["agent_configs"]} == {"openai"}


@pytest.mark.skipif(not install.installed(registry.entries()["bambooai"]),
                    reason="BambooAI is not installed here")
def test_its_installed_anthropic_client_reads_the_proxy_address():
    # The pinned client, in its own environment, aims at the address Haskap gives it.
    import subprocess

    inst = install.installed(registry.entries()["bambooai"])
    out = subprocess.run(
        [str(inst / "venv" / "bin" / "python"), "-I", "-c",
         ("import anthropic; c = anthropic.Client(api_key='hx-grant'); "
          "print(anthropic.__version__, c.base_url)")],
        capture_output=True, text=True, timeout=60, check=False,
        env={"ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["2.8.0", "http://127.0.0.1:9"]


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("bambooai")
    return (e is not None and install.installed(e) is not None and _bwrap_works()
            and (e.source_dir / "delve" / "kernel.py").is_file())


@pytest.mark.skipif(not _ready(), reason="BambooAI is not installed here, its kernel (delve/) is "
                                         "not in its upstream copy, or no sandbox")
def test_it_runs_jailed_searches_through_haskap_and_draws_its_figure(tmp_path, monkeypatch):
    from tests.entries.test_entry_search import FakeBackend

    monkeypatch.setattr(search_service, "backend_for", lambda state, route: (
        FakeBackend(search_service.counter_of(state)), ""))
    Stand.seen, Stand.analyst = [], 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Stand)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    task = tmp_path / "task.md"
    task.write_text("What is the mean yield y? Draw a bar chart of y by plot x.\n", encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    (data / "yield.csv").write_text("x,y\na,1\nb,2\nc,3\nd,4\n", encoding="utf-8")
    (tmp_path / "ws").mkdir()
    (tmp_path / "record").mkdir()
    checker = Checker(tmp_path / "record")
    try:
        outcome = entry_run.run_entry(
            "bambooai", "analyse", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "data": data}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert "reproduced the cited results" in outcome.detail
    out = tmp_path / "out"
    report = (out / "report.md").read_text(encoding="utf-8")
    assert report.startswith("# The mean yield is 2.5 kg") and "Yield for each plot" in report
    assert (out / "figures" / "figure-1.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert json.loads((out / "figures" / "figure-1.json").read_text(encoding="utf-8"))["data"]
    assert "m = float" in (out / "analysis.py").read_text(encoding="utf-8")
    # The Python its model wrote could not find the run's grant anywhere.
    assert grant_probe.found((tmp_path / "scratch" / "grant-probe.txt").read_text(encoding="utf-8")) == "none"
    record = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert record["searches"] == [{"query": "haskap yield units",
                                   "results": ["https://example.org/yield"]}]
    # Only through its way out, only with its grants: its model on the model grant, its
    # search and the page on the search grant.
    paths = [s["path"] for s in Stand.seen]
    assert search_service.PATH in paths and search_service.FETCH_PATH in paths
    assert all(s["auth"].startswith("Bearer hx-") for s in Stand.seen)
    model_calls = [s for s in Stand.seen if s["path"].endswith("/chat/completions")]
    assert len(model_calls) == 5          # 3 Analyst turns, the figure, the rewrite
    assert any("kilograms (kg) per plot" in json.dumps(s["body"]) for s in model_calls)
    # Every program the jail started went through the kernel-level exec check and is in its
    # record: the kernel's own Python worker (allowed by its rules), and kaleido's bundled
    # browser drawing the PNG (escalated to the run's safety check, which was asked).
    rows = [json.loads(ln) for ln in (tmp_path / "record" / "execve-audit.jsonl")
            .read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert rows and all(r.get("decision") == "allow" for r in rows), rows
    shown = [(str(r.get("via")), " ".join(r.get("argv") or [])) for r in rows]
    assert any(v == "classify" and " -u " in a and "/python" in a for v, a in shown), shown
    browser = [(v, a) for v, a in shown
               if a.split(" ", 1)[0].endswith(("kaleido/executable/kaleido", "bin/kaleido"))]
    assert browser and all(v == "service" for v, _ in browser), browser
    assert any("kaleido" in json.dumps(x, default=str) for x in checker.asked)


# Its infographic, drawn by its own renderer as SVG and queued as a synthesis image, is written
# to infographic.svg; none is written without one.
def test_its_infographic_is_written_as_svg(tmp_path):
    import base64
    import sys

    from adapters.bambooai_adapter import runner

    sys.path.insert(0, str(runner.HERE / "shim"))
    try:
        import haskap_bamboo_run as shim
    finally:
        sys.path.remove(str(runner.HERE / "shim"))
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    msgs = [{"type": "answer", "data": "x"},
            {"type": "synthesis_image", "data": base64.b64encode(svg).decode(),
             "mime_type": "image/svg+xml"}]
    assert shim.write_infographic(msgs, tmp_path) == "infographic.svg"
    assert (tmp_path / "infographic.svg").read_bytes() == svg
    assert shim.write_infographic([], tmp_path / "none") == ""
    outs = {o.name: o for o in registry.entries()["bambooai"].manifest.entry_points[0].outputs}
    assert outs["infographic"].glob == "infographic.svg"


# Its web app (the app entry point): `bambooai serve` on loopback, its kernel local, its
# working folder in the home Haskap keeps for it, every seat of every tier (and each user's
# copy already there, their other settings kept) on the run's model through the proxy.
def test_its_web_app_runs_on_the_runs_model_in_its_kept_home(tmp_path, monkeypatch):
    from adapters.bambooai_adapter import runner
    from harness.entries import homes
    from harness.entries.contract import RunContext

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    e = registry.entries()["bambooai"]
    point = next(p for p in e.manifest.entry_points if p.id == "app")
    assert e.manifest.sandbox.preview and e.manifest.sandbox.home
    home = tmp_path / "home" / "bambooai" / "bambooai"
    (home / "config" / "u1").mkdir(parents=True)
    (home / "config" / "u1" / "LLM_CONFIG.json").write_text(json.dumps({"agent_configs": [
        {"agent": "Analyst", "details": {"model": "gpt-old", "provider": "groq",
                                         "temperature": 0.4}}], "model_properties": {}}), encoding="utf-8")
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir()
    plan = runner.RUNNER.prepare(RunContext(
        entry=e, entry_point=point, install_dir=tmp_path / "inst", workspace=tmp_path / "ws",
        outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={},
        connection="openrouter", model="openrouter/qwen/qwen3-coder",
        proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))
    argv = list(plan.argv)
    i = argv.index("bambooai.cli")
    assert argv[i + 1] == "serve"
    assert argv[argv.index("--home") + 1] == str(home)
    assert argv[argv.index("--host") + 1] == "127.0.0.1" and "--no-browser" in argv
    assert argv[argv.index("--compute") + 1] == "local"
    assert home.parent in plan.rw
    assert plan.env["OPENAI_API_KEY"] == "hx-grant"
    template = json.loads((home / "LLM_CONFIG_template.json").read_text(encoding="utf-8"))
    seats = [s["details"] for k, v in template.items() if k.endswith("agent_configs") for s in v]
    assert seats and {(s["model"], s["provider"]) for s in seats} == {
        ("qwen/qwen3-coder", "openai")}
    assert "qwen/qwen3-coder" in template["model_properties"]
    own = json.loads((home / "config" / "u1" / "LLM_CONFIG.json").read_text(encoding="utf-8"))
    assert own["agent_configs"][0]["details"] == {"model": "qwen/qwen3-coder",
                                                   "provider": "openai", "temperature": 0.4}
    done = runner.RUNNER.interpret(RunContext(
        entry=e, entry_point=point, install_dir=tmp_path / "inst", workspace=tmp_path / "ws",
        outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={},
        connection="openrouter", model="openrouter/qwen/qwen3-coder",
        proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"), -15, {}, [])
    assert done.status == "completed"


# Its own options in a headless run: its other data files as its auxiliary datasets (three),
# the Library's documents attached to its thread, its custom prompts file from the working
# copy (prompts:), and the memory its web app builds, kept in its home and recalled here.
def test_its_auxiliary_datasets_documents_prompts_and_memory(tmp_path, monkeypatch):
    from adapters.bambooai_adapter import runner
    from harness.entries import homes
    from harness.entries.contract import RunContext

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    assert runner.settings_of("prompts: p.yaml\nmode: deep\nWhy?") == {
        "question": "Why?", "mode": "deep", "search": "haskap", "prompts": "p.yaml"}
    e = registry.entries()["bambooai"]
    ws, lib = tmp_path / "ws", tmp_path / "lib"
    ws.mkdir()
    lib.mkdir()
    for n in ("a.csv", "b.csv", "c.parquet", "d.json", "e.csv"):
        (ws / n).write_text("x,y\na,1\n", encoding="utf-8")
    (ws / "p.yaml").write_text("{}\n", encoding="utf-8")
    (lib / "notes.md").write_text("# Notes\n", encoding="utf-8")
    (lib / "photo.png").write_bytes(b"\x89PNG")
    task = tmp_path / "task.md"

    def plan(text):
        task.write_text(text, encoding="utf-8")
        return runner.RUNNER.prepare(RunContext(
            entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
            workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "library": lib}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", proxy_port=broker.PROXY_PORT,
            proxy_token="hx-grant"))

    argv = list(plan("prompts: p.yaml\nMean of y?").argv)
    assert argv[argv.index("--data") + 1] == str(ws / "a.csv")
    aux = [argv[i + 1] for i, a in enumerate(argv) if a == "--auxiliary"]
    assert aux == [str(ws / n) for n in ("b.csv", "c.parquet", "d.json")]
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--document"] == [
        str(lib / "notes.md")]
    assert argv[argv.index("--prompts") + 1] == str(ws / "p.yaml")
    memory = Path(argv[argv.index("--memory") + 1])
    assert memory == tmp_path / "home" / "bambooai" / "bambooai" / "memory" / "local" / \
        "memory_pack.yaml"
    with pytest.raises(ValueError, match="not a file of the working copy"):
        plan("prompts: ../task.md\nMean of y?")
