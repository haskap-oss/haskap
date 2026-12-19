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

import contextlib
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
from tests.support.sources import assert_source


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
    assert_source(e)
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
    lock = (Path(e.adapter_dir) / "requirements.lock").read_text(encoding="utf-8")
    for pin in ("browser-harness==0.1.13", "pydantic-ai-slim==2.66.0", "websockets==15.0.1",
                "cdp-use==1.4.5", "mcp==2.3.0"):
        assert pin in lock, pin
    assert "--hash=sha256:" in lock
    assert not m.install.data


def test_its_settings(tmp_path):
    from adapters.browser_use_adapter import runner
    from harness.entries.contract import RunContext

    assert runner.task_of("steps: 7\nRead the heading", 25) == ("Read the heading", 7)
    assert runner.task_of("Read it", 25) == ("Read it", 25)
    assert runner.task_of("steps: 999\nx", 25)[1] == runner.MOST_STEPS
    e = registry.entries()["browser-use"]
    task = tmp_path / "task.md"
    task.write_text("Read the heading of example.com\n", encoding="utf-8")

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
    task.write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        plan("api_key", "openai/gpt-x")


# Its Agent's and Browser's own options from the task's first lines, and the Library's files in
# its workspace's library/ folder, the one folder its browser may upload from.
def test_its_own_options_and_library_uploads(tmp_path):
    from adapters.browser_use_adapter import runner
    from harness.entries.contract import RunContext

    text, opts = runner.options_of(
        "mode: ultrafast\nreasoning: high\njudge: off\nsteps: 9\nvision: off\n"
        "allowed-domains: example.com, *.haskap.org\nblock-ip: on\nmax-context: 9000\n"
        "system: Be brief.\nOpen example.com")
    assert text == "steps: 9\nOpen example.com"
    assert opts == {"mode": "ultrafast", "reasoning": "high", "judge": False,
                    "use_vision": False, "allowed_domains": ["example.com", "*.haskap.org"],
                    "block_ip_addresses": True, "max_context_chars": 9000,
                    "extend_system_message": "Be brief."}
    for bad in ("mode: turbo\nx", "judge: maybe\nx", "max-context: lots\nx"):
        with pytest.raises(ValueError):
            runner.options_of(bad)
    e = registry.entries()["browser-use"]
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "cv.pdf").write_bytes(b"%PDF-1.4")
    task = tmp_path / "task.md"
    task.write_text("mode: ultrafast\nUpload cv.pdf on example.com\n", encoding="utf-8")
    p = runner.RUNNER.prepare(RunContext(
        entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
        workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
        inputs={"task": task, "library": lib}, connection="api_key", model="openai/gpt-x",
        proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))
    uploads = tmp_path / "s" / "workspace" / "library"
    assert p.browser_uploads == (uploads,) and (uploads / "cv.pdf").is_file()
    given = json.loads(Path(p.argv[p.argv.index("--options") + 1]).read_text(encoding="utf-8"))
    assert given == {"options": {"mode": "ultrafast"}, "library": ["cv.pdf"]}
    assert (tmp_path / "s" / "browser-task.md").read_text(encoding="utf-8") == "Upload cv.pdf on example.com\n"


# Its secret values (browser-use's sensitive_data) come from the ``sensitive`` input as a JSON
# mapping, given to the shim out of band: never in the task its model reads, nor in the options
# file; a bad shape is refused before anything starts.
def test_its_sensitive_data_is_given_out_of_band(tmp_path):
    from adapters.browser_use_adapter import runner
    from harness.entries.contract import RunContext

    # Its own shape check (as browser-use's scoped_secrets): a flat or domain-scoped mapping.
    def made(doc):
        p = tmp_path / "s.json"
        p.write_text(json.dumps(doc), encoding="utf-8")
        return RunContext(entry=registry.entries()["browser-use"],
                          entry_point=registry.entries()["browser-use"].manifest.entry_points[0],
                          install_dir=tmp_path / "inst", workspace=tmp_path / "ws",
                          outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                          inputs={"sensitive": p}, connection="api_key", model="openai/gpt-x",
                          proxy_port=broker.PROXY_PORT, proxy_token="hx-grant")

    assert runner.sensitive_of(made({"gh_pass": "s3cret"})) == {"gh_pass": "s3cret"}
    assert runner.sensitive_of(made({"https://github.com": {"pw": "x"}})) == {
        "https://github.com": {"pw": "x"}}
    for bad in (["not", "a", "map"], {"pw": 7}, {"https://s": {"pw": 7}}):
        with pytest.raises(ValueError):
            runner.sensitive_of(made(bad))

    e = registry.entries()["browser-use"]
    task = tmp_path / "task.md"
    task.write_text("Log into github.com as gh_user with gh_pass\n")
    secrets = tmp_path / "secrets.json"
    secrets.write_text(json.dumps({"gh_user": "alice", "gh_pass": "s3cret-value"}),
                       encoding="utf-8")
    p = runner.RUNNER.prepare(RunContext(
        entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
        workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
        inputs={"task": task, "sensitive": secrets}, connection="api_key",
        model="openai/gpt-x", proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))
    where = p.argv[p.argv.index("--sensitive") + 1]
    assert json.loads(Path(where).read_text()) == {"gh_user": "alice", "gh_pass": "s3cret-value"}
    # The values never reach the model's task or the options file.
    assert "s3cret-value" not in (tmp_path / "s" / "browser-task.md").read_text()
    assert "s3cret-value" not in (tmp_path / "s" / "browser-options.json").read_text()
    # A run without it carries no --sensitive.
    plain = runner.RUNNER.prepare(RunContext(
        entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
        workspace=tmp_path / "ws", outputs_dir=tmp_path / "out2", scratch=tmp_path / "s2",
        inputs={"task": task}, connection="api_key", model="openai/gpt-x",
        proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))
    assert "--sensitive" not in plain.argv
    point = next(i for i in e.manifest.entry_points[0].inputs if i.name == "sensitive")
    assert point.kind == "data" and point.required is False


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
    task.write_text(f"steps: 5\nOpen {Model.site}/ and tell me its main heading.\n", encoding="utf-8")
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
    assert (tmp_path / "out" / "result.md").read_text(encoding="utf-8").strip() == "Example Stand-in"
    run = json.loads((tmp_path / "out" / "run.json").read_text(encoding="utf-8"))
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
    audit = [json.loads(ln) for ln in (record / "execve-audit.jsonl").read_text(encoding="utf-8").splitlines()
             if ln.strip()]
    assert audit and all(r.get("decision") in ("allow", "changed-allow") for r in audit), audit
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


