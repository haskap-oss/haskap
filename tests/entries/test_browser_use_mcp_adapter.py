# tests/entries/test_browser_use_mcp_adapter.py
# Purpose: Checks the Browser Use MCP entry ("Use a website with my coding agent"): a skill pack
#   that gives its host agent (Claude Code, Codex or OpenCode) browser-use 1.0.5's own MCP
#   server (`browser-use --cli-mcp`) driving Haskap's relay browser. Its manifest (the
#   browser-use entry's commit, environment and server definition, runner.MCP_SERVER; its own
#   part of the commit's source, unchanged and byte for byte the browser-use entry's; its shim
#   and version metadata the browser-use entry's; the browser as its need; R2); its server named
#   with browser_exec (its code checked first), browser_screenshot and browser_feedback (sent
#   by Haskap's sender on this computer: tests/entries/test_senders.py), browser_login only with
#   the person's Browser Use Cloud account connected; its brief;
#   Claude Code, Codex and OpenCode given the server with only those tools and the check on
#   browser_exec; a run of it giving its host the relay browser; and, where it is installed,
#   the pinned Codex in the real broker and jail against a stand-in model: the pack's server,
#   started by Codex from its own config, attaches to the relay browser and its browser_exec
#   opens a local stand-in page and reads it, the page checked and recorded by the relay and
#   the code seen by Haskap's check first.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, packs, registry

HERE = Path(__file__).resolve().parents[2]
TOOLS = ("browser_exec", "browser_screenshot", "browser_feedback")
SWITCHES = {"ANONYMIZED_TELEMETRY": "false", "BROWSER_USE_NO_UPDATE_CHECK": "1",
            "DO_NOT_TRACK": "1"}


def _entry() -> registry.Entry:
    e = registry.get("browser-use-mcp")
    assert e is not None, "browser-use-mcp is not listed in adapters/index.yaml"
    return e


def _own() -> registry.Entry:
    e = registry.get("browser-use")
    assert e is not None, "browser-use is not listed in adapters/index.yaml"
    return e


# Returns: ``path``'s text without its comment lines (a copied file's header names the copy).
def _code(path: Path) -> list[str]:
    return [ln for ln in path.read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith("#")]


# ------------------------------------------------------------------ manifest

def test_it_is_a_sound_pack_with_the_browser_on_its_three_hosts():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.models is None
    assert m.outcome == "Use a website with my coding agent"
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    assert packs.problems(e) == []
    assert m.pack.skills == () and m.pack.tools == {} and m.pack.brief == "brief.md"
    # Haskap's relay browser, as the browser-use entry has it.
    assert m.sandbox.needs == ("browser",) and m.sandbox.browser == ""
    assert m.platforms == _own().manifest.platforms
    (p,) = m.entry_points
    assert p.id == "browse" and p.uses == "change"
    assert [o.glob for o in p.outputs] == ["result.md", "downloads/*", "*.png"]
    # No hosts of its own: its server reaches nothing but the relay; the browser's pages go
    # through the relay's own way out.
    assert m.network.hosts == () and m.network.web == "none"
    assert m.risk.tier == "R2" and m.pack.tier == "R1"
    assert any("approval" in r for r in m.risk.reasons)
    assert m.controls["risky_commands"] == "hooks"


