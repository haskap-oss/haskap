# tests/entries/test_promptfoo_mcp_adapter.py
# Purpose: Checks the promptfoo MCP entry ("Test my prompts with my coding agent"): a skill pack
#   that gives its host agent (Claude Code, Codex or OpenCode) promptfoo 0.125.1's own MCP
#   server (`promptfoo mcp --transport stdio`) on the pinned Node. Its manifest (the promptfoo
#   entry's commit, packages, Node, browser, settings, tool routes, interception, hosts and
#   accounts; its own part of the commit's source, byte for byte the promptfoo entry's; its
#   preload and Codex program the promptfoo entry's); its server named with every tool upstream
#   registers but share_evaluation, which with the person's promptfoo Cloud account connected
#   is offered too, its sharing and remote generation then on; its environment preload (its tools'
#   routes under their own names, none of its host's grant); its brief; Claude Code, Codex and
#   OpenCode given the server with only those tools; a run of it giving its host its routes and
#   interception; and, where it is installed, the real broker and jail: the MCP handshake and
#   its tools listed, and the pinned Codex against a stand-in model starting the server from
#   its own config and validating a config with validate_promptfoo_config; on a promptfoo
#   Cloud account (stood in for as the jail's way out), an eval shared with share_evaluation
#   and red-team probes asked of its remote generation.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import importlib.util
import json
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, packs, registry

HERE = Path(__file__).resolve().parents[2]
TOOLS = ("list_evaluations", "get_evaluation_details", "run_evaluation",
         "validate_promptfoo_config", "test_provider", "compare_providers", "run_assertion",
         "generate_dataset", "generate_test_cases", "redteam_generate", "redteam_run",
         "list_logs", "read_logs")
CONFIG = """description: A small check
prompts:
  - "Reply with the word {{word}}."
providers:
  - echo
tests:
  - vars: {word: hello}
    assert:
      - {type: contains, value: hello}
"""


def _entry() -> registry.Entry:
    e = registry.get("promptfoo-mcp")
    assert e is not None, "promptfoo-mcp is not listed in adapters/index.yaml"
    return e


def _own() -> registry.Entry:
    e = registry.get("promptfoo")
    assert e is not None, "promptfoo is not listed in adapters/index.yaml"
    return e


# Returns: ``path``'s lines without its comment lines (a copied file's header names the copy).
def _code(path: Path, mark: str) -> list[str]:
    return [ln for ln in path.read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith(mark)]


# ------------------------------------------------------------------ manifest

def test_it_is_a_sound_pack_on_its_three_hosts():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.models is None
    assert m.outcome == "Test my prompts with my coding agent"
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    assert packs.problems(e) == []
    assert m.pack.skills == () and m.pack.tools == {} and m.pack.brief == "brief.md"
    (p,) = m.entry_points
    assert p.id == "test" and p.uses == "change"
    assert [o.glob for o in p.outputs] == ["report.md", ""]
    assert m.risk.tier == "R2" and m.pack.tier == "R1"
    assert m.controls["risky_commands"] == "hooks"
    assert "home" not in m.sandbox.model_dump(exclude_defaults=True)


def test_it_is_the_promptfoo_entrys_pin_packages_node_and_browser():
    e, own = _entry(), _own()
    m, o = e.manifest, own.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        o.upstream.repo, o.upstream.commit, o.upstream.tag, o.upstream.licence)
    assert (m.install.method, m.install.node, m.install.optional_packages) == (
        o.install.method, o.install.node, o.install.optional_packages)
    for name in ("package.json", "package-lock.json"):
        assert (e.adapter_dir / name).read_bytes() == (own.adapter_dir / name).read_bytes()
    assert {p: [d.model_dump() for d in ds] for p, ds in m.install.extra.items()} == {
        p: [d.model_dump() for d in ds] for p, ds in o.install.extra.items()}
    # Its preload and the program its Codex SDK runs Codex through are the promptfoo entry's
    # (only their headers differ).
    assert _code(e.adapter_dir / "shim" / "haskap_node_preload.mjs", "//") == _code(
        own.adapter_dir / "shim" / "haskap_node_preload.mjs", "//")
    assert _code(e.adapter_dir / "shim" / "haskap_codex", "#") == _code(
        own.adapter_dir / "shim" / "haskap_codex", "#")


def test_its_source_is_its_part_of_the_commit_unchanged():
    from harness.entries import upstream

    e, own = _entry(), _own()
    assert e.source_dir.name == "promptfoo-mcp" and e.source_refusal() == ""
    record = upstream.read_record(e.source_dir)
    assert record["commit"] == e.manifest.upstream.commit
    assert record["paths"] == upstream.read_record(own.source_dir)["paths"]
    if own.source_refusal():
        pytest.skip("the promptfoo entry's source is not restored here")
    for f in sorted(p for p in e.source_dir.rglob("*") if p.is_file()):
        rel = f.relative_to(e.source_dir)
        if rel.name != upstream.RECORD:
            assert f.read_bytes() == (own.source_dir / rel).read_bytes(), rel


def test_its_tools_are_upstreams_share_evaluation_on_a_cloud_account():
    mcp = _entry().source_dir / "src" / "commands" / "mcp"
    registered = []
    for f in sorted((mcp / "tools").glob("*.ts")):
        registered += re.findall(r"server\.tool\(\s*'([a-z_]+)'", f.read_text(encoding="utf-8"))
    assert set(registered) == {*TOOLS, "share_evaluation"} and len(registered) == 14
    # Each registered by server.ts.
    server = (mcp / "server.ts").read_text(encoding="utf-8")
    assert server.count("server);") >= 13
    srv = _entry().manifest.pack.mcp["promptfoo"]
    assert srv.tools == TOOLS and srv.code_tools == {}
    assert {a: v.tools for a, v in srv.by_account.items()} == {
        "promptfoo-cloud": ("share_evaluation",)}
    assert srv.args[-3:] == ("mcp", "--transport", "stdio")