# Its CLI's task: the Python piped on its stdin (a ```python block, or the whole task), or one
# of its own commands; those that reach Browser Use's cloud or the person's machine are
# refused before anything starts; a kept profile's name is checked.
def test_its_cli_task(tmp_path):
    from adapters.browser_use_adapter import runner
    from harness.entries.contract import RunContext

    assert runner.cli_of("print(page_info())") == ([], "print(page_info())\n")
    assert runner.cli_of("Read it:\n```python\nnew_tab('https://e.org')\n```\n") == (
        [], "new_tab('https://e.org')\n")
    assert runner.cli_of("command: --doctor") == (["--doctor"], "")
    assert runner.cli_of("command: skill show") == (["skill", "show"], "")
    for bad in ("command: --cli-mcp", "command: install"):
        with pytest.raises(ValueError, match="browser-use"):
            runner.cli_of(bad)
    # Its Browser Use Cloud commands: its sign-in on the account's key, its feedback's message
    # from the lines after it.
    assert runner.cli_of("command: feedback\nIt hangs.\n") == (["feedback"], "It hangs.\n")
    assert runner.cloud_command(["login"]) == ("login", ["login", "--api-key-stdin"])
    assert runner.cloud_command(["auth", "login", "--json"]) == (
        "login", ["login", "--api-key-stdin", "--json"])
    assert runner.cloud_command(["login", "--help"]) == ("", ["login", "--help"])
    assert runner.cloud_command(["auth", "status"])[0] == "status"
    assert runner.cloud_command(["logout"])[0] == "logout"
    assert runner.cloud_command(["feedback", "x"])[0] == "feedback"
    assert runner.cloud_command(["--doctor"]) == ("", ["--doctor"])
    with pytest.raises(ValueError, match="API key"):
        runner.cloud_command(["login", "--device-code"])
    # Its cloud browsers, with their own options (only with browser: cloud).
    assert runner.options_of(
        "browser: cloud\ncloud-profile: work\ncloud-proxy: off\ncloud-timeout: 15\n"
        "captcha-solver: off\nOpen it") == ("Open it", {
            "browser": "cloud", "cloud_profile_id": "work", "cloud_proxy_country_code": None,
            "cloud_timeout": 15, "captcha_solver": False})
    assert runner.options_of("browser: cloud\ncloud-proxy: DE\nx")[1][
        "cloud_proxy_country_code"] == "de"
    for bad in ("cloud-timeout: 5\nx", "browser: cloud\ncloud-timeout: 999\nx",
                "browser: cloud\ncloud-proxy: usa\nx", "browser: elsewhere\nx"):
        with pytest.raises(ValueError):
            runner.options_of(bad)
    assert runner.starts_cloud_browser("b = start_remote_daemon('x')\nprint(b)")
    assert not runner.starts_cloud_browser("goto_url('https://example.org')")
    assert runner.options_of("browser: haskap\nOpen it") == ("Open it", {})
    with pytest.raises(ValueError):
        runner.cli_of("   ")
    assert runner.options_of("profile: work.1\nOpen it")[1] == {"profile": "work.1"}
    for bad in ("profile: ../x\nx", "profile: a/b\nx", "profile: .x\nx"):
        with pytest.raises(ValueError, match="profile"):
            runner.options_of(bad)
    e = registry.entries()["browser-use"]
    task = tmp_path / "task.md"
    task.write_text("```python\nprint(1)\n```\n", encoding="utf-8")
    point = next(p for p in e.manifest.entry_points if p.id == "cli")
    assert point.model is False
    p = runner.RUNNER.prepare(RunContext(
        entry=e, entry_point=point, install_dir=tmp_path / "inst", workspace=tmp_path / "ws",
        outputs_dir=tmp_path / "out", scratch=tmp_path / "s", inputs={"task": task},
        connection="api_key", model="openai/gpt-x", proxy_port=broker.PROXY_PORT,
        proxy_token="hx-grant"))
    assert "OPENAI_API_KEY" not in p.env and p.env["ANONYMIZED_TELEMETRY"] == "false"
    assert (tmp_path / "s" / "browser-cli.py").read_text(encoding="utf-8") == "print(1)\n"
    assert json.loads(p.argv[p.argv.index("--args") + 1]) == []
    # (No Browser Use Cloud key and no host beyond its relay, but for its cloud commands.)
    assert runner.CLOUD_KEY not in p.env and p.hosts == () and "HTTPS_PROXY" not in p.env
    # A kept profile on its agent's run: its folder in its home, for its browser's jail only.
    import dataclasses

    from harness.entries import homes
    from harness.entries.contract import LaunchPlan

    task.write_text("profile: work\nmode: ultrafast\nRead the heading of example.com\n", encoding="utf-8")

    def browse():
        return runner.RUNNER.prepare(RunContext(
            entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
            workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
            inputs={"task": task}, connection="api_key", model="openai/gpt-x",
            proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))

    if "browser_profile" not in {f.name for f in dataclasses.fields(LaunchPlan)}:
        with pytest.raises(ValueError, match="profile"):
            browse()
        return
    p = browse()
    kept = homes.home("browser-use") / runner.PROFILES / "work"
    assert p.browser_profile == kept and kept.is_dir()
    assert kept not in p.rw and not any(kept.is_relative_to(x) for x in p.rw)
    given = json.loads(Path(p.argv[p.argv.index("--options") + 1]).read_text(encoding="utf-8"))
    assert given["options"] == {"mode": "ultrafast"}