def test_it_is_the_browser_use_entrys_pin_environment_and_server():
    e, own = _entry(), _own()
    m, o = e.manifest, own.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        o.upstream.repo, o.upstream.commit, o.upstream.tag, o.upstream.licence)
    assert (m.install.method, m.install.python, m.install.source_use) == (
        o.install.method, o.install.python, o.install.source_use) == ("pip-venv", "3.12", "path")
    assert (e.adapter_dir / "requirements.lock").read_bytes() == (
        own.adapter_dir / "requirements.lock").read_bytes()
    # The server is the browser-use entry's own definition of it (runner.MCP_SERVER).
    from adapters.browser_use_adapter import runner

    srv = m.pack.mcp["browser"]
    assert {"command": srv.command, "args": list(srv.args), "env": srv.env,
            "tools": list(srv.tools), "code_tools": srv.code_tools,
            "asks": srv.asks} == runner.MCP_SERVER
    assert srv.code_language == "python"
    # Its shim and version metadata are the browser-use entry's (only their headers differ).
    shim = Path("shim") / "haskap_browser_use_mcp.py"
    assert _code(e.adapter_dir / shim) == _code(own.adapter_dir / shim)
    meta = Path("shim") / "browser_use-1.0.5.dist-info" / "METADATA"
    strip = [ln for ln in (e.adapter_dir / meta).read_text(encoding="utf-8").splitlines()
             if not ln.startswith("Summary:")]
    assert strip == [ln for ln in (own.adapter_dir / meta).read_text(encoding="utf-8").splitlines()
                     if not ln.startswith("Summary:")]


def test_its_source_is_its_part_of_the_commit_unchanged():
    from harness.entries import upstream

    e, own = _entry(), _own()
    assert e.source_dir.name == "browser-use-mcp" and e.source_refusal() == ""
    record = upstream.read_record(e.source_dir)
    assert record["commit"] == e.manifest.upstream.commit
    assert record["paths"] == ["LICENSE", "README.md", "browser_use", "pyproject.toml"]
    assert (e.source_dir / "browser_use" / "mcp" / "cli_mcp.py").is_file()
    if own.source_refusal():
        pytest.skip("the browser-use entry's source is not restored here")
    for f in sorted(p for p in e.source_dir.rglob("*") if p.is_file()):
        rel = f.relative_to(e.source_dir)
        if rel.name == upstream.RECORD or "__pycache__" in rel.parts:
            continue
        assert f.read_bytes() == (own.source_dir / rel).read_bytes(), rel


def test_it_gives_three_of_upstreams_four_tools_and_its_login_only_on_the_account():
    cli = (_entry().source_dir / "browser_use" / "mcp" / "cli_mcp.py").read_text(encoding="utf-8")
    upstream_tools = re.search(r"^TOOLS = \(([^)]*)\)", cli, re.MULTILINE).group(1)
    listed = tuple(re.findall(r"'([a-z_]+)'", upstream_tools))
    assert listed == ("browser_exec", "browser_screenshot", "browser_login", "browser_feedback")
    srv = _entry().manifest.pack.mcp["browser"]
    assert srv.tools == TOOLS and set(TOOLS) < set(listed)
    assert srv.code_tools == {"browser_exec": "code"}
    # Its browser_feedback waits for the person's answer to Haskap's sender's question.
    assert srv.asks is True
    assert {a: x.tools for a, x in srv.by_account.items()} == {
        "browser-use-cloud": ("browser_login",)}
    assert _entry().manifest.accounts == ("browser-use-cloud",)
    # browser_exec's code is its "code" argument, as upstream declares it.
    assert "'code': {'type': 'string', 'description': 'Python code to execute'}" in cli


# ------------------------------------------------------------------ server, brief, hosts

def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    (inst / "venv" / "bin").mkdir(parents=True)
    (inst / "venv" / "bin" / "python").write_bytes(b"")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


def test_its_server_runs_the_shim_on_its_source_with_its_switches(tmp_path, monkeypatch):
    from adapters._shared import ask_tool

    inst = _installed(tmp_path, monkeypatch)
    e = _entry()
    assert packs.mcp_servers(e) == {"browser": {
        "command": str(inst / "venv" / "bin" / "python"),
        "args": ["-I", f"{e.adapter_dir}/shim/haskap_browser_use_mcp.py", str(e.source_dir)],
        "env": {**SWITCHES, "HASKAP_ASK_SOCKET": "/run/haskap-ask.sock"},
        "tools": list(TOOLS), "code_tools": {"browser_exec": "code"},
        "tool_timeout_s": ask_tool.tool_timeout_s()}}
    assert (e.adapter_dir / "shim" / "haskap_browser_use_mcp.py").is_file()
    # With the person's Browser Use Cloud account: its sign-in tool too.
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda _m: {"BROWSER_USE_API_KEY": "bu_" + "k" * 30})
    assert packs.mcp_servers(e)["browser"]["tools"] == [*TOOLS, "browser_login"]


