# tests/entries/test_bambooai_adapter.py
# Purpose: Runs the real, pinned BambooAI through its adapter in its own bubblewrap jail,
#   against a stand-in model reached only through the run's way out with the run's grant
#   token, scripted for its seats: the Analyst searches the web once (answered by the stand-in
#   of Haskap's search service and fetch, on the run's search grant), runs one cell in its
#   kernel, reports; the Figures seat draws one Plotly figure; the Rewriter rewrites. Its
#   replay reproduces the cited result, and the run writes its report, the figure as PNG and as
#   the Plotly figure, its reproduction script and its record. Also checks its manifest, its
#   upstream copy, its lockfile, its settings and its refusals; and that its web app, in its
#   jail, loads data from Intervals.icu, Endura and SweatStack (stand-ins of them).
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot start a
#   sandbox.

from __future__ import annotations

import base64
import datetime
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, search_service, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support import grant_probe, https_stand_in
from tests.support.sources import assert_source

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
    assert_source(e)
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
        [str(install.venv_python(inst / "venv")), "-I", "-c",
         ("import anthropic; c = anthropic.Client(api_key='hx-grant'); "
          "print(anthropic.__version__, c.base_url)")],
        capture_output=True, text=True, timeout=60, check=False,
        env={"ANTHROPIC_BASE_URL": "http://127.0.0.1:9",
             **({"SystemRoot": os.environ.get("SystemRoot", "")} if sys.platform == "win32"
                else {"PATH": "/usr/bin:/bin"})})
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
    assert rows and all(r.get("decision") in ("allow", "changed-allow") for r in rows), rows
    # (Its paths with forward slashes and without Windows' .exe, to compare on every platform.)
    shown = [(str(r.get("via")), " ".join(r.get("argv") or []).replace("\\", "/")
              .replace(".exe", "")) for r in rows]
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
    home = tmp_path / "home" / "bambooai" / "by-project" / "one-1" / "bambooai"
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
        proxy_port=broker.PROXY_PORT, proxy_token="hx-grant", project="one-1"))
    argv = list(plan.argv)
    # The launch targets the shim (haskap_bamboo_app), started by Haskap's grant guard
    # (GRANT_RUN), not `bambooai serve` directly: the shim starts the executor as a grant-free
    # confined child and runs the web app in its own (grant-holding) process.
    assert argv[1].endswith("grant_run.py") and argv[2] == "haskap_bamboo_app"
    assert argv[argv.index("--home") + 1] == str(home)
    assert argv[argv.index("--app-port") + 1] == str(runner.APP_PORT) == "8080"
    assert Path(argv[argv.index("--source") + 1]).parts[-2:] == ("containers", "executor")
    assert argv[argv.index("--exec-dir") + 1] == str(tmp_path / "scratch" / "executor")
    # The executor's port is internal plumbing, kept out of the person's preview; the web app's
    # port (not 5000) is what is previewed.
    assert plan.preview_exclude == (runner.EXECUTOR_PORT,) and runner.EXECUTOR_PORT == 5000
    assert runner.HERE / "shim" in plan.ro
    assert home in plan.rw and not [p for p in plan.rw if home.is_relative_to(p) and p != home]
    assert plan.env["OPENAI_API_KEY"] == "hx-grant"
    # The data sources whose keys the person saves in the app are within its reach, through the
    # run's one way out, which the jail has no route around.
    assert plan.hosts == runner.DATA_HOSTS == ("intervals.icu", "team-hub.co.uk")
    assert e.manifest.network.input_hosts and e.manifest.network.hosts == ()
    assert plan.env["HTTPS_PROXY"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert "127.0.0.1" in plan.env["NO_PROXY"]
    # The runner's launch carries no local-kernel assumption any more; the shim sets api mode.
    assert "--compute" not in argv and "BAMBOO_COMPUTE" not in plan.env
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


# Its web app's SweatStack data source, only once the person has connected their own SweatStack
# OAuth application: its client id and secret turn the integration on and sign them in at
# app.sweatstack.no. Without the account the keys are not in the run and no way out reaches
# SweatStack, so the web app still runs (the data source stays off).
def test_the_sweatstack_account_is_wired_into_the_web_app_when_connected(tmp_path, monkeypatch):
    from adapters.bambooai_adapter import runner
    from harness.entries import accounts, homes, way_out
    from harness.entries.contract import RunContext

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(accounts, "config_dir", lambda: tmp_path / "config")
    e = registry.entries()["bambooai"]
    point = next(p for p in e.manifest.entry_points if p.id == "app")
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir()

    def _plan():
        return runner.RUNNER.prepare(RunContext(
            entry=e, entry_point=point, install_dir=tmp_path / "inst",
            workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={}, connection="openrouter", model="openrouter/qwen/qwen3-coder",
            proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))

    # Without the account: the integration's keys are not in the run, and no way out to it.
    plan = _plan()
    assert "SWEATSTACK_CLIENT_ID" not in plan.env and "SWEATSTACK_CLIENT_SECRET" not in plan.env
    assert plan.host_patterns == ()

    # Connected: its OAuth application is given to the web app, and its host is reachable for
    # that run alone, by the pattern the account declares (way_out.ACCOUNT_PATTERNS).
    accounts.save("sweatstack", {"SWEATSTACK_CLIENT_ID": "ss-standin-id",
                                 "SWEATSTACK_CLIENT_SECRET": "ss-standin-secret"})
    plan = _plan()
    assert plan.env["SWEATSTACK_CLIENT_ID"] == "ss-standin-id"
    assert plan.env["SWEATSTACK_CLIENT_SECRET"] == "ss-standin-secret"
    assert plan.host_patterns == runner.SWEATSTACK_HOSTS == way_out.ACCOUNT_PATTERNS["sweatstack"]


# The app entry point's shim runs BambooAI's executor service as a grant-free child: the
# environment it builds for the executor holds no grant token and no model or integration
# secret (the executor calls no model; its integrations are handed each request's token in the
# HTTP body), only the writable scratch folders and the path to its own source.
def test_the_app_shims_executor_env_holds_no_grant_or_secret(tmp_path, monkeypatch):
    import re
    import sys

    from adapters.bambooai_adapter import runner

    sys.path.insert(0, str(runner.HERE / "shim"))
    try:
        import haskap_bamboo_app as shim
    finally:
        sys.path.remove(str(runner.HERE / "shim"))
    source = tmp_path / "src"
    source.mkdir()
    venv_python = tmp_path / "venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    monkeypatch.setenv("OPENAI_API_KEY", "hx-" + "a" * 32)
    monkeypatch.setenv("SWEATSTACK_CLIENT_SECRET", "ss-standin-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    env = shim.executor_env(source, venv_python, tmp_path / "exec")
    # Its downloads take the run's one way out.
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:1"
    grant = re.compile(r"hx-[A-Za-z0-9_-]{32}")
    assert not any(grant.search(str(v)) for v in env.values())
    for secret in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_BASE_URL",
                   "ANTHROPIC_BASE_URL", "GEMINI_API_KEY", "SWEATSTACK_CLIENT_ID",
                   "SWEATSTACK_CLIENT_SECRET", "HASKAP_CLIENT_ONLY", "HASKAP_SEARCH_TOKEN"):
        assert secret not in env, secret
    assert str(source) in env["PYTHONPATH"] and env["MPLBACKEND"] == "Agg"
    assert shim.EXECUTOR_BASE_URL == "http://127.0.0.1:5000" and shim.EXECUTOR_PORT == 5000


# The driver for the live smoke test: inside a jail, it mimics GRANT_RUN (the grant held in
# this process under HASKAP_CLIENT_ONLY, the guard installed) and then has the shim start the
# executor as a child, so the executor is confined and grant-free exactly as in a real run. It
# answers /health, runs a tiny analysis through /execute, and looks for the grant everywhere a
# program in the jail could (tests/support/grant_probe), reporting what it found.
_APP_DRIVER = r'''
import json, os, sys
from pathlib import Path

cfg = json.load(open(sys.argv[1]))
token = cfg["token"]
os.environ["OPENAI_API_KEY"] = token
os.environ["HASKAP_CLIENT_ONLY"] = "OPENAI_API_KEY"
os.environ["HASKAP_SHARED"] = cfg["injail"]
sys.path.insert(0, cfg["injail"])
sys.path.insert(0, cfg["shim"])
import grant_guard
installed = grant_guard.install()
import haskap_bamboo_app as shim

source, venv_python, exec_dir = Path(cfg["source"]), Path(cfg["venv_python"]), Path(cfg["exec_dir"])
env = shim.executor_env(source, venv_python, exec_dir)
result = {"install": installed, "env_has_token": any(token in str(v) for v in env.values()),
          "health": 0, "results": "", "error": None}
import urllib.request
proc = shim.start_executor(source, venv_python, exec_dir)
try:
    if shim.wait_healthy(proc):
        result["health"] = 200
        req = urllib.request.Request(shim.EXECUTOR_BASE_URL + "/execute",
                                     data=json.dumps(cfg["body"]).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as r:
            result["exec_status"] = r.status
            out = json.loads(r.read())
            result["results"] = out.get("results") or ""
            result["error"] = out.get("error")
finally:
    shim.stop_executor(proc)
sys.stdout.write("RESULT_JSON=" + json.dumps(result) + "\n")
sys.stdout.flush()
'''


def _app_ready() -> bool:
    import subprocess
    import sys

    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("bambooai")
    if e is None or install.installed(e) is None or not _bwrap_works():
        return False
    injail = Path(e.adapter_dir).parent / "_shared" / "injail"
    sys.path.insert(0, str(injail))
    try:
        import confine
    finally:
        sys.path.remove(str(injail))
    if confine.abi() < 2:
        return False
    inst = install.installed(e)
    src = e.source_dir / "containers" / "executor" / "code_executor_api.py"
    venv_py = inst / "venv" / "bin" / "python"
    if not (src.is_file() and venv_py.is_file()):
        return False
    r = subprocess.run([str(venv_py), "-c", "import fitparse"], check=False,
                       capture_output=True, timeout=60)
    return r.returncode == 0


# The live proof: the app entry point's executor starts in the jail, answers /health, runs a
# real analysis through /execute, and does so confined and grant-free — it holds no grant token
# in its environment and cannot reach the grant the (guarded) parent process holds.
@pytest.mark.skipif(not _app_ready(), reason="BambooAI is not installed here, its executor "
                    "source or fitparse is missing, no sandbox, or no Landlock")
def test_the_app_executor_runs_confined_and_grant_free(tmp_path):
    import subprocess

    from tests.support import grant_probe

    e = registry.entries()["bambooai"]
    inst = install.installed(e)
    adapter = Path(e.adapter_dir)
    exec_dir = tmp_path / "exec"
    for d in (exec_dir, exec_dir / "plots", exec_dir / "gen"):
        d.mkdir(parents=True)
    token = "hx-bamboograntprobe0123456789abcdef"
    patch = "import pandas as pd\ndf = pd.DataFrame({'y': [1, 2, 3, 4]})\n"
    code = "res = int(df['y'].sum())\nprint('SUM=%d' % res)\n" + grant_probe.code(token)
    cfg = {"token": token, "injail": str(adapter.parent / "_shared" / "injail"),
           "shim": str(adapter / "shim"), "source": str(e.source_dir / "containers" / "executor"),
           "venv_python": str(inst / "venv" / "bin" / "python"), "exec_dir": str(exec_dir),
           "body": {"code": code, "df_id": None, "patch_code": patch,
                    "plots_dir": str(exec_dir / "plots"), "plot_format": "json",
                    "generated_datasets_path": str(exec_dir / "gen")}}
    (tmp_path / "cfg.json").write_text(json.dumps(cfg))
    (tmp_path / "driver.py").write_text(_APP_DRIVER)
    bw = shutil.which("bwrap")
    run = subprocess.run(
        [bw, "--ro-bind", "/", "/", "--bind", str(exec_dir), str(exec_dir), "--unshare-net",
         "--unshare-pid", "--dev", "/dev", "--proc", "/proc", "python3",
         str(tmp_path / "driver.py"), str(tmp_path / "cfg.json")],
        check=False, capture_output=True, text=True, timeout=240)
    line = next((ln for ln in run.stdout.splitlines() if ln.startswith("RESULT_JSON=")), None)
    assert line, (run.stdout[-3000:], run.stderr[-3000:])
    result = json.loads(line[len("RESULT_JSON="):])
    # (i) the executor answered health; (ii) the analysis ran through /execute (not 409/500).
    assert result["health"] == 200, result
    assert result.get("exec_status") == 200 and not result["error"], result
    assert "SUM=10" in result["results"], result
    # (iii) CRITICAL: the executor holds no grant token in its environment, and the probe it ran
    # could not reach the grant the parent process holds anywhere in the jail: confined, grant-free.
    assert result["env_has_token"] is False, result
    assert grant_probe.found(result["results"]) == "none", result["results"]
    # The grant guard armed Landlock confinement for the executor child.
    assert result["install"]["landlock"] >= 2, result["install"]


# Intervals.icu, Endura and SweatStack as BambooAI asks them, with one athlete's data each.
class ScriptedSources(BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, str, str]]] = []
    parquet: ClassVar[bytes] = b""

    def _answer(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size:
            self.rfile.read(size)
        host, path = self.headers.get("Host", "").split(":")[0], self.path.split("?")[0]
        ScriptedSources.seen.append((host, path, self.headers.get("Authorization", "")))
        token = {"access_token": _unexpiring(), "refresh_token": "r", "expires_in": 3600}
        ann = {"id": "ann0000000000001", "first_name": "Ann", "last_name": "A",
               "scopes": ["data:read"], "display_name": "Ann A"}
        out = {
            ("intervals.icu", "/api/v1/athlete/0"): {"id": "i42", "name": "Ann A"},
            ("intervals.icu", "/api/v1/athlete/0/activities"): [{
                "id": "i9", "file_type": "fit", "type": "Ride", "name": "Hills",
                "start_date_local": f"{DAY}T08:00:00"}],
            ("intervals.icu", "/api/v1/activity/i9/fit-file"): _ride(),
            ("intervals.icu", "/api/v1/athlete/0/wellness"): [
                {"id": DAY.isoformat(), "restingHR": 47, "weight": 61.5}],
            ("team-hub.co.uk", "/endura_api/getraces"): [{"raceid": 7, "title": "Pursuit"}],
            ("team-hub.co.uk", "/endura_api/getracedata"): {
                "race_title": "Pursuit", "race_date": DAY.isoformat(),
                "primary_data": [{"euid": 1, "timestamp": 1, "power": 301},
                                 {"euid": 1, "timestamp": 2, "power": 305}],
                "profile_data": [{"euid": 1, "ftp": 290}]},
            ("app.sweatstack.no", "/api/v1/oauth/token"): token,
            ("app.sweatstack.no", "/api/v1/oauth/delegated-token"): token,
            ("app.sweatstack.no", "/api/v1/oauth/principal-token"): token,
            ("app.sweatstack.no", "/api/v1/users/"): [ann],
            ("app.sweatstack.no", "/api/v1/oauth/userinfo"): {
                "sub": ann["id"], "name": "Ann A", "registered_at": "2026-01-01T00:00:00Z"},
            ("app.sweatstack.no", "/api/v1/activities/longitudinal-data"): ScriptedSources.parquet,
        }.get((host, path))
        data = out if isinstance(out, bytes) else json.dumps(out).encode()
        self.send_response(404 if out is None else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _answer

    def log_message(self, *a):
        pass


DAY = datetime.date.today() - datetime.timedelta(days=2)


# Returns: A bike computer's recording of three seconds of riding, as a FIT file: its header, the
#   layout of its records (time, heart rate, power), the records, and its checksums.
def _ride() -> bytes:
    def crc(data: bytes) -> bytes:
        value = 0
        for byte in data:
            value ^= byte
            for _ in range(8):
                value = (value >> 1) ^ 0xA001 if value & 1 else value >> 1
        return struct.pack("<H", value)

    start = int((datetime.datetime.combine(DAY, datetime.time(8))
                 - datetime.datetime(1989, 12, 31)).total_seconds())
    body = struct.pack("<BBBHB", 0x40, 0, 0, 20, 3) + bytes(
        (253, 4, 0x86, 3, 1, 0x02, 7, 2, 0x84))
    for i, watts in enumerate((250, 260, 270)):
        body += struct.pack("<BIBH", 0, start + i, 140 + i, watts)
    head = struct.pack("<BBHI4s", 14, 0x10, 2100, len(body), b".FIT")
    whole = head + crc(head) + body
    return whole + crc(whole)


# Returns: A SweatStack access token as its client reads one: a JWT that has not expired.
def _unexpiring() -> str:
    def part(d: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part({'exp': int(time.time()) + 86400, 'sub': 'ann'})}.x"


# In its real jail, its web app loads a person's data from each of its three sources as they
# would: a key saved in its Settings (Intervals.icu, Endura), a sign-in with the connected
# account (SweatStack). The app and the executor that downloads the data reach those services
# through the run's one way out, and nothing is refused there.
@pytest.mark.skipif(not _app_ready() or not https_stand_in.AVAILABLE,
                    reason="BambooAI is not installed here, no sandbox, no Landlock or no openssl")
def test_the_web_app_loads_data_from_each_of_its_sources(tmp_path, monkeypatch):
    import subprocess

    from adapters.bambooai_adapter import runner
    from harness.entries import accounts, homes
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(accounts, "config_dir", lambda: tmp_path / "config")
    accounts.save("sweatstack", {"SWEATSTACK_CLIENT_ID": "ss-standin-id",
                                 "SWEATSTACK_CLIENT_SECRET": "ss-standin-secret"})
    made = tmp_path / "data.parquet"
    subprocess.run(
        [str(install.installed(registry.entries()["bambooai"]) / "venv" / "bin" / "python"), "-c",
         ("import pandas as pd, sys\n"
         "t = pd.date_range(sys.argv[2], periods=3, freq='s', tz='UTC', name='timestamp')\n"
         "pd.DataFrame({'activity_id': 'a1', 'sport': 'cycling', 'power': [200, 210, 220],\n"
         "              'speed': [9.0, 9.1, 9.2], 'duration': pd.to_timedelta([1, 1, 1], 's')},\n"
         "             index=t).to_parquet(sys.argv[1])"), str(made), DAY.isoformat()],
        check=True, timeout=120)
    ScriptedSources.seen, ScriptedSources.parquet = [], made.read_bytes()
    events: list[dict] = []
    cookie = ""

    # Returns: (status, JSON answer) of the web app's ``path``, in one session as a browser's.
    def ask(page, path: str, body: dict | None = None) -> tuple[int, dict]:
        nonlocal cookie
        raw = page.get(runner.APP_PORT, path, body, cookie)
        head, _, text = raw.partition(b"\r\n\r\n")
        for m in re.finditer(rb"(?im)^set-cookie: ([^;\r]+)", head):
            cookie = m.group(1).decode()
        return int(head.split()[1]), json.loads(text) if text.startswith((b"{", b"[")) else {}

    window = {"start_date": (DAY - datetime.timedelta(days=1)).isoformat(),
              "end_date": DAY.isoformat()}
    with https_stand_in.serving(monkeypatch, tmp_path / "sources",
                                (*runner.DATA_HOSTS, *runner.SWEATSTACK_HOSTS), ScriptedSources), \
            preview_run.serving("bambooai", "app", tmp_path, "", runner.APP_PORT,
                                on_event=events.append) as page:
        assert runner.APP_PORT in page.ports and runner.EXECUTOR_PORT not in page.ports
        # As its page does when it opens.
        assert ask(page, "/api/user/initialize", {})[0] == 200
        # Intervals.icu: the key names its athlete; the ride's file is downloaded and read, and
        # the wellness log with it.
        status, got = ask(page, "/intervals/store_api_key", {"api_key": "iv-key"})
        assert status == 200 and got["athlete"] == {"id": "i42", "name": "Ann A"}, got
        status, got = ask(page, "/intervals/load_data",
                          {**window, "metrics": [], "aux_datasets": ["wellness"]})
        assert status == 202, got
        job, deadline = got["job_id"], time.monotonic() + 60
        while got.get("status") not in ("completed", "error") and time.monotonic() < deadline:
            time.sleep(0.5)
            status, got = ask(page, f"/intervals/job/{job}")
        assert got["status"] == "completed", got
        assert got["result"]["shape"][0] == 3 and "power" in got["result"]["columns"], got
        assert any("wellness" in f for f in got["result"]["aux_datasets"]), got
        # Endura: its races, then one race's data.
        assert ask(page, "/endura/store_api_key", {"api_key": "en-key"})[0] == 200
        status, got = ask(page, "/endura/get_races")
        assert status == 200 and got["races"][0]["title"] == "Pursuit", got
        status, got = ask(page, "/endura/load_data", {"race_id": 7})
        assert status == 200, got
        # SweatStack: signed in by its own callback, then the athlete's rides.
        assert ask(page, "/sweatstack/oauth-callback?code=abc")[0] == 302
        status, got = ask(page, "/sweatstack/get_users")
        assert status == 200 and got["users"][0]["name"] == "Ann A", got
        status, got = ask(page, "/sweatstack/load_data", {
            **window, "sports": ["cycling"], "metrics": ["power", "speed"],
            "users": ["ann0000000000001"]})
        assert status == 200, got
    downloaded = {(h, p) for h, p, _ in ScriptedSources.seen}
    assert {("intervals.icu", "/api/v1/activity/i9/fit-file"),
            ("intervals.icu", "/api/v1/athlete/0/wellness"),
            ("team-hub.co.uk", "/endura_api/getracedata"),
            ("app.sweatstack.no", "/api/v1/activities/longitudinal-data")} <= downloaded
    # (Google's client also looks for a cloud machine's metadata service, refused as ever.)
    refused = [x["reason"] for x in events if x.get("control") == "gate_refused"]
    assert all(x.startswith("169.254.169.254:") for x in refused), refused
    assert page.outcome.status in ("completed", "stopped"), page.outcome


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
            proxy_token="hx-grant", project="one-1"))

    argv = list(plan("prompts: p.yaml\nMean of y?").argv)
    assert argv[argv.index("--data") + 1] == str(ws / "a.csv")
    aux = [argv[i + 1] for i, a in enumerate(argv) if a == "--auxiliary"]
    assert aux == [str(ws / n) for n in ("b.csv", "c.parquet", "d.json")]
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--document"] == [
        str(lib / "notes.md")]
    assert argv[argv.index("--prompts") + 1] == str(ws / "p.yaml")
    memory = Path(argv[argv.index("--memory") + 1])
    assert memory == tmp_path / "home" / "bambooai" / "by-project" / "one-1" / "bambooai" / "memory" / "local" / \
        "memory_pack.yaml" and memory.parent.is_dir()
    with pytest.raises(ValueError, match="not a file of the working copy"):
        plan("prompts: ../task.md\nMean of y?")