# Its CLI, jailed: the Python piped on its stdin opens a stand-in page through the relay in its
# persistent session, reads its heading and saves a screenshot in its working directory.
@pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or no sandbox")
def test_its_cli_runs_jailed_through_the_relay(tmp_path):
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{site.server_address[1]}/"
    ptmp = Path(tempfile.mkdtemp(prefix="hxbu-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    task = tmp_path / "task.md"
    task.write_text("```python\n"
                    f"new_tab({url!r})\nwait_for_load()\n"
                    "print('heading:', js(\"document.querySelector('h1').textContent\"))\n"
                    "capture_screenshot('shot.png')\n```\n", encoding="utf-8")
    (tmp_path / "ws").mkdir()
    record = tmp_path / "record"
    record.mkdir()
    try:
        outcome = entry_run.run_entry(
            "browser-use", "cli", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-x", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        site.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    said = (tmp_path / "out" / "output.txt").read_text(encoding="utf-8")
    assert outcome.status == "completed", (outcome, said)
    assert "heading: Example Stand-in" in said, said
    assert (tmp_path / "out" / "files" / "shot.png").read_bytes()[:4] == b"\x89PNG"
    rows = browser_relay.rows(record / browser_relay.RECORD)
    assert [r["url"] for r in rows if r["kind"] == "page" and r["status"] == "opened"] == [url]
    audit = [json.loads(ln) for ln in (record / "execve-audit.jsonl").read_text(encoding="utf-8").splitlines()
             if ln.strip()]
    started = " ".join(" ".join(r.get("argv") or []) for r in audit)
    assert "-m browser_use" in started and "browser_harness.daemon" in started


# Its own MCP server (`browser-use --cli-mcp`), served jailed over stdio as a host agent starts
# it (runner.MCP_SERVER: its program, arguments and settings), its browser the run's behind the
# relay: a real MCP initialize and tools/list, then browser_exec opens a stand-in page through
# the relay and reads its heading, and browser_screenshot pictures it. The page is checked,
# counted and recorded; every program it started went through the kernel-level exec check.
@pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or no sandbox")
def test_its_mcp_server_serves_jailed_over_stdio(tmp_path):
    import base64
    import socket

    from adapters.browser_use_adapter import runner
    from harness.entries import risk_service

    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{site.server_address[1]}/"
    e = registry.entries()["browser-use"]
    root = install.installed(e)
    places = {"{adapter}": str(e.adapter_dir), "{source}": str(e.source_dir)}
    args = [a.replace("{adapter}", places["{adapter}"]).replace("{source}", places["{source}"])
            for a in runner.MCP_SERVER["args"]]
    scratch, record = tmp_path / "scratch", tmp_path / "record"
    for d in (scratch, record, tmp_path / "downloads"):
        d.mkdir()
    interpreter = install.interpreter_root(root)
    ptmp = Path(tempfile.mkdtemp(prefix="hxbu-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    out, events = bytearray(), []
    try:
        with risk_service.serve(Checker(record), agent="browser-use", parent=ptmp) as risk, \
                socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(ptmp / broker.SOCKET_NAME))
            f = conn.makefile("rwb", buffering=0)
            f.write(json.dumps({
                "op": "launch", "entry": "browser-use", "stream": True,
                "plan": {"argv": [str(root / runner.MCP_SERVER["command"]), *args],
                         "env": {"HOME": str(scratch), "TMPDIR": str(scratch),
                                 "LANG": "C.UTF-8", **runner.MCP_SERVER["env"]},
                         "chdir": str(scratch),
                         "ro": [str(root), str(e.source_dir), str(e.adapter_dir),
                                *([str(interpreter)] if interpreter else [])],
                         "rw": [str(scratch)]},
                "risk_socket": "/tmp/" + Path(risk).relative_to(ptmp).as_posix(),
                "exec_record": str(record / "execve-audit.jsonl"),
                "browser": {"record": str(record / browser_relay.RECORD),
                            "downloads": str(tmp_path / "downloads"), "uploads": [],
                            "max_pages": 10}}).encode() + b"\n")

            def send(msg: dict) -> None:
                data = base64.b64encode(json.dumps(msg).encode() + b"\n").decode()
                f.write(json.dumps({"op": "stdin", "data": data}).encode() + b"\n")

            def answer(rid: int) -> dict:
                while True:
                    for line in bytes(out).splitlines():
                        with contextlib.suppress(ValueError):
                            msg = json.loads(line)
                            if msg.get("id") == rid:
                                return msg
                    ev = json.loads(f.readline() or b"{}")
                    events.append(ev)
                    if ev.get("event") == "out" and ev.get("fd") == 1:
                        out.extend(base64.b64decode(ev["data"]))
                    elif ev.get("event") in ("refused", "exited", None):
                        raise AssertionError(f"{ev}: {events[-20:]}")

            send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": "haskap-test", "version": "1"}}})
            init = answer(1)["result"]
            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tools = {t["name"] for t in answer(2)["result"]["tools"]}
            send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "browser_exec", "arguments": {"code": (
                    f"new_tab({url!r})\nwait_for_load()\n"
                    "print('heading:', js(\"document.querySelector('h1').textContent\"))")}}})
            called = answer(3)["result"]
            send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                  "params": {"name": "browser_screenshot", "arguments": {}}})
            shot = answer(4)["result"]
            f.write(json.dumps({"op": "stdin_eof"}).encode() + b"\n")
            f.write(json.dumps({"op": "stop"}).encode() + b"\n")
            for line in iter(f.readline, b""):
                if json.loads(line).get("event") == "exited":
                    break
    finally:
        b.stop()
        site.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert init["serverInfo"]["name"] == "browser-use"
    assert init["serverInfo"]["version"] == "1.0.5"
    assert set(runner.MCP_SERVER["tools"]) <= tools == {
        "browser_exec", "browser_screenshot", "browser_login", "browser_feedback"}
    text = " ".join(c.get("text", "") for c in called["content"])
    assert not called.get("isError") and "heading: Example Stand-in" in text, called
    # It drives the browser at the relay (its own words: the Chrome at BU_CDP_URL).
    assert "BU_CDP_URL" in text, text
    assert shot["content"][0]["type"] == "image"
    assert base64.b64decode(shot["content"][0]["data"])[:4] == b"\x89PNG"
    rows = browser_relay.rows(record / browser_relay.RECORD)
    assert [r["url"] for r in rows if r["kind"] == "page" and r["status"] == "opened"] == [url]
    audit = [json.loads(ln) for ln in (record / "execve-audit.jsonl").read_text(encoding="utf-8").splitlines()
             if ln.strip()]
    assert audit and "browser_harness.daemon" in " ".join(
        " ".join(r.get("argv") or []) for r in audit)