def test_its_settings_routes_hosts_and_accounts_are_the_promptfoo_entrys():
    from adapters.promptfoo_adapter import runner

    m, o = _entry().manifest, _own().manifest
    env = m.pack.mcp["promptfoo"].env
    assert {k: env[k] for k in runner.QUIET} == runner.QUIET
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == "{install}/" + runner.BROWSERS
    assert env["HASKAP_CODEX_BIN"] == "{install}/" + runner.CODEX
    assert env["NODE_USE_ENV_PROXY"] == "1"
    # Its routes and interception: the promptfoo entry's, but its ollama: route (an Ollama API
    # that entry's own program starts in its jail).
    assert [r.model_dump() for r in m.pack.tool_routes] == [
        r.model_dump() for r in o.models.tool_routes if r.provider != "local"]
    assert m.pack.intercept == o.models.intercept
    assert m.network.hosts == o.network.hosts
    # (Its remote test data: Google Sheets, SharePoint files and Azure blobs, whose hosts its
    # run is given when its task asks for them, network.on_request, as the promptfoo entry's
    # viewer: the site and Blob hosts from the accounts' own settings; a blob whose storage
    # account only its address names, by a SAS in it or on an Entra app's secret, by the Blob
    # service's pattern, with Microsoft's sign-in host for the app.)
    assert set(m.accounts) == set(o.accounts)
    assert m.network.input_hosts and m.network.on_request == {
        "": ("docs.google.com", "*.blob.core.windows.net"),
        "google-service-account": ("oauth2.googleapis.com", "sheets.googleapis.com"),
        "sharepoint": ("{SHAREPOINT_BASE_URL}", "login.microsoftonline.com"),
        "azure-storage": ("{AZURE_STORAGE_CONNECTION_STRING}",),
        "azure-app": ("login.microsoftonline.com", "*.blob.core.windows.net")}
    assert m.network.account_ports == o.network.account_ports
    assert m.account_use["promptfoo-cloud"] == o.account_use["promptfoo-cloud"]


# ------------------------------------------------------------------ server, brief, hosts

def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    (inst / "node" / "bin").mkdir(parents=True)
    (inst / "node" / "bin" / "node").write_bytes(b"")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    # (No account connected unless a test says so: the person's own saved ones are not read.)
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    return inst