def test_its_brief_says_how_to_use_the_browser_and_where_the_answer_goes(tmp_path):
    text = packs.brief(_entry(), tmp_path / "out")
    assert "<!--" not in text and "{outputs}" not in text
    for said in (*TOOLS, "new_tab(url)", f"{tmp_path}/out/result.md", "approval",
                 "start_remote_daemon", "page limit"):
        assert said in text, said
    assert text.rstrip().endswith("## The task")


def _runner(name: str):
    path = HERE / "adapters" / f"{name}_adapter" / "runner.py"
    spec = importlib.util.spec_from_file_location(f"haskap_test_bu_{name}_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_claude_code_is_given_the_server_and_checks_its_code(tmp_path, monkeypatch):
    _installed(tmp_path, monkeypatch)
    mod = _runner("claude_code")
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, code = mod._pack_mcp(SimpleNamespace(pack="browser-use-mcp", scratch=tmp_path),
                               settings, "HOOK")
    assert args[2:] == [f"mcp__browser__{t}" for t in TOOLS]
    config = json.loads((tmp_path / "pack-mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert list(config) == ["browser"] and config["browser"]["type"] == "stdio"
    assert code == {"mcp__browser__browser_exec": "code"}
    assert settings["hooks"]["PreToolUse"][-1]["matcher"] == "mcp__browser__browser_exec"


def test_codex_is_given_the_server_the_relay_and_the_check(tmp_path, monkeypatch):
    _installed(tmp_path, monkeypatch)
    mod = _runner("codex")
    over, hooks, code = mod._mcp(SimpleNamespace(pack="browser-use-mcp", workspace=tmp_path,
                                                 web_grant="", ask_grant=""), "HOOK")
    enabled = next(s for s in over if s.startswith("mcp_servers.browser.enabled_tools="))
    assert enabled == ('mcp_servers.browser.enabled_tools=["browser_exec", '
                       '"browser_screenshot", "browser_feedback"]')
    # The relay browser's address reaches its server from Codex's own environment.
    passed = next(s for s in over if s.startswith("mcp_servers.browser.env_vars="))
    assert '"HASKAP_BROWSER_CDP"' in passed
    assert code == {"mcp__browser__browser_exec": "code"}
    assert hooks and "mcp__browser__browser_exec" in hooks[0]


def test_opencode_is_given_the_server_and_checks_its_code(tmp_path, monkeypatch):
    _installed(tmp_path, monkeypatch)
    mod = _runner("opencode")
    ctx = SimpleNamespace(pack="browser-use-mcp", workspace=tmp_path, web_grant="",
                          ask_grant="")
    got = mod._mcp(ctx)
    assert got["mcp"]["servers"]["browser"]["type"] == "local"
    allowed = {r["action"] for r in got["permissions"] if r["effect"] == "allow"}
    assert allowed == {mod.mcp_tool_id("browser", t) for t in TOOLS}
    assert mod.code_tools(ctx) == {mod.mcp_tool_id("browser", "browser_exec"): "code"}


# A run of the pack gives its host's run the relay browser (run._browser_of counts the pack's
# needs), its record in the run's folder.
def test_a_run_of_it_gives_its_host_the_relay_browser(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import browser_relay, proxy

    host = registry.get("claude-code").manifest
    assert "browser" not in host.sandbox.needs
    got = entry_run._browser_of(host, _entry(), SimpleNamespace(run_dir=str(tmp_path)),
                                tmp_path / "s", SimpleNamespace(),
                                proxy.ProxyState({}, generations={}), lambda e: None,
                                "browser-use-mcp")
    assert got is not None
    assert got.request["record"] == str(tmp_path / browser_relay.RECORD)
    assert entry_run._browser_of(host, None, SimpleNamespace(run_dir=str(tmp_path)),
                                 tmp_path / "s", SimpleNamespace(),
                                 proxy.ProxyState({}, generations={}), lambda e: None,
                                 "claude-code") is None


# ------------------------------------------------------------------ the real jail

def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("browser-use-mcp")
    return (e is not None and install.installed(e) is not None
            and toolchains.codex() is not None
            and toolchains.pinned_tool("relay_browser") is not None and _bwrap_works())


# Haskap's check, standing in: allows everything, keeping what it was asked.
class Checker:
    def __init__(self, run_dir: Path):
        self.run_dir = str(run_dir)
        self.asked: list[str] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        self.asked.append(action.command)
        return risk_checker.Decision(True, "fine")


# The real broker and jail, the pinned Codex against the Responses stand-in: Codex starts the
# pack's MCP server from the config its runner wrote; the server attaches to the relay browser
# the broker started for the pack; its browser_exec (seen by Haskap's check first) opens a local
# stand-in page and prints its heading, and browser_screenshot pictures it. The relay checked
# and recorded the page.
@pytest.mark.skipif(not _ready(), reason="Codex, Browser Use MCP, the relay browser or "
                                         "bubblewrap is missing")
def test_codex_jailed_drives_the_relay_browser_with_browser_use(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import browser_relay, proxy
    from tests.entries.test_browser_use_adapter import Site
    from tests.support.standin_responses import Responses, call, text

    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{site.server_address[1]}/"
    code = (f"new_tab({url!r})\nwait_for_load()\n"
            "print('heading:', js(\"document.querySelector('h1').textContent\"))")
    steps = [call("browser_exec", {"code": code}, namespace="mcp__browser"),
             call("browser_screenshot", {}, namespace="mcp__browser"),
             call("exec_command", {"cmd": "printf 'The heading is Example Stand-in.\\n' > "
                                          f"{tmp_path / 'out' / 'result.md'}"}),
             text("The page's heading is Example Stand-in.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    record = tmp_path / "record"
    record.mkdir()
    task = tmp_path / "task.md"
    task.write_text(f"What is the heading of {url}?\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxbm-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    checker = Checker(record)
    try:
        outcome = entry_run.run_entry(
            "browser-use-mcp", "browse", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        site.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    first = stand.responses()[0]["body"]
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = json.dumps([r.get("output") for r in results])
    assert outcome.status == "completed", (outcome.detail[:2000], said[-1500:])
    # Its brief, before the task.
    assert "browser_exec" in json.dumps(first) and "start_remote_daemon" in json.dumps(first)
    assert "heading: Example Stand-in" in said, said[-3000:]
    # It drives the browser at the relay (its own words: the Chrome at BU_CDP_URL).
    assert "BU_CDP_URL" in said, said[-3000:]
    # Haskap's check saw the code first, as the Python it is.
    assert any(c.startswith("python3 -c ") and "new_tab" in c for c in checker.asked), \
        checker.asked
    assert "Example Stand-in" in (tmp_path / "out" / "result.md").read_text(encoding="utf-8")
    shot = next(r for r in results if "image" in json.dumps(r.get("output")))
    assert "iVBORw0KGgo" in json.dumps(shot["output"])  # a PNG
    rows = browser_relay.rows(record / browser_relay.RECORD)
    assert [r["url"] for r in rows if r["kind"] == "page" and r["status"] == "opened"] == [url]
    assert _entry().source_refusal() == "", "the jail wrote into the pinned source"


# With the person's Browser Use Cloud account connected, the real broker and jail, the pinned
# Codex against the Responses stand-in: its browser_login (offered now) says it is signed in on
# the account's key; its browser_exec starts a Browser Use Cloud browser (start_remote_daemon,
# on a stand-in for Browser Use Cloud's API and a real headless Chrome behind the browser's
# DevTools address), reads the stand-in page there and stops it. Its host's way out reached
# only the API and that browser's address, the latter by the account's host pattern for this
# run alone, recorded; the relay opened no page.
@pytest.mark.skipif(not _ready(), reason="Codex, Browser Use MCP, the relay browser or "
                                         "bubblewrap is missing")
def test_codex_jailed_runs_a_cloud_browser_on_the_account(tmp_path, monkeypatch):
    from harness.entries import accounts, way_out
    from harness.entries import run as entry_run
    from harness.runtime import browser_relay, proxy
    from tests.entries.test_browser_use_adapter import (
        CLOUD_HOST,
        CLOUD_ID,
        KEY,
        Site,
        _chrome,
        _CloudBrowser,
    )
    from tests.entries.test_codex_security_adapter import _certs
    from tests.support.standin_responses import Responses, call, text

    (tmp_path / "ws").mkdir()
    certs = tmp_path / "ws" / ".certs"
    certs.mkdir()
    ca, leaf, key = _certs(("api.browser-use.com", CLOUD_HOST))
    for name, data in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (certs / name).write_bytes(data)
    chrome, chrome_port = _chrome(tmp_path)
    cloud = _CloudBrowser(certs / "leaf.pem", certs / "leaf.key", chrome_port)
    monkeypatch.setattr(accounts, "env_for",
                        lambda m: {"BROWSER_USE_API_KEY": KEY}
                        if "browser-use-cloud" in (getattr(m, "accounts", ()) or ()) else {})
    gates = []
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", cloud.port) if (host, port) in (("api.browser-use.com", 443),
                                                          (CLOUD_HOST, 443))
            else (_ for _ in ()).throw(OSError(f"{host} is not reachable in this test"))))
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)
    real_servers = packs.mcp_servers

    # (Its server trusts the test's authority, as it would Browser Use's real one.)
    def servers(pack):
        got = real_servers(pack)
        for s in got.values():
            s["env"] = {**s["env"], "SSL_CERT_FILE": str(certs / "ca.pem")}
        return got

    monkeypatch.setattr(packs, "mcp_servers", servers)
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{site.server_address[1]}/"
    code = ("b = start_remote_daemon()\nprint('started:', sorted(b))\n"
            f"goto_url({url!r})\nwait_for_load()\n"
            "print('heading:', js(\"document.querySelector('h1').textContent\"))\n"
            "stop_remote_daemon()\nprint('stopped')")
    steps = [call("browser_login", {}, namespace="mcp__browser"),
             call("browser_exec", {"code": code}, namespace="mcp__browser"),
             call("exec_command", {"cmd": "printf 'The heading is Example Stand-in.\\n' > "
                                          f"{tmp_path / 'out' / 'result.md'}"}),
             text("The page's heading is Example Stand-in.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    record = tmp_path / "record"
    record.mkdir()
    task = tmp_path / "task.md"
    task.write_text(f"In a Browser Use Cloud browser, what is the heading of {url}?\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxbmc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "browser-use-mcp", "browse", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=events.append)
    finally:
        b.stop()
        stand.close()
        site.shutdown()
        cloud.close()
        chrome.kill()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = json.dumps([r.get("output") for r in results])
    assert outcome.status == "completed", (outcome.detail[:2000], said[-1500:])
    assert "Signed in to Browser Use Cloud (key from BROWSER_USE_API_KEY)" in said, said[-3000:]
    assert "heading: Example Stand-in" in said and "stopped" in said, said[-3000:]
    assert KEY not in said
    calls = [(a["method"], a["path"].split("?")[0], a["key"]) for a in cloud.asked]
    assert calls[0] == ("POST", "/api/v3/browsers", KEY), calls
    assert any(m == "PATCH" and p.endswith(f"/browsers/{CLOUD_ID}") for m, p, _k in calls), calls
    reached = sorted({r for g in gates for r in g.reached() if not r.startswith("127.")})
    assert reached == sorted(["api.browser-use.com:443", f"{CLOUD_HOST}:443"]), reached
    assert any(r["target"] == f"{CLOUD_HOST}:443" and r.get("pattern")
               for r in way_out.rows(record)), way_out.rows(record)
    assert any(e.get("control") == "hosts_allowed" and e.get("hosts") == ["api.browser-use.com"]
               for e in events), events
    pages = [r for r in browser_relay.rows(record / browser_relay.RECORD)
             if r["kind"] == "page" and r["status"] == "opened"]
    assert pages == [], pages