# Runs the CLI jailed over ``code`` (after a ``profile:`` line when ``profile``), its stand-in
# page served at ``url``; returns (the run's outcome, what it printed).
def _cli_run(tmp_path, name: str, code: str, profile: str = ""):
    base = tmp_path / name
    for d in ("ws", "record"):
        (base / d).mkdir(parents=True)
    task = base / "task.md"
    task.write_text((f"profile: {profile}\n" if profile else "") + f"```python\n{code}```\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxbu-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "browser-use", "cli", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="openai", workspace=base / "ws", outputs_dir=base / "out",
            scratch=base / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-x", checker=Checker(base / "record"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, (base / "out" / "output.txt").read_text(encoding="utf-8")


# A kept profile (a task's "profile: <name>", its user_data_dir): what a site stored in its
# browser (a cookie, local storage) is there on the next run under the same name, in the home
# Haskap keeps for it, and not on a run without it.
@pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or no sandbox")
def test_a_kept_profile_is_its_browsers_across_runs(tmp_path):
    import dataclasses

    from adapters.browser_use_adapter import runner
    from harness.entries import homes
    from harness.entries.contract import LaunchPlan

    if "browser_profile" not in {f.name for f in dataclasses.fields(LaunchPlan)}:
        pytest.skip("this Haskap's browser relay keeps no profile (LaunchPlan.browser_profile)")
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{site.server_address[1]}/"
    name = f"t-{tmp_path.name[-20:]}"
    folder = homes.home("browser-use") / runner.PROFILES / name
    read = (f"new_tab({url!r})\nwait_for_load()\n"
            "print('kept:', js(\"(localStorage.getItem('k') || '-') + ' ' + "
            "(document.cookie || '-')\"))\n")
    try:
        first = _cli_run(tmp_path, "first", f"new_tab({url!r})\nwait_for_load()\n"
                         "js(\"localStorage.setItem('k', 'stored'); "
                         "document.cookie = 'c=kept; max-age=3600'\")\nprint('set')\n", name)
        again = _cli_run(tmp_path, "again", read, name)
        fresh = _cli_run(tmp_path, "fresh", read)
    finally:
        site.shutdown()
        shutil.rmtree(folder, ignore_errors=True)
    assert first[0].status == "completed" and "set" in first[1], first
    assert again[0].status == "completed", again
    assert "kept: stored c=kept" in again[1], again[1]
    assert "kept: - -" in fresh[1], fresh[1]


# Its CLI's Browser Use Cloud commands' plans: its sign-in reaches Browser Use Cloud's API
# alone, its key given to its shim to pipe (refused without the account); its feedback reaches
# its usage-stats service alone, its shim asking first; its sign-in status reaches nothing.
def test_its_cloud_commands_plans(tmp_path, monkeypatch):
    from adapters.browser_use_adapter import runner
    from harness.entries import accounts
    from harness.entries.contract import RunContext

    e = registry.entries()["browser-use"]
    assert runner.CLOUD_ACCOUNT in e.manifest.accounts and e.manifest.network.input_hosts
    point = next(p for p in e.manifest.entry_points if p.id == "cli")
    task = tmp_path / "task.md"
    saved: dict = {}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))

    def plan(text):
        task.write_text(text, encoding="utf-8")
        return runner.RUNNER.prepare(RunContext(
            entry=e, entry_point=point, install_dir=tmp_path / "inst",
            workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
            inputs={"task": task}, connection="api_key", model="openai/gpt-x",
            proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))

    with pytest.raises(ValueError, match="Browser Use Cloud account"):
        plan("command: login\n")
    saved[runner.CLOUD_KEY] = "bu_" + "k" * 30
    p = plan("command: login\n")
    assert p.hosts == (runner.CLOUD_API,) and p.env[runner.CLOUD_KEY] == saved[runner.CLOUD_KEY]
    assert json.loads(p.argv[p.argv.index("--args") + 1]) == ["login", "--api-key-stdin"]
    assert "--key-stdin" in p.argv and p.env["HTTPS_PROXY"].endswith(f":{broker.PROXY_PORT}")
    p = plan("command: auth status\n")
    assert p.hosts == () and p.env[runner.CLOUD_KEY] and "--key-stdin" not in p.argv
    p = plan('command: feedback "goto_url hangs" --category bug\n')
    assert p.hosts == (runner.FEEDBACK_HOST,) and "--ask-feedback" in p.argv
    assert runner.CLOUD_KEY not in p.env