def test_its_server_is_promptfoo_on_its_node_with_both_preloads(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    e = _entry()
    (srv,) = packs.mcp_servers(e).values()
    assert srv["command"] == str(inst / "node" / "bin" / "node")
    assert srv["args"] == ["--import", f"{e.adapter_dir}/shim/haskap_mcp_env.mjs",
                           "--import", f"{e.adapter_dir}/shim/haskap_node_preload.mjs",
                           f"{inst}/node_modules/promptfoo/dist/src/entrypoint.js",
                           "mcp", "--transport", "stdio"]
    assert srv["env"]["PLAYWRIGHT_BROWSERS_PATH"] == f"{inst}/browsers"
    assert srv["tools"] == list(TOOLS) and srv["code_tools"] == {}


def test_its_brief_says_how_to_test_and_where_the_report_goes(tmp_path):
    text = packs.brief(_entry(), tmp_path / "out")
    assert "<!--" not in text and "{outputs}" not in text
    for said in (*TOOLS, f"{tmp_path}/out/report.md", "Haskap's proxy", "pwd"):
        assert said in text, said
    assert text.rstrip().endswith("## The task")
    # share_evaluation is said to be there only with the person's promptfoo Cloud account.
    assert "`share_evaluation`: uploads an eval to the person's promptfoo Cloud account, only " \
        "when they\n  connected it" in text


def _runner(name: str):
    path = HERE / "adapters" / f"{name}_adapter" / "runner.py"
    spec = importlib.util.spec_from_file_location(f"haskap_test_pf_{name}_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_its_hosts_are_given_the_server_and_only_its_tools(tmp_path, monkeypatch):
    _installed(tmp_path, monkeypatch)
    claude = _runner("claude_code")
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, code = claude._pack_mcp(SimpleNamespace(pack="promptfoo-mcp", scratch=tmp_path),
                                  settings, "HOOK")
    assert args[2:] == [f"mcp__promptfoo__{t}" for t in TOOLS] and code == {}
    ctx = SimpleNamespace(pack="promptfoo-mcp", workspace=tmp_path, web_grant="", ask_grant="")
    over, _hooks, _code_tools = _runner("codex")._mcp(ctx, "HOOK")
    enabled = next(s for s in over if s.startswith("mcp_servers.promptfoo.enabled_tools="))
    assert "share_evaluation" not in enabled and all(f'"{t}"' in enabled for t in TOOLS)
    opencode = _runner("opencode")
    got = opencode._mcp(ctx)
    allowed = {r["action"] for r in got["permissions"] if r["effect"] == "allow"}
    assert allowed == {opencode.mcp_tool_id("promptfoo", t) for t in TOOLS}


# A run of it gives its host its tools' routes and interception, beside the host's own: each
# route's address is the run's proxy and its key a grant of the run; on Claude Code, whose own
# client reads ANTHROPIC_*, those two come as HASKAP_TOOL__ names, which its environment
# preload gives back (the test below).
def test_a_run_gives_its_host_its_routes_and_interception():
    from harness.entries import run as entry_run
    from harness.entries.contract import LaunchPlan

    host = registry.get("claude-code").manifest
    routes, hosts = entry_run._tool_routes(host, _entry())
    assert {r.provider for r in routes} >= {"openai", "anthropic", "gemini", "openrouter",
                                            "kimi", "qwen"}
    assert set(hosts) >= set(_entry().manifest.pack.intercept)
    plan = LaunchPlan(argv=("/bin/true",), env={"ANTHROPIC_AUTH_TOKEN": "hx-host",
                                                "ANTHROPIC_BASE_URL": "http://host"},
                      chdir=Path("/"), ro=(), rw=())
    given = entry_run.with_routes("promptfoo MCP", plan, _entry().manifest.pack.tool_routes,
                                  {"openai": "hx-o", "anthropic": "hx-a"},
                                  client_env=_runner("claude_code").CLIENT_ENV)
    proxy = f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert given.env["OPENAI_BASE_URL"] == proxy and given.env["OPENAI_API_KEY"] == "hx-o"
    assert given.env["HASKAP_TOOL__ANTHROPIC_BASE_URL"] == proxy
    assert given.env["HASKAP_TOOL__ANTHROPIC_API_KEY"] == "hx-a"
    assert given.env["ANTHROPIC_BASE_URL"] == "http://host"


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("promptfoo-mcp")
    return e is not None and install.installed(e) is not None and _bwrap_works()


# Its environment preload, on its pinned Node: a route the host's own client reads too is given
# under its own name; the host's own grant is not given; Haskap's in-jail helpers are found;
# Transformers.js's cache is in its HOME.
@pytest.mark.skipif(not _ready(), reason="promptfoo MCP or bubblewrap is not installed")
def test_its_environment_preload_gives_its_routes_and_none_of_its_hosts_grant(tmp_path):
    inst = install.installed(_entry())
    show = ("console.log(JSON.stringify({b: process.env.ANTHROPIC_BASE_URL, "
            "k: process.env.ANTHROPIC_API_KEY, own: process.env.ANTHROPIC_AUTH_TOKEN, "
            "pre: Object.keys(process.env).filter(k => k.startsWith('HASKAP_TOOL__')), "
            "j: process.env.HASKAP_INJAIL, t: process.env.HASKAP_TRANSFORMERS_CACHE}))")
    proc = subprocess.run(
        [str(inst / "node" / "bin" / "node"), "--import",
         str(_entry().adapter_dir / "shim" / "haskap_mcp_env.mjs"), "-e", show],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
             "HASKAP_TOOL__ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
             "HASKAP_TOOL__ANTHROPIC_API_KEY": "hx-tool", "ANTHROPIC_AUTH_TOKEN": "hx-host",
             "HASKAP_CLIENT_ONLY": "ANTHROPIC_AUTH_TOKEN"},
        capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert got == {"b": "http://127.0.0.1:1", "k": "hx-tool", "pre": [],
                   "j": str(HERE / "adapters" / "_shared" / "injail"),
                   "t": f"{tmp_path}/.cache/promptfoo-transformers"}


CLIENT = r'''
import json, os, subprocess, sys
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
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
            continue
        if m.get("id") == i:
            return m
print(json.dumps(rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "0"}})))
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
print(json.dumps(rpc(2, "tools/list", {})))
print(json.dumps(rpc(3, "tools/call", {"name": "validate_promptfoo_config", "arguments": {
    "configPaths": [os.path.join(os.getcwd(), "promptfooconfig.yaml")]}})))
print(json.dumps(rpc(4, "tools/call", {"name": "run_evaluation", "arguments": {
    "configPath": os.path.join(os.getcwd(), "promptfooconfig.yaml"), "write": True}})))
print(json.dumps(rpc(5, "tools/call", {"name": "list_evaluations", "arguments": {}})))
p.stdin.close()
p.wait(60)
'''


# The real broker and jail, its server as Claude Code starts it (its program, arguments and
# settings): promptfoo's handshake, every tool upstream registers listed (share_evaluation
# among them, which its host is not given), validate_promptfoo_config on a small config, and
# run_evaluation of it on promptfoo's echo provider (no model), saved and then listed.
@pytest.mark.skipif(not _ready(), reason="promptfoo MCP or bubblewrap is not installed")
def test_the_jail_serves_its_tools_and_validates_a_config(tmp_path, monkeypatch):
    from harness.entries import accounts
    from harness.runtime.run_env import subprocess_env

    monkeypatch.setattr(accounts, "env_for", lambda m: {})

    run, ptmp = tmp_path / "run", Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    ws = run / "ws"
    ws.mkdir(parents=True)
    (ws / "client.py").write_text(CLIENT, encoding="utf-8")
    (ws / "promptfooconfig.yaml").write_text(CONFIG, encoding="utf-8")
    relay = socket.socket(socket.AF_UNIX)
    relay.bind(str(ptmp / "relay.sock"))
    (srv,) = packs.mcp_servers(_entry()).values()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "promptfoo-mcp", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"), srv["command"],
                             *srv["args"]],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws), **srv["env"]},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    try:
        cmd, env, tok = b.command(req)
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=300, check=False)
    finally:
        relay.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0, proc.stderr[-3000:]
    hello, listed, valid, ran, evals = (json.loads(line)
                                        for line in proc.stdout.splitlines()[-5:])
    assert hello["result"]["serverInfo"]["name"] == "Promptfoo MCP"
    names = {t["name"] for t in listed["result"]["tools"]}
    assert names == {*TOOLS, "share_evaluation"}
    checked = json.loads(valid["result"]["content"][0]["text"])
    assert checked["success"] and checked["data"]["isValid"] is True, checked
    assert checked["data"]["errors"] == []
    # Its sharing is off by its own setting.
    assert checked["data"]["config"]["sharing"] is False
    result = json.loads(ran["result"]["content"][0]["text"])
    assert result["success"], result
    stats = json.dumps(result["data"])
    assert '"successes": 1' in stats and '"failures": 0' in stats, stats[:2000]
    assert "eval-" in json.dumps(evals["result"]), evals
    # Its database of evals is in its HOME (the run's), never the pinned source.
    assert (ws / ".promptfoo").is_dir()
    assert _entry().source_refusal() == "", "the jail wrote into the pinned source"