# A picture whose Chromium never answers has it ended, also one that starts only after that time, and is
# asked for once more; the second time it is an error like any other, never a wait without end; and that
# Chromium is not started in one process, as BambooAI would have it: there its page could ask for a place
# to draw on for ever. (Kaleido's process as it is: a shell script that starts the program that answers.)
@pytest.mark.skipif(sys.platform == "win32", reason="its stand-in is a shell script")
def test_a_picture_that_never_comes_does_not_hold_the_run(tmp_path):
    shim = registry.get("bambooai").adapter_dir / "shim"
    base = tmp_path / "kaleido" / "scopes" / "base.py"
    base.parent.mkdir(parents=True)
    (tmp_path / "kaleido" / "__init__.py").write_text("")
    (base.parent / "__init__.py").write_text("")
    base.write_text(
        "import subprocess\nimport time\n\n\nclass BaseScope:\n    _proc = None\n\n"
        "    def _build_proc_args(self):\n        return ['kaleido', '--no-sandbox', '--single-process']\n\n"
        "    def _perform_transform(self, data, **kw):\n"
        "        does = data.pop(0)\n        time.sleep(1.5 * does.startswith('late'))\n"
        "        self._proc = subprocess.Popen(['/bin/sh', '-c', does.removeprefix('late ') + '; true'],\n"
        "                                      stdout=subprocess.PIPE)\n"
        "        got = self._proc.stdout.readline()\n        if not got:\n"
        "            raise ValueError('Transform failed')\n        return got\n")
    program = (f"import sys; sys.path[:0] = [{str(tmp_path)!r}, {str(shim)!r}]\n"
               "import haskap_bamboo_export as e\nfrom kaleido.scopes.base import BaseScope\n"
               "e.limit_exports((1, 2))\nask = BaseScope()._perform_transform\n"
               "print(ask(['sleep 60', 'echo drawn']))\n"
               "print(ask(['late sleep 60', 'echo drawn']))\nprint(BaseScope()._build_proc_args())\n"
               "for wants in (['sleep 60', 'sleep 60'], ['false', 'echo drawn']):\n"
               "    try:\n        print(ask(wants))\n    except ValueError as x:\n        print(x)\n")
    got = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=50,
                         check=False)
    assert got.stdout.splitlines() == ["b'drawn\\n'", "b'drawn\\n'", "['kaleido', '--no-sandbox']",
                                       "its picture was not drawn within 2 seconds", "Transform failed"], got.stderr