# Its cloud browsers' plans, on the person's account only: its key, its API's host, and the
# account's host pattern its browsers are reached at (refused without the account, and with a
# kept profile of Haskap's browser); its CLI's start_remote_daemon() the same, stopped at the end.
def test_its_cloud_browser_plans(tmp_path, monkeypatch):
    from adapters.browser_use_adapter import runner
    from harness.entries import accounts, way_out
    from harness.entries.contract import RunContext

    e = registry.entries()["browser-use"]
    saved: dict = {}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    task = tmp_path / "task.md"

    def plan(point_id, text):
        task.write_text(text, encoding="utf-8")
        point = next(p for p in e.manifest.entry_points if p.id == point_id)
        return runner.RUNNER.prepare(RunContext(
            entry=e, entry_point=point, install_dir=tmp_path / "inst",
            workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
            inputs={"task": task}, connection="api_key", model="openai/gpt-x",
            proxy_port=broker.PROXY_PORT, proxy_token="hx-grant"))

    with pytest.raises(ValueError, match="Browser Use Cloud browser on your account"):
        plan("browse", "browser: cloud\nOpen it")
    saved[runner.CLOUD_KEY] = "bu_" + "k" * 30
    p = plan("browse", "browser: cloud\ncloud-timeout: 10\nOpen it")
    assert p.hosts == (runner.CLOUD_API,) and p.host_patterns == runner.CLOUD_PATTERNS
    assert runner.CLOUD_PATTERNS == way_out.ACCOUNT_PATTERNS[runner.CLOUD_ACCOUNT]
    assert p.env[runner.CLOUD_KEY] == saved[runner.CLOUD_KEY]
    assert p.env["HTTPS_PROXY"].endswith(f":{broker.PROXY_PORT}")
    assert "127.0.0.1" in p.env["NO_PROXY"]
    opts = json.loads((tmp_path / "s" / "browser-options.json").read_text(encoding="utf-8"))["options"]
    assert opts == {"browser": "cloud", "cloud_timeout": 10}
    with pytest.raises(ValueError, match="cloud-profile"):
        plan("browse", "browser: cloud\nprofile: work\nOpen it")
    p = plan("browse", "Open it")
    assert p.hosts == () and p.host_patterns == () and runner.CLOUD_KEY not in p.env
    p = plan("cli", "start_remote_daemon('remote')\nprint(page_info())\n")
    assert p.hosts == (runner.CLOUD_API,) and p.host_patterns == runner.CLOUD_PATTERNS
    assert "--stop-cloud" in p.argv and p.env[runner.CLOUD_KEY]
    p = plan("cli", "print(page_info())\n")
    assert p.hosts == () and p.host_patterns == () and "--stop-cloud" not in p.argv