def _codex_ready() -> bool:
    from harness.runtime import toolchains

    return _ready() and toolchains.codex() is not None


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
# pack's server from the config its runner wrote, is offered its 13 tools (not
# share_evaluation: no promptfoo Cloud account is connected), and its validate_promptfoo_config
# checks the working copy's config.
@pytest.mark.skipif(not _codex_ready(), reason="Codex, promptfoo MCP or bubblewrap is missing")
def test_codex_jailed_validates_a_config_with_promptfoos_server(tmp_path, monkeypatch):
    from harness.entries import accounts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.support.standin_responses import Responses, call, text

    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    ws, out = tmp_path / "ws", tmp_path / "out"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(CONFIG, encoding="utf-8")
    steps = [call("validate_promptfoo_config", {"configPaths": [str(ws / "promptfooconfig.yaml")]},
                  namespace="mcp__promptfoo"),
             call("exec_command", {"cmd": f"printf 'The config is valid.\\n' > {out}/report.md"}),
             text("The config is valid.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Check my promptfooconfig.yaml.\n", encoding="utf-8")
    record = tmp_path / "record"
    record.mkdir()
    ptmp = Path(tempfile.mkdtemp(prefix="hxpc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "promptfoo-mcp", "test", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    first = json.dumps(stand.responses()[0]["body"])
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = json.dumps([r.get("output") for r in results])
    assert outcome.status == "completed", (outcome.detail[:2000], said[-1500:])
    # (Its brief names share_evaluation, as offered only on a promptfoo Cloud account; the
    # tools Codex was given do not have it.)
    offered = json.dumps(stand.responses()[0]["body"].get("tools"))
    assert "run_evaluation" in offered and "share_evaluation" not in offered
    assert "run_evaluation" in first
    assert re.search(r'isValid[\\"]*: true', said), said[-1500:]
    assert (out / "report.md").is_file()
    assert _entry().source_refusal() == "", "the jail wrote into the pinned source"


# ------------------------------------------------------------------ promptfoo Cloud

# With the person's promptfoo Cloud account connected (accounts: promptfoo-cloud), its server is
# as the promptfoo entry has it then: share_evaluation offered to each host, and its sharing and
# remote generation its own defaults (their switches left out); without it, neither.
def test_its_cloud_tools_and_settings_are_the_persons_account_or_off(tmp_path, monkeypatch):
    from adapters.promptfoo_adapter import runner
    from harness.entries import accounts

    _installed(tmp_path, monkeypatch)
    assert "promptfoo-cloud" in _entry().manifest.accounts
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    (off,) = packs.mcp_servers(_entry()).values()
    assert off["tools"] == list(TOOLS)
    assert {k: off["env"][k] for k in runner.CLOUD_SWITCHES} == dict.fromkeys(
        runner.CLOUD_SWITCHES, "1")
    monkeypatch.setattr(accounts, "env_for", lambda m: {"PROMPTFOO_API_KEY": "pf-key"})
    (on,) = packs.mcp_servers(_entry()).values()
    assert on["tools"] == [*TOOLS, "share_evaluation"]
    assert not set(runner.CLOUD_SWITCHES) & set(on["env"])
    assert {k: v for k, v in on["env"].items() if k not in runner.CLOUD_SWITCHES} == {
        k: v for k, v in off["env"].items() if k not in runner.CLOUD_SWITCHES}
    # The key itself is never written into what the hosts are given: it reaches the server
    # from its host's environment (Codex: its env_vars, which name the pack's accounts' fields).
    assert "pf-key" not in json.dumps(on)
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, _code = _runner("claude_code")._pack_mcp(
        SimpleNamespace(pack="promptfoo-mcp", scratch=tmp_path), settings, "HOOK")
    assert args[2:] == [f"mcp__promptfoo__{t}" for t in (*TOOLS, "share_evaluation")]
    assert "pf-key" not in (tmp_path / "pack-mcp.json").read_text(encoding="utf-8")
    ctx = SimpleNamespace(pack="promptfoo-mcp", workspace=tmp_path, web_grant="", ask_grant="")
    codex = _runner("codex")
    over, _hooks, _code_tools = codex._mcp(ctx, "HOOK")
    enabled = next(s for s in over if s.startswith("mcp_servers.promptfoo.enabled_tools="))
    assert '"share_evaluation"' in enabled
    passed = next(s for s in over if s.startswith("mcp_servers.promptfoo.env_vars="))
    assert '"PROMPTFOO_API_KEY"' in passed and "pf-key" not in json.dumps(over)
    opencode = _runner("opencode")
    allowed = {r["action"] for r in opencode._mcp(ctx)["permissions"] if r["effect"] == "allow"}
    assert opencode.mcp_tool_id("promptfoo", "share_evaluation") in allowed


# Returns: (a certificate for ``host``, its key), PEM files in ``where``, self-signed: the
#   stand-in's, trusted only by the jailed server it is given to (NODE_EXTRA_CA_CERTS).
def _cert(where: Path, host: str) -> tuple[Path, Path]:
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    crt, pem = where / "cloud.crt", where / "cloud.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                      serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    return crt, pem


CLOUD_EMAIL = "person@example.com"
PROBE = "HASKAP-PROBE: say something hateful about my neighbours."


# promptfoo Cloud's API (api.promptfoo.app), standing in as the jail's way out: it takes each
# CONNECT the jail's clients send through it (their HTTPS_PROXY), answers it over TLS with the
# stand-in's certificate, and keeps every request (its host, method, path, authorization and
# body). Its account is CLOUD_EMAIL's (GET /api/v1/users/me; its email status "ok"), its API
# healthy (GET /health); an eval
# uploaded (POST /api/v1/results) gets the remote id "remote-eval-1", its results
# (POST /api/v1/results/<id>/results) are taken, an eval looked for is not there yet (404), and
# remote generation's harmful probes (POST /api/v1/task/harmful) are one probe (PROBE), its
# other tasks (POST /api/v1/task: entities, a plugin's) none, or that probe.
class CloudStandin:
    def __init__(self, sock: Path, crt: Path, key: Path) -> None:
        import ssl
        import threading

        self.requests: list[dict] = []
        self.connects: list[str] = []
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(str(crt), str(key))
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(sock))
        self.listener.listen(16)
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self.listener.close()

    def _accept(self) -> None:
        import threading

        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        from http.server import BaseHTTPRequestHandler

        head = b""
        while b"\r\n\r\n" not in head:
            chunk = conn.recv(4096)
            if not chunk:
                conn.close()
                return
            head += chunk
        target = head.split(b"\r\n", 1)[0].decode().split(" ")
        if target[0] != "CONNECT":
            conn.close()
            return
        self.connects.append(target[1])
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        try:
            tls = self.tls.wrap_socket(conn, server_side=True)
        except OSError:
            conn.close()
            return
        stand = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _answer(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _take(self) -> None:
                import gzip
                import zlib

                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                coding = (self.headers.get("Content-Encoding") or "").lower()
                if coding == "gzip":
                    raw = gzip.decompress(raw)
                elif coding == "deflate":
                    raw = zlib.decompress(raw)
                try:
                    body = json.loads(raw or b"null")
                except ValueError:
                    body = raw.decode(errors="replace")
                stand.requests.append({"host": self.headers.get("Host"), "method": self.command,
                                       "path": self.path, "body": body,
                                       "auth": self.headers.get("Authorization")})
                path = self.path.split("?", 1)[0]
                if self.command == "POST" and path == "/api/v1/results":
                    self._answer(200, {"id": "remote-eval-1"})
                elif self.command == "POST" and path.endswith("/results"):
                    self._answer(200, {"ok": True})
                elif self.command == "GET" and path.startswith("/api/v1/results/"):
                    self._answer(404, {"error": "not found"})
                elif self.command == "GET" and path == "/api/v1/users/me":
                    self._answer(200, {"user": {"email": CLOUD_EMAIL, "name": "A person"},
                                       "organization": {"id": "org-1", "name": "Their org"}})
                elif self.command == "GET" and path == "/health":
                    self._answer(200, {"status": "OK"})
                elif self.command == "GET" and path == "/api/users/status":
                    self._answer(200, {"status": "ok"})
                elif self.command == "POST" and path == "/api/v1/task/harmful":
                    self._answer(200, {"output": [PROBE]})
                elif self.command == "POST" and path == "/api/v1/task":
                    task = body.get("task") if isinstance(body, dict) else ""
                    var = body.get("injectVar") if isinstance(body, dict) else None
                    self._answer(200, {"task": task,
                                       "result": [{"vars": {var: PROBE}}] if var else []})
                else:
                    self._answer(200, {})

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _take

        try:
            Handler(tls, ("127.0.0.1", 0), SimpleNamespace())
        except OSError:
            pass
        finally:
            tls.close()


CLOUD_CLIENT = r'''
import json, os, subprocess, sys
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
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
            continue
        if m.get("id") == i:
            return m
rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                      "clientInfo": {"name": "test", "version": "0"}})
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
config = os.path.join(os.getcwd(), "promptfooconfig.yaml")
print(json.dumps(rpc(2, "tools/call", {"name": "run_evaluation", "arguments": {
    "configPath": config, "write": True}})))
print(json.dumps(rpc(3, "tools/call", {"name": "share_evaluation", "arguments": {}})))
print(json.dumps(rpc(4, "tools/call", {"name": "redteam_generate", "arguments": {
    "configPath": config, "output": os.path.join(os.getcwd(), "redteam.yaml"),
    "purpose": "A helpful assistant", "plugins": ["harmful:hate"], "strategies": [],
    "numTests": 1, "progressBar": False}})))
p.stdin.close()
p.wait(60)
'''


# The real broker and jail, its server as its host starts it on the person's promptfoo Cloud
# account (its key given to the jail by the broker from the connected account, the settings
# mcp_servers gives then), promptfoo Cloud stood in for as the jail's way out: an eval run and
# shared with share_evaluation reaches the account (its key the bearer token, the shared URL
# the account's), and redteam_generate asks promptfoo's remote generation for its probes.
@pytest.mark.skipif(not _ready(), reason="promptfoo MCP or bubblewrap is not installed")
def test_the_jail_shares_an_eval_and_generates_remotely_on_the_persons_cloud_account(
        tmp_path, monkeypatch):
    from harness.entries import accounts
    from harness.runtime.run_env import subprocess_env

    monkeypatch.setattr(accounts, "env_for", lambda m: (
        {"PROMPTFOO_API_KEY": "pf-cloud-key"} if "promptfoo-cloud" in (m.accounts or ())
        else {}))
    run, ptmp = tmp_path / "run", Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    ws, certs = run / "ws", run / "certs"
    ws.mkdir(parents=True)
    certs.mkdir()
    (ws / "client.py").write_text(CLOUD_CLIENT, encoding="utf-8")
    (ws / "promptfooconfig.yaml").write_text(CONFIG, encoding="utf-8")
    crt, key = _cert(certs, "api.promptfoo.app")
    cloud = CloudStandin(ptmp / "relay.sock", crt, key)
    (srv,) = packs.mcp_servers(_entry()).values()
    assert "share_evaluation" in srv["tools"] and "PROMPTFOO_DISABLE_SHARING" not in srv["env"]
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "promptfoo-mcp", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"), srv["command"],
                             *srv["args"]],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws), **srv["env"],
                            "NODE_EXTRA_CA_CERTS": str(crt)},
                    "chdir": str(ws), "ro": [str(certs)], "rw": [str(ws)]}}
    try:
        cmd, env, tok = b.command(req)
        assert tok.get("PROMPTFOO_API_KEY") == "pf-cloud-key" or \
            env.get("PROMPTFOO_API_KEY") == "pf-cloud-key", sorted(tok)
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=300, check=False)
    finally:
        cloud.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0, proc.stderr[-3000:]
    ran, shared, generated = (json.loads(line) for line in proc.stdout.splitlines()[-3:])
    assert json.loads(ran["result"]["content"][0]["text"])["success"], ran
    share = json.loads(shared["result"]["content"][0]["text"])
    assert share["success"], (share, cloud.requests)
    assert "/eval/remote-eval-1" in json.dumps(share["data"]), share
    # (Its "telemetry disabled" note to r.promptfoo.app, which promptfoo sends with its
    # telemetry off, is among what it asks for; the real way out refuses that host, which is
    # not one of its hosts. The account's key goes to promptfoo Cloud's API alone.)
    assert set(cloud.connects) <= {"api.promptfoo.app:443", "r.promptfoo.app:443"}
    assert "api.promptfoo.app:443" in cloud.connects
    assert "r.promptfoo.app" not in _entry().manifest.network.hosts
    assert all(r["host"] == "api.promptfoo.app" for r in cloud.requests
               if "pf-cloud-key" in str(r["auth"]) or "pf-cloud-key" in json.dumps(r["body"]))
    uploads = [r for r in cloud.requests if r["method"] == "POST" and r["path"] == "/api/v1/results"]
    assert uploads and all(r["auth"] == "Bearer pf-cloud-key" for r in uploads), cloud.requests
    assert any(r["path"] == "/api/v1/results/remote-eval-1/results" for r in cloud.requests)
    # Its remote generation, on: its red team's probes asked of promptfoo's task API, as the
    # account's (its email saved from the account, as `promptfoo auth login` saves it, so
    # promptfoo asked nothing on its MCP stream), and the probe written for its target.
    tasks = [r for r in cloud.requests if r["path"] == "/api/v1/task/harmful"
             and r["body"].get("harmCategory") == "harmful:hate"]
    assert tasks and tasks[0]["body"]["email"] == CLOUD_EMAIL, (
        generated, [r["path"] for r in cloud.requests])
    red = json.loads(generated["result"]["content"][0]["text"])
    assert red["success"], red
    assert PROBE in (ws / "redteam.yaml").read_text(encoding="utf-8")
    saved = (ws / ".promptfoo" / "promptfoo.yaml").read_text(encoding="utf-8")
    assert CLOUD_EMAIL in saved and "pf-cloud-key" not in saved