# A picture that could not be drawn is told to the person, with where its figure is kept.
def test_a_picture_that_was_not_drawn_is_told(tmp_path):
    from adapters.bambooai_adapter import runner
    from harness.entries.contract import RunContext

    e = registry.get("bambooai")
    point = next(p for p in e.manifest.entry_points if p.id == "analyse")
    ctx = RunContext(entry=e, entry_point=point, install_dir=tmp_path / "inst", workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={}, connection="api_key",
                     model="openai/gpt-4.1-mini", proxy_port=broker.PROXY_PORT, proxy_token="hx-grant")
    (tmp_path / "out").mkdir()

    def detail(*figures: str) -> str:
        (tmp_path / "out" / "run.json").write_text(json.dumps({"replay": "reproduced", "figures": figures}), encoding="utf-8")
        return runner.RUNNER.interpret(ctx, 0, {}, []).detail

    one = "BambooAI answered in its report, with 1 figure(s); its replay reproduced the cited results."
    assert detail("figure-1.json", "figure-1.png") == one
    assert detail("figure-1.json", "figure-1.png", "figure-2.json") == one + (
        " 1 picture could not be drawn; its figure is kept as Plotly data (figures/figure-2.json).")
    assert detail("figure-1.json", "figure-2.json").endswith(
        " 2 pictures could not be drawn; their figures are kept as Plotly data (figures/figure-1.json, figures/figure-2.json).")