# A stand-in for one Browser Use Cloud host over TLS (its certificate the test's own CA): it
# keeps what it was sent and answers 200.
class _Cloud:
    def __init__(self, cert: Path, key: Path) -> None:
        import ssl

        cloud = self
        self.asked: list[dict] = []

        class H(BaseHTTPRequestHandler):
            def _any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                cloud.asked.append({"method": self.command, "path": self.path,
                                    "host": self.headers.get("Host"),
                                    "key": self.headers.get("X-Browser-Use-API-Key"),
                                    "body": body})
                out = b'{"items": [], "status": 1}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = _any

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(cert), str(key))
        self.srv.socket = tls.wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()


# Runs its CLI jailed on ``task`` against a stand-in for Browser Use Cloud's hosts (each
# resolved to it by the run's own way out, its authority trusted by browser-use through
# SSL_CERT_FILE), the person's account ``saved`` and the person answering each question with
# ``choice``.
# Returns: (its Outcome, what it printed, the stand-in, the questions asked, the hosts its
#   way out reached).
def _cloud_run(tmp_path, monkeypatch, task: str, saved: dict, choice: int = 0):
    import dataclasses

    from adapters.browser_use_adapter import runner
    from harness.entries import accounts, ask_person, way_out
    from tests.entries.test_codex_security_adapter import _certs

    certs = tmp_path / "certs"
    certs.mkdir(exist_ok=True)
    ca, leaf, key = _certs((runner.CLOUD_API, runner.FEEDBACK_HOST))
    for name, data in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (certs / name).write_bytes(data)
    cloud = _Cloud(certs / "leaf.pem", certs / "leaf.key")
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    gates = []
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", cloud.port)
            if (host, port) in ((runner.CLOUD_API, 443), (runner.FEEDBACK_HOST, 443))
            else (_ for _ in ()).throw(OSError(f"{host} is not reachable in this test"))))
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)

    class StandIn(type(runner.RUNNER)):
        def prepare(self, ctx):
            plan = super().prepare(ctx)
            return dataclasses.replace(plan, env={**plan.env,
                                                  "SSL_CERT_FILE": str(certs / "ca.pem")},
                                       ro=(*plan.ro, certs))

    asked: list[str] = []
    done = threading.Event()
    scratch = tmp_path / "scratch"

    # (The run's questions are in its run folder, its checker's.)
    def person() -> None:
        answered: set[str] = set()
        while not done.is_set():
            for q in ask_person.pending(tmp_path):
                if q["id"] not in answered:
                    answered.add(q["id"])
                    asked.append(q["question"])
                    ask_person.answer(tmp_path, q["id"], choice=choice)
            done.wait(0.2)

    threading.Thread(target=person, daemon=True).start()
    (tmp_path / "task.md").write_text(task, encoding="utf-8")
    (tmp_path / "ws").mkdir(exist_ok=True)
    ptmp = Path(tempfile.mkdtemp(prefix="hxbc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "browser-use", "cli", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=scratch,
            inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-x", checker=Checker(tmp_path),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=StandIn())
    finally:
        done.set()
        b.stop()
        cloud.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    said = (tmp_path / "out" / "output.txt").read_text(errors="replace", encoding="utf-8")
    reached = sorted({r for g in gates for r in g.reached()})
    return outcome, said, cloud, asked, reached


KEY = "bu_" + "standin" * 5


# Its sign-in, jailed: upstream's own `login --api-key-stdin` checks the account's key against
# Browser Use Cloud's API (its one host, through the way out) and says it is signed in; the
# key it stored in the run's own configuration is gone when the run ends.
@pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or no sandbox")
def test_its_login_checks_the_accounts_key_jailed(tmp_path, monkeypatch):
    outcome, said, cloud, asked, reached = _cloud_run(
        tmp_path, monkeypatch, "command: login\n", {"BROWSER_USE_API_KEY": KEY})
    assert outcome.status == "completed", (outcome, said)
    assert "Signed in" in said and KEY not in said, said
    assert [(a["method"], a["path"].split("?")[0], a["host"], a["key"]) for a in cloud.asked] \
        == [("GET", "/api/v4/browsers", "api.browser-use.com", KEY)], cloud.asked
    assert reached == ["api.browser-use.com:443"], reached
    assert asked == [] and not list((tmp_path / "scratch").rglob("auth.json"))


# Its feedback, jailed: the person is asked with exactly what it sends; on no, nothing reaches
# the Browser Use team's service; on yes, upstream sends that message there (its usage stats
# otherwise off), and the decision is in feedback.json either way.
@pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or no sandbox")
def test_its_feedback_is_sent_only_on_the_persons_yes_jailed(tmp_path):
    import gzip

    no = tmp_path / "no"
    no.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        outcome, said, cloud, asked, reached = _cloud_run(
            no, mp, "command: feedback --category docs\ngoto_url hangs on a page\n", {},
            choice=1)
    assert outcome.status == "completed" and "not sent" in outcome.detail, outcome
    assert len(asked) == 1 and "goto_url hangs on a page" in asked[0] and "docs" in asked[0]
    assert cloud.asked == [] and reached == [], (cloud.asked, reached)
    record = json.loads((no / "out" / "feedback.json").read_text(encoding="utf-8"))
    assert record["decision"] == "declined" and record["message"] == "goto_url hangs on a page"
    yes = tmp_path / "yes"
    yes.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        outcome, said, cloud, asked, reached = _cloud_run(
            yes, mp, 'command: feedback "goto_url hangs on a page"\n', {}, choice=0)
    assert outcome.status == "completed", (outcome, said)
    assert "Sent your feedback" in said, said
    sent = [a for a in cloud.asked if a["path"] == "/batch/"]
    assert sent and all(a["host"] == "eu.i.posthog.com" for a in sent), cloud.asked
    events = [ev for a in sent for ev in json.loads(gzip.decompress(a["body"]))["batch"]]
    assert [ev["event"] for ev in events] == ["library_feedback"], events
    assert events[0]["properties"]["message"] == "goto_url hangs on a page"
    assert reached == ["eu.i.posthog.com:443"], reached
    assert json.loads((yes / "out" / "feedback.json").read_text(encoding="utf-8"))["decision"] == "yes"



# The stand-in cloud browser's id, and the DevTools address Browser Use Cloud gives it.
CLOUD_ID = "3f2a9c1e-77b0-4d1e-9a52-0c6e1b2d4f80"
CLOUD_HOST = f"{CLOUD_ID}.cdp3.browser-use.com"


# A stand-in for Browser Use Cloud over TLS (its certificate the test's own CA): its API
# (api.browser-use.com, v4 as browser-use calls it, v3 as browser-harness's
# start_remote_daemon does: creating a browser answers its id and its DevTools address, stopping
# and the downloads list answer as its API does), and that browser's DevTools address, served
# by a real headless Chrome on loopback behind it (its /json/version's WebSocket address given
# as the cloud's, and its WebSocket carried to Chrome). Keeps what its API was asked.
class _CloudBrowser:
    def __init__(self, cert: Path, key: Path, chrome_port: int) -> None:
        import socket
        import ssl

        self.asked: list[dict] = []
        self.chrome = chrome_port
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(str(cert), str(key))
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(32)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, raw) -> None:
        import contextlib

        with contextlib.suppress(OSError, ValueError):
            c = self.tls.wrap_socket(raw, server_side=True)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = c.recv(65536)
                if not chunk:
                    return c.close()
                buf += chunk
            head, _, rest = buf.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, path = lines[0].split(" ")[:2]
            headers = {k.strip().lower(): v.strip() for k, _, v in
                       (ln.partition(":") for ln in lines[1:])}
            host = headers.get("host", "").split(":")[0]
            if host == "api.browser-use.com":
                return self._api(c, method, path, headers, rest)
            if host != CLOUD_HOST:
                return c.close()
            if headers.get("upgrade", "").lower() == "websocket":
                up = __import__("socket").create_connection(("127.0.0.1", self.chrome))
                fixed = "\r\n".join(
                    f"Host: 127.0.0.1:{self.chrome}" if ln.lower().startswith("host:") else ln
                    for ln in lines).encode("latin-1")
                up.sendall(fixed + b"\r\n\r\n" + rest)
                threading.Thread(target=self._pipe, args=(c, up), daemon=True).start()
                return self._pipe(up, c)
            import http.client

            h = http.client.HTTPConnection("127.0.0.1", self.chrome, timeout=10)
            h.request(method, path)
            got = h.getresponse()
            body = got.read().replace(f"ws://127.0.0.1:{self.chrome}".encode(),
                                      f"wss://{CLOUD_HOST}".encode())
            c.sendall(f"HTTP/1.1 {got.status} OK\r\nContent-Type: application/json\r\n"
                      f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            c.close()

    def _api(self, c, method: str, path: str, headers: dict, rest: bytes) -> None:
        size = int(headers.get("content-length") or 0)
        while len(rest) < size:
            rest += c.recv(65536)
        self.asked.append({"method": method, "path": path,
                           "key": headers.get("x-browser-use-api-key"),
                           "body": json.loads(rest or b"null")})
        bare = path.split("?")[0]
        if method == "POST" and bare in ("/api/v4/browsers", "/api/v3/browsers"):
            doc = {"id": CLOUD_ID, "status": "active", "cdpUrl": f"https://{CLOUD_HOST}",
                   "liveUrl": f"https://live.browser-use.com/?id={CLOUD_ID}"}
        elif bare.endswith("/downloads"):
            doc = {"files": [], "hasMore": False, "nextCursor": None}
        else:
            doc = {"id": CLOUD_ID, "status": "stopped"}
        out = json.dumps(doc).encode()
        c.sendall(f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                  f"{len(out)}\r\nConnection: close\r\n\r\n".encode() + out)
        c.close()

    @staticmethod
    def _pipe(a, b) -> None:
        import contextlib

        try:
            while chunk := a.recv(65536):
                b.sendall(chunk)
        except OSError:
            pass
        finally:
            for s in (a, b):
                with contextlib.suppress(OSError):
                    s.shutdown(2)

    def close(self) -> None:
        self.srv.close()


# Returns: (a headless Chrome's process, its DevTools port) on loopback, the pinned relay
#   browser outside any jail: the stand-in cloud browser.
def _chrome(where: Path):
    import subprocess
    import time

    from harness.runtime import toolchains

    binary = toolchains.pinned_tool("relay_browser")
    prof = where / "chrome-profile"
    prof.mkdir(parents=True)
    proc = subprocess.Popen([str(binary), "--headless", "--no-sandbox",
                             "--remote-debugging-port=0", f"--user-data-dir={prof}",
                             "--no-first-run", "--disable-gpu", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    marker = prof / "DevToolsActivePort"
    for _ in range(200):
        if marker.is_file() and marker.read_text(encoding="utf-8").strip():
            return proc, int(marker.read_text(encoding="utf-8").split()[0])
        time.sleep(0.1)
    proc.kill()
    raise RuntimeError("the stand-in cloud browser did not start")


# Its cloud browser on the person's Browser Use Cloud account, jailed (browser: cloud): its
# own Browser() creates it through Browser Use Cloud's API (the account's key, its one fixed
# host) and drives it at the DevTools address the API gave, reached through its way out by the
# account's host pattern for this run alone, each connection recorded with that pattern; its
# model reads the stand-in page there, and the browser is stopped at the end. The page is the
# cloud browser's, not the relay's (which opened none).
@pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or no sandbox")
def test_its_cloud_browser_runs_on_the_account_jailed(tmp_path, monkeypatch):
    import dataclasses

    from adapters.browser_use_adapter import runner
    from harness.entries import accounts, way_out
    from tests.entries.test_codex_security_adapter import _certs

    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _certs((runner.CLOUD_API, CLOUD_HOST))
    for name, data in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (certs / name).write_bytes(data)
    chrome, chrome_port = _chrome(tmp_path)
    cloud = _CloudBrowser(certs / "leaf.pem", certs / "leaf.key", chrome_port)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"BROWSER_USE_API_KEY": KEY})
    gates = []
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", cloud.port) if (host, port) in ((runner.CLOUD_API, 443),
                                                          (CLOUD_HOST, 443))
            else (_ for _ in ()).throw(OSError(f"{host} is not reachable in this test"))))
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)

    class StandIn(type(runner.RUNNER)):
        def prepare(self, ctx):
            plan = super().prepare(ctx)
            return dataclasses.replace(plan, env={**plan.env,
                                                  "SSL_CERT_FILE": str(certs / "ca.pem")},
                                       ro=(*plan.ro, certs))

    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    for s in (site, model):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    Model.seen, Model.site = [], f"http://127.0.0.1:{site.server_address[1]}"
    ptmp = Path(tempfile.mkdtemp(prefix="hxbuc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    task = tmp_path / "task.md"
    task.write_text(f"browser: cloud\ncloud-timeout: 10\nsteps: 5\n"
                    f"Open {Model.site}/ and tell me its main heading.\n", encoding="utf-8")
    (tmp_path / "ws").mkdir()
    record = tmp_path / "record"
    record.mkdir()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "browser-use", "browse", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=model.server_address[1], provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-x", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=StandIn(),
            on_event=events.append)
    finally:
        b.stop()
        site.shutdown()
        model.shutdown()
        cloud.close()
        chrome.kill()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", (outcome, (tmp_path / "out").glob("*"))
    assert (tmp_path / "out" / "result.md").read_text(encoding="utf-8").strip() == "Example Stand-in"
    assert "Browser Use Cloud browser" in outcome.detail
    assert json.loads((tmp_path / "out" / "run.json").read_text(encoding="utf-8"))["browser"] == "cloud"
    # Its API on the account's key: the browser created with its options, and stopped.
    calls = [(a["method"], a["path"].split("?")[0], a["key"]) for a in cloud.asked]
    assert calls[0] == ("POST", "/api/v4/browsers", KEY), calls
    assert cloud.asked[0]["body"]["timeout"] == 10
    assert any(m == "PATCH" and p.endswith(f"/browsers/{CLOUD_ID}") and k == KEY
               for m, p, k in calls), calls
    # Only its API and that browser's address, the latter by the account's pattern.
    reached = sorted({r for g in gates for r in g.reached()})
    assert reached == sorted(["api.browser-use.com:443", f"{CLOUD_HOST}:443"]), reached
    rows = way_out.rows(record)
    assert any(r["target"] == f"{CLOUD_HOST}:443" and r["allowed"]
               and r.get("pattern") == "*.cdp*.browser-use.com" for r in rows), rows
    allowed = [e for e in events if e.get("control") == "hosts_allowed"]
    from adapters.browser_use_adapter.runner import CLOUD_PATTERNS

    assert any(e.get("patterns") == list(CLOUD_PATTERNS) for e in allowed), allowed
    # The page was the cloud browser's: the relay opened none.
    pages = [r for r in browser_relay.rows(record / browser_relay.RECORD)
             if r["kind"] == "page" and r["status"] == "opened"]
    assert pages == [], pages