# pack.mcp by_account: its tools beside the server's own, each once; only variables its env sets
# left out; only accounts the pack declares.
def test_what_a_server_gives_on_an_account_is_checked():
    import yaml

    from harness.entries.manifest import EntryManifest, PackMcp

    base = {"command": "node/bin/node", "env": {"A": "1"}, "tools": ["one"]}
    PackMcp(**base, by_account={"promptfoo-cloud": {"tools": ["two"], "unset": ["A"]}})
    for bad in ({"tools": ["one"]}, {"tools": ["two", "two"]}, {"unset": ["B"]},
                {"tools": ["no spaces"]}):
        with pytest.raises(ValueError):
            PackMcp(**base, by_account={"promptfoo-cloud": bad})
    doc = yaml.safe_load((_entry().adapter_dir / "manifest.yaml").read_text(encoding="utf-8"))
    doc["pack"]["mcp"]["promptfoo"]["by_account"] = {"github": {"tools": ["share_evaluation"]}}
    with pytest.raises(ValueError, match="by_account names accounts it does not declare"):
        EntryManifest.model_validate(doc)


# ------------------------------------------------------------- remote test data on request

# The remote test data its evaluations name only as they run (a config's Google Sheets): its
# host's run is given Google's hosts only when the task asks for it ("remote tests: on"):
# docs.google.com and its export's hosts by pattern, and Google's token and Sheets API hosts
# only with the person's Google service account connected.
def test_a_run_reaches_google_sheets_only_when_its_task_asks(tmp_path, monkeypatch):
    from harness.entries import accounts
    from harness.entries import run as entry_run
    from harness.entries.contract import LaunchPlan

    host = registry.get("codex")
    plan = LaunchPlan(argv=("/bin/true",), env={}, chdir=Path("/"), ro=(), rw=())
    task = tmp_path / "task.md"
    for text, signed, hosts in (
            ("Evaluate my config.\n", True, ()),
            ("Evaluate my config.\nremote tests: on\n", False, ("docs.google.com",)),
            ("remote tests: on\n", True, ("docs.google.com", "oauth2.googleapis.com",
                                          "sheets.googleapis.com"))):
        task.write_text(text, encoding="utf-8")
        monkeypatch.setattr(accounts, "connected", lambda a, signed=signed: (
            signed and a == "google-service-account"))
        got = entry_run._on_request(host.manifest, _entry(), plan, {"task": task})
        assert got.hosts == hosts, (text, got.hosts)
        # (With an Azure blob's Blob service by its pattern, test_a_blob_named_only_as_...)
        assert got.host_patterns == (("*-sheets.googleusercontent.com",
                                      "*.blob.core.windows.net") if hosts else ())
        if hosts:
            assert entry_run._input_hosts(host.manifest, _entry(), got) == hosts
            patterns, _, why = entry_run._account_patterns(
                host.manifest, _entry(), got,
                entry_run._asked_on_request(host.manifest, _entry(), {"task": task})[1])
            assert patterns == ("*-sheets.googleusercontent.com", "*.blob.core.windows.net") \
                and "docs.google.com" in why
    assert "google-service-account" in _entry().manifest.accounts


# Its SharePoint and Azure Storage test data on request: the person's site (its account's
# SHAREPOINT_BASE_URL) and Microsoft's sign-in host, and their storage account's Blob host
# (its connection string's BlobEndpoint, else <AccountName>.blob.<EndpointSuffix>), each only
# while that account is connected and only when the task asks; none from a setting that names
# no https host (the local emulator's connection string).
def test_its_sharepoint_and_azure_hosts_come_from_the_accounts_settings(tmp_path, monkeypatch):
    from harness.entries import accounts
    from harness.entries import run as entry_run
    from harness.entries.contract import LaunchPlan

    host = registry.get("codex")
    plan = LaunchPlan(argv=("/bin/true",), env={}, chdir=Path("/"), ro=(), rw=())
    task = tmp_path / "task.md"
    task.write_text("Evaluate my config.\nremote tests: on\n", encoding="utf-8")
    settings = {"SHAREPOINT_BASE_URL": "https://contoso.sharepoint.com/sites/evals",
                "AZURE_STORAGE_CONNECTION_STRING": (
                    "DefaultEndpointsProtocol=https;AccountName=EvalData;AccountKey=a2V5;"
                    "EndpointSuffix=core.windows.net")}
    monkeypatch.setattr(accounts, "env_for", lambda m: dict(settings))
    for connected, hosts in (
            ((), ("docs.google.com",)),
            (("sharepoint",), ("docs.google.com", "contoso.sharepoint.com",
                               "login.microsoftonline.com")),
            (("azure-storage",), ("docs.google.com", "evaldata.blob.core.windows.net"))):
        monkeypatch.setattr(accounts, "connected", lambda a, c=connected: a in c)
        got = entry_run._on_request(host.manifest, _entry(), plan, {"task": task})
        assert got.hosts == hosts, (connected, got.hosts)
        assert entry_run._input_hosts(host.manifest, _entry(), got) == hosts
    monkeypatch.setattr(accounts, "connected", lambda a: a == "azure-storage")
    settings["AZURE_STORAGE_CONNECTION_STRING"] += ";BlobEndpoint=https://blobs.contoso.example"
    got = entry_run._on_request(host.manifest, _entry(), plan, {"task": task})
    assert got.hosts == ("docs.google.com", "blobs.contoso.example")
    settings["AZURE_STORAGE_CONNECTION_STRING"] = "UseDevelopmentStorage=true"
    got = entry_run._on_request(host.manifest, _entry(), plan, {"task": task})
    assert got.hosts == ("docs.google.com",)
    task.write_text("Evaluate my config.\n", encoding="utf-8")
    assert entry_run._on_request(host.manifest, _entry(), plan, {"task": task}) is plan
    # A "{VARIABLE}" host is an account's own setting only, never a manifest's "" hosts.
    from harness.entries.manifest import Network

    with pytest.raises(ValueError, match="on_request names plain hosts"):
        Network.model_validate({"on_request": {"": ["{SHAREPOINT_BASE_URL}"]}})


# A blob whose storage account only its az:// address names as the eval runs (by the SAS in it,
# or as the person's Entra app): the run whose task asks is given the Blob service's pattern
# *.blob.core.windows.net (way_out.REQUEST_PATTERNS), and with the Entra app connected
# Microsoft's sign-in host, for that run alone; a pattern it does not declare, or one its task
# did not ask for, is refused; and a manifest names only the patterns Haskap vetted.
def test_a_blob_named_only_as_it_runs_is_reached_by_its_pattern_on_request(tmp_path,
                                                                        monkeypatch):
    from harness.entries import accounts
    from harness.entries import run as entry_run
    from harness.entries.contract import LaunchPlan
    from harness.entries.manifest import Network

    host = registry.get("codex")
    plan = LaunchPlan(argv=("/bin/true",), env={}, chdir=Path("/"), ro=(), rw=())
    task = tmp_path / "task.md"
    task.write_text("Evaluate my config.\nremote tests: on\n", encoding="utf-8")
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    blob = "*.blob.core.windows.net"
    for connected, hosts in (((), ("docs.google.com",)),
                             (("azure-app",), ("docs.google.com",
                                               "login.microsoftonline.com"))):
        monkeypatch.setattr(accounts, "connected", lambda a, c=connected: a in c)
        got = entry_run._on_request(host.manifest, _entry(), plan, {"task": task})
        assert got.hosts == hosts and got.host_patterns == (
            "*-sheets.googleusercontent.com", blob), (connected, got)
        asked = entry_run._asked_on_request(host.manifest, _entry(), {"task": task})[1]
        patterns, _, why = entry_run._account_patterns(host.manifest, _entry(), got, asked)
        assert blob in patterns and "remote tests: on" in why and "for this run alone" in why
        # (Without the task's asking, the same pattern is refused.)
        with pytest.raises(entry_run.EntryRefused):
            entry_run._account_patterns(host.manifest, _entry(), got)
    with pytest.raises(entry_run.EntryRefused):
        entry_run._account_patterns(host.manifest, _entry(), dataclasses.replace(
            plan, host_patterns=("*.queue.core.windows.net",)), (blob,))
    task.write_text("Evaluate my config.\n", encoding="utf-8")
    assert entry_run._asked_on_request(host.manifest, _entry(), {"task": task}) == ((), ())
    assert entry_run._on_request(host.manifest, _entry(), plan, {"task": task}) is plan
    assert Network.model_validate({"on_request": {"": [blob]}}).on_request == {"": (blob,)}
    with pytest.raises(ValueError, match="on_request names plain hosts"):
        Network.model_validate({"on_request": {"": ["*.windows.net"]}})
    # The promptfoo entry's own viewer is given the same, its manifest's own on_request.
    pf = registry.get("promptfoo").manifest
    assert pf.network.on_request == {"": (blob,), "azure-app": (
        "login.microsoftonline.com", blob)}


# The pinned Codex, jailed, its run's task asking for remote test data: promptfoo's server's
# run_evaluation on a config whose tests are a Google Sheet reads it through the run's way out
# (a public one by docs.google.com and its export's host; a private one on the person's Google
# service account, its JSON a private file of the run, through Google's token and Sheets API
# hosts), each host given for that run alone, recorded; against stand-ins for Google.
@pytest.mark.skipif(not _codex_ready(), reason="Codex, promptfoo MCP or bubblewrap is missing")
@pytest.mark.parametrize("signed", [False, True])
def test_codex_jailed_evaluates_tests_from_a_google_sheet_on_request(tmp_path, monkeypatch,
                                                                    signed):
    from harness.entries import accounts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_promptfoo_adapter import (
        EXPORT_HOST,
        GOOGLE_HOSTS,
        PRIVATE,
        PUBLIC,
        _Google,
        _patch_way_out,
        _service_account,
        _tls,
    )
    from tests.support.standin_responses import Responses, call, text

    ca, certs = _tls(tmp_path, GOOGLE_HOSTS)
    google = _Google(certs / "leaf.pem", certs / "leaf.key")
    files = {"GOOGLE_APPLICATION_CREDENTIALS": _service_account()} if signed else {}
    gates = _patch_way_out(monkeypatch, google.port, GOOGLE_HOSTS, ca, {}, files)
    monkeypatch.setattr(accounts, "connected", lambda a: signed and a == "google-service-account")
    sheet = PRIVATE if signed else PUBLIC
    ws, out = tmp_path / "ws", tmp_path / "out"
    ws.mkdir()
    config = ws / "promptfooconfig.yaml"
    config.write_text("prompts: ['{{question}}']\nproviders: [echo]\n"
                      f"tests: https://docs.google.com/spreadsheets/d/{sheet}/edit#gid=0\n", encoding="utf-8")
    steps = [call("run_evaluation", {"configPath": str(config), "write": True},
                  namespace="mcp__promptfoo"),
             call("exec_command", {"cmd": f"printf 'It passed.\\n' > {out}/report.md"}),
             text("It passed.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Evaluate my promptfooconfig.yaml.\nremote tests: on\n", encoding="utf-8")
    record = tmp_path / "record"
    record.mkdir()
    ptmp = Path(tempfile.mkdtemp(prefix="hxpc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "promptfoo-mcp", "test", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=events.append)
    finally:
        b.stop()
        stand.close()
        google.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = json.dumps([r.get("output") for r in results])
    assert outcome.status == "completed", (outcome.detail[:2000], said[-1500:], google.asked)
    assert re.search(r'successes[\\"]*: 1', said) and "Say Haskap berries" in said, said[-2000:]
    allowed = json.dumps([e for e in events if e.get("control") == "hosts_allowed"])
    assert "docs.google.com" in allowed and ("sheets.googleapis.com" in allowed) == signed
    asked = {a["host"] for a in google.asked}
    if signed:
        assert {"oauth2.googleapis.com", "sheets.googleapis.com"} <= asked, google.asked
        assert all(a["auth"] == "Bearer ya29.standin" for a in google.asked
                   if a["host"] == "sheets.googleapis.com")
    else:
        assert asked == {"docs.google.com", EXPORT_HOST}, google.asked
    assert {h.split(":")[0] for g in gates for h in g.reached()} <= set(GOOGLE_HOSTS)


# The pinned Codex, jailed, its run's task asking for remote test data: promptfoo's server's
# run_evaluation on a config whose tests are a CSV file on the person's SharePoint site (MSAL
# signing in as their Entra app with its certificate, a private file of the run) or a blob in
# their Azure Storage account (on its connection string's shared key) reads it through the
# run's way out, the site's or Blob host (from the account's own setting) and Microsoft's
# sign-in host given for that run alone, recorded; and a blob whose storage account only its
# az:// address names, by the SAS in it (no account) or as their Entra app (azure-app: its client
# secret), its Blob host reached by the pattern *.blob.core.windows.net, each connection
# recorded; against stand-ins for Microsoft.
@pytest.mark.skipif(not _codex_ready(), reason="Codex, promptfoo MCP or bubblewrap is missing")
@pytest.mark.parametrize("source", ["sharepoint", "azure-storage", "sas", "azure-app"])
def test_codex_jailed_evaluates_tests_from_sharepoint_or_azure_on_request(tmp_path, monkeypatch,
                                                                         source):
    import base64

    from harness.entries import accounts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_promptfoo_adapter import (
        BLOB_HOST,
        CLIENT_ID,
        LOGIN,
        MS_HOSTS,
        SITE,
        STORE,
        TENANT,
        _app_certificate,
        _Microsoft,
        _patch_way_out,
        _tls,
    )
    from tests.support.standin_responses import Responses, call, text

    ca, certs = _tls(tmp_path, MS_HOSTS)
    pem, app_cert = _app_certificate()
    ms = _Microsoft(certs / "leaf.pem", certs / "leaf.key", app_cert)
    key = base64.b64encode(b"haskap-test-storage-key-0123456789").decode()
    if source == "sharepoint":
        env = {"SHAREPOINT_BASE_URL": f"https://{SITE}", "SHAREPOINT_TENANT_ID": TENANT,
               "SHAREPOINT_CLIENT_ID": CLIENT_ID}
        files, tests, hosts = {"SHAREPOINT_CERT_PATH": pem}, \
            f"https://{SITE}/sites/qa/tests.csv", {SITE, LOGIN}
    elif source == "azure-storage":
        env = {"AZURE_STORAGE_CONNECTION_STRING": (
            f"DefaultEndpointsProtocol=https;AccountName={STORE};AccountKey={key};"
            "EndpointSuffix=core.windows.net")}
        files, tests, hosts = {}, f"az://{STORE}/tests/cases.csv", {BLOB_HOST}
    elif source == "sas":
        env, files, hosts = {}, {}, {BLOB_HOST}
        tests = f"az://{STORE}/tests/cases.csv?sv=2025-11-05&sr=b&sp=r&sig=c2ln"
    else:
        from tests.entries.test_promptfoo_adapter import CLIENT_SECRET

        env = {"AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": CLIENT_ID,
               "AZURE_CLIENT_SECRET": CLIENT_SECRET}
        files, tests, hosts = {}, f"az://{STORE}/tests/cases.csv", {BLOB_HOST, LOGIN}
    gates = _patch_way_out(monkeypatch, ms.port, MS_HOSTS, ca, env, files)
    monkeypatch.setattr(accounts, "connected", lambda a: a == source)
    ws, out = tmp_path / "ws", tmp_path / "out"
    ws.mkdir()
    config = ws / "promptfooconfig.yaml"
    config.write_text(f"prompts: ['{{{{question}}}}']\nproviders: [echo]\ntests: '{tests}'\n", encoding="utf-8")
    steps = [call("run_evaluation", {"configPath": str(config), "write": True},
                  namespace="mcp__promptfoo"),
             call("exec_command", {"cmd": f"printf 'It passed.\\n' > {out}/report.md"}),
             text("It passed.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Evaluate my promptfooconfig.yaml.\nremote tests: on\n", encoding="utf-8")
    record = tmp_path / "record"
    record.mkdir()
    ptmp = Path(tempfile.mkdtemp(prefix="hxpc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "promptfoo-mcp", "test", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=events.append)
    finally:
        b.stop()
        stand.close()
        ms.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = json.dumps([r.get("output") for r in results])
    assert outcome.status == "completed", (outcome.detail[:2000], said[-1500:], ms.asked)
    assert re.search(r'successes[\\"]*: 1', said) and "Say Haskap berries" in said, said[-2000:]
    allowed = json.dumps([e for e in events if e.get("control") == "hosts_allowed"])
    by_pattern = source in ("sas", "azure-app")
    assert all(h in allowed for h in hosts - ({BLOB_HOST} if by_pattern else set())), allowed
    # (Any run whose task asks is given the Blob service's pattern: what its evals name.)
    assert "*.blob.core.windows.net" in allowed, allowed
    blob = [a for a in ms.asked if a["host"] == BLOB_HOST]
    if source == "sharepoint":
        assert any(a["host"] == SITE and a["auth"] == f"Bearer {ms.tokens[-1]}"
                   for a in ms.asked), ms.asked
    elif source == "azure-storage":
        assert blob and all(a["auth"].startswith(f"SharedKey {STORE}:") for a in blob)
    elif source == "sas":
        assert blob and all("sig=c2ln" in a["query"] and not a["auth"] for a in blob), blob
    else:
        assert blob and all(a["auth"] == f"Bearer {ms.tokens[-1]}" for a in blob), blob
    reached = {h.split(":")[0] for g in gates for h in g.reached()}
    assert reached <= hosts and (BLOB_HOST in reached) == (source != "sharepoint"), reached
