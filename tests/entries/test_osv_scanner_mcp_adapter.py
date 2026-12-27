# tests/entries/test_osv_scanner_mcp_adapter.py
# Purpose: Checks OSV-Scanner's agent mode (its entry point audit: "Prioritise my dependencies'
#   known vulnerabilities"): the osv-scanner entry's pack, which gives its host agent (Claude
#   Code, Codex or OpenCode) OSV-Scanner's own MCP server (`osv-scanner experimental-mcp`,
#   stdio) from the entry's own pinned v2.7.0 release. Its manifest (one entry with the
#   scanner's own entry points; its hosts' controls on audit, its own elsewhere; R1); its
#   server named with exactly the tools upstream's
#   command.go registers and none that runs code; its brief; Claude Code, Codex and OpenCode
#   given the server with only those tools; a run giving its host's way out exactly
#   OSV-Scanner's hosts; and, where it is installed, the real broker and jail: the MCP
#   handshake, its tools listed, and a scan of a Cargo.lock through the host's one way out,
#   with osv.dev standing in over TLS (a host off its list refused and recorded), with osv.dev
#   unreachable (the refusal recorded, no findings made up), and with the real osv.dev when
#   HASKAP_NETWORK_ALLOW lets this process reach api.osv.dev; with Go's proxy too, its Go call
#   analysis by the pinned Go given to its host (a called vulnerability listed, the uncalled
#   counted).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, manifest, packs, registry
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
TOOLS = ("scan_vulnerable_dependencies", "get_vulnerability_details", "ignore_vulnerability")
# Each tool's arguments, as the pinned server lists them (command.go's input types).
TOOL_ARGS = {"scan_vulnerable_dependencies": {"paths", "ignore_glob_patterns", "recursive"},
             "get_vulnerability_details": {"vuln_id"}, "ignore_vulnerability": {"verbose"}}
OSV_HOSTS = ("api.osv.dev", "api.deps.dev", "repo.maven.apache.org", "proxy.golang.org",
             "sum.golang.org")


def _entry() -> registry.Entry:
    e = registry.get("osv-scanner")
    assert e is not None, "osv-scanner is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ manifest

def test_its_agent_mode_is_a_sound_pack_on_claude_code_codex_and_opencode():
    e = _entry()
    m = e.manifest
    # One entry: its own scanner (scan, fix, image) and its agent mode (audit), which runs on a
    # host with OSV-Scanner's MCP server.
    assert m.kind == "own-client" and m.models is not None and m.pack is not None
    assert "osv-scanner-mcp" not in registry.listed()
    assert m.shelf == "secure" and m.pack.hosts == ("claude-code", "codex", "opencode")
    assert packs.problems(e) == []
    # No skills; on PATH only the pinned Go its server's Go call analysis runs (Linux): its
    # MCP server, and its brief.
    assert m.pack.skills == () and m.pack.tools == {} and m.pack.brief == "brief.md"
    assert m.pack.platform_tools == {"linux-x64": {"go": "go/bin/go"},
                                     "linux-arm64": {"go": "go/bin/go"}}
    assert [p.id for p in m.entry_points] == ["scan", "fix", "image", "audit"]
    p = next(p for p in m.entry_points if p.id == "audit")
    assert p.uses == "change" and manifest.on_host(m, p)
    assert not any(manifest.on_host(m, q) for q in m.entry_points if q.id != "audit")
    assert [i.name for i in p.inputs] == ["task", "library"]
    assert [(o.name, o.kind, o.glob, o.required) for o in p.outputs] == [
        ("report", "document", "vulnerabilities.md", True), ("change", "files", "", False)]
    # A pack whose host runs its server's tools is at least R1; its reasons say what leaves
    # this computer.
    assert m.risk.tier == "R1" and m.pack.tier == "R1"
    assert any("osv.dev" in r and "leave this computer" in r for r in m.risk.reasons)
    assert any("osv.dev's data at the time of the run" in r for r in m.risk.reasons)
    # Its own runs deliver its own controls; its agent mode its hosts'.
    assert manifest.controls_of(m, "audit")["risky_commands"] == "hooks"
    assert manifest.controls_of(m, "scan")["risky_commands"] == "no-commands"
    assert m.graph.flow("audit") is not m.graph.flow("scan")


def test_its_agent_mode_runs_the_entrys_own_pinned_release():
    m = _entry().manifest
    assert m.upstream.commit == "bfe2f84abd2f09fe0b83ba7f6dad40d296762f40"
    assert m.install.method == "release" and m.install.program == "osv-scanner"
    assert m.pack.mcp["osv"].command == m.install.program
    # And the pinned Go, for its Go call analysis (Linux).
    assert set(m.install.extra) == {"linux-x64", "linux-arm64"}


def test_its_mcp_server_is_in_its_source_unchanged():
    e = _entry()
    assert e.source_dir.name == "osv-scanner"
    if e.source_refusal():
        pytest.skip("the osv-scanner entry's source is not restored here")
    assert (e.source_dir / "cmd" / "osv-scanner" / "mcp" / "command.go").is_file()


def test_its_tools_are_exactly_those_upstream_registers():
    e = _entry()
    if e.source_refusal():
        pytest.skip("the osv-scanner entry's source is not restored here")
    srv = e.manifest.pack.mcp["osv"]
    assert srv.command == "osv-scanner" and srv.args == ("experimental-mcp",)
    assert srv.tools == TOOLS and srv.code_tools == {} and srv.env == {}
    # cmd/osv-scanner/mcp/command.go: each mcp.AddTool's Name.
    go = (e.source_dir / "cmd" / "osv-scanner" / "mcp" / "command.go").read_text(encoding="utf-8")
    registered = re.findall(r'mcp\.AddTool\(s, &mcp\.Tool\{\s*Name:\s*"([a-z_]+)"', go)
    assert tuple(registered) == TOOLS
    # It speaks stdio unless --sse is given, and no --sse is given (it opens no port).
    assert "--sse" not in srv.args
    # It asks for Go call analysis, which runs the `go` program on its PATH (the pinned one).
    assert '"go": true' in go


def test_its_hosts_are_osv_scanners_scan_and_go_call_analysis_hosts():
    m = _entry().manifest
    # Its agent mode's scan asks for Go call analysis only; the entry's own scans reach Rust's
    # and Maven's too: one entry, one allow-list.
    assert set(OSV_HOSTS) < set(m.network.hosts) and OSV_HOSTS[:3] == m.network.hosts[:3]
    assert m.network.web == "none" and m.network.search == "none"


# ------------------------------------------------------------------ server, brief, hosts

def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    inst.mkdir()
    (inst / "osv-scanner").write_bytes(b"#!/bin/sh\n")
    # Its pinned Go, a pack tool on Linux.
    (inst / "go" / "bin").mkdir(parents=True)
    (inst / "go" / "bin" / "go").write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


def test_its_server_is_the_installed_binary_over_stdio(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    assert packs.mcp_servers(_entry()) == {"osv": {
        "command": str(inst / "osv-scanner"), "args": ["experimental-mcp"], "env": {},
        "tools": list(TOOLS), "code_tools": {}}}


def test_its_brief_says_how_to_scan_and_where_the_report_goes(tmp_path):
    text = packs.brief(_entry(), tmp_path / "out")
    assert "<!--" not in text and "{outputs}" not in text
    for said in (*TOOLS, "recursive", "absolute", f"{(tmp_path / 'out').as_posix()}/vulnerabilities.md",
                 "osv-scanner.toml", "Go call analysis", "osv.dev"):
        assert said in text, said
    assert text.rstrip().endswith("## The task")


def _runner(name: str):
    path = HERE / "adapters" / f"{name}_adapter" / "runner.py"
    spec = importlib.util.spec_from_file_location(f"haskap_test_{name}_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_claude_code_is_given_the_server_and_only_its_tools(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    mod = _runner("claude_code")
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, code = mod._pack_mcp(SimpleNamespace(pack="osv-scanner", scratch=tmp_path),
                               settings, "HOOK")
    assert args[:2] == ["--mcp-config", str(tmp_path / "pack-mcp.json")]
    assert args[2:] == [f"mcp__osv__{t}" for t in TOOLS]
    config = json.loads((tmp_path / "pack-mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert list(config) == ["osv"]
    assert config["osv"]["type"] == "stdio" and config["osv"]["command"] == str(
        inst / "osv-scanner") and config["osv"]["args"] == ["experimental-mcp"]
    # No tool of it runs code: no hook beyond the host's own.
    assert code == {} and len(settings["hooks"]["PreToolUse"]) == 1


def test_codex_is_given_the_server_with_its_way_out_and_only_its_tools(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    mod = _runner("codex")
    over, hooks, code = mod._mcp(SimpleNamespace(pack="osv-scanner", workspace=tmp_path,
                                                 web_grant="", ask_grant=""), "HOOK")
    assert f'mcp_servers.osv.command={json.dumps(str(inst / "osv-scanner"))}' in over
    assert 'mcp_servers.osv.args=["experimental-mcp"]' in over
    enabled = next(s for s in over if s.startswith("mcp_servers.osv.enabled_tools="))
    assert enabled == "mcp_servers.osv.enabled_tools=[" + ", ".join(
        f'"{t}"' for t in TOOLS) + "]"
    # Its scans reach osv.dev through the host's way out, which Codex passes it.
    passed = next(s for s in over if s.startswith("mcp_servers.osv.env_vars="))
    assert '"HTTPS_PROXY"' in passed
    assert hooks == [] and code == {}


def test_opencode_is_given_the_server_and_only_its_tools(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    mod = _runner("opencode")
    got = mod._mcp(SimpleNamespace(pack="osv-scanner", workspace=tmp_path,
                                   web_grant="", ask_grant=""))
    srv = got["mcp"]["servers"]["osv"]
    assert srv["type"] == "local" and srv["command"] == [str(inst / "osv-scanner"),
                                                         "experimental-mcp"]
    allowed = {r["action"] for r in got["permissions"] if r["effect"] == "allow"}
    assert allowed == {mod.mcp_tool_id("osv", t) for t in TOOLS}
    assert any(r["effect"] == "deny" for r in got["permissions"])
    assert mod.code_tools(SimpleNamespace(pack="osv-scanner")) == {}


# A run of the pack gives its host's one way out OSV-Scanner's hosts beside the host's own,
# on every connection kind its hosts take, and records what they reached.
@pytest.mark.parametrize("connection,model,provider", [
    ("api_key", "anthropic/claude-haiku-5-5", "anthropic"),
    ("claude_sub", "claude-code/claude-haiku-5-5", "claude-code"),
    ("chatgpt_sub", "chatgpt/gpt-6-luna", "chatgpt")])
def test_a_run_gives_its_hosts_way_out_osv_scanners_hosts(tmp_path, monkeypatch, connection,
                                                          model, provider):
    from harness.entries import run as entry_run
    from harness.entries.contract import LaunchPlan
    from harness.runtime import proxy

    _installed(tmp_path, monkeypatch)
    seen = {}

    class Stop(Exception):
        pass

    def way_out(m, conn, gated, tmp, emit, grant_id, proxy_port, **kw):
        seen.update(host=m.id, **kw)
        raise Stop

    monkeypatch.setattr(entry_run, "_way_out", way_out)
    monkeypatch.setattr(entry_run, "_model_grant", lambda *a, **k: ("hx-t", "grant-t"))
    task = tmp_path / "task.md"
    task.write_text("Which of my dependencies' vulnerabilities should I fix first?\n", encoding="utf-8")
    plan = LaunchPlan(argv=("/bin/true",), env={}, chdir=tmp_path)
    with pytest.raises(Stop):
        entry_run.run_entry(
            "osv-scanner", "audit", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=1, provider=provider, workspace=tmp_path, outputs_dir=tmp_path / "o",
            scratch=tmp_path / "s", inputs={"task": task}, connection=connection,
            model=model, checker=SimpleNamespace(run_dir=str(tmp_path)), broker_path="",
            runner=SimpleNamespace(prepare=lambda ctx: plan))
    assert seen["host"] in ("claude-code", "codex", "opencode")
    assert seen["extra_hosts"] == _entry().manifest.network.hosts
    assert str(seen["record"]).startswith(str(tmp_path))


# ------------------------------------------------------------------ the real jail

def _jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("osv-scanner")
    return e is not None and install.installed(e) is not None and _bwrap_works()


# The pinned server itself (this computer's build: osv-scanner.exe on Windows), confined with no
# network (harness.runtime.confine: an AppContainer on Windows) as its host's jail starts it
# over stdio: OSV-Scanner's own handshake and exactly its three tools.
@pytest.mark.skipif(not _jail_ready(), reason="OSV-Scanner is not installed, or no sandbox")
def test_its_pinned_server_answers_over_stdio_confined_offline(tmp_path):
    from harness.runtime import confine

    root = install.installed(_entry()).resolve()
    m = _entry().manifest
    program = root / m.install.programs.get(install.platform_key(), m.install.program)
    ws = tmp_path / "ws"
    ws.mkdir()
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}]
    proc = subprocess.Popen(confine.command([str(program), "experimental-mcp"], [ws],
                                            readable=[root]),
                            cwd=ws, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8")
    answers: dict = {}
    try:
        for msg in msgs:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            want = msg.get("id")
            while want is not None and want not in answers:
                line = proc.stdout.readline()
                assert line, proc.stderr.read()[-2000:]
                got = json.loads(line)
                answers[got.get("id")] = got
    finally:
        proc.stdin.close()
        try:
            proc.wait(60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    assert answers[1]["result"]["serverInfo"] == {"name": "OSV-Scanner", "version": "2.7.0"}
    assert {t["name"]: set(t["inputSchema"].get("properties") or {})
            for t in answers[2]["result"]["tools"]} == TOOL_ARGS


# An MCP client, run in the host's jail as its host runs the server: the handshake, its tools,
# a recursive scan of the working copy, an advisory's details and the ignore instructions,
# each answer a line of JSON; then a host off its list, through the same way out.
CLIENT = r'''
import json, os, subprocess, sys, urllib.request
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def rpc(i, method, params):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method,
                              "params": params}) + "\n")
    p.stdin.flush()
    while True:
        m = json.loads(p.stdout.readline())
        if m.get("id") == i:
            return m
def out(m):
    print(json.dumps(m), flush=True)
out(rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                          "clientInfo": {"name": "test", "version": "0"}}))
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
out(rpc(2, "tools/list", {}))
out(rpc(3, "tools/call", {"name": "scan_vulnerable_dependencies", "arguments": {
    "paths": [os.getcwd()], "ignore_glob_patterns": [], "recursive": True}}))
out(rpc(4, "tools/call", {"name": "get_vulnerability_details",
                          "arguments": {"vuln_id": "RUSTSEC-2021-0003"}}))
out(rpc(5, "tools/call", {"name": "ignore_vulnerability", "arguments": {"verbose": False}}))
p.stdin.close()
p.wait(60)
try:
    urllib.request.urlopen("https://example.org/simple/", timeout=20)
    out({"off_list": "reached"})
except Exception as e:
    out({"off_list": type(e).__name__ + ": " + str(e)[:200]})
'''


# Runs CLIENT in Claude Code's jail with the pack's server, the working copy holding
# CARGO_LOCK, through the host's one way out with the pack's hosts (run._way_out, as a run
# makes it). ``resolve``: the gate's (host, port) -> address, or None for the real one;
# ``files``: more files for the working copy, by name; ``env``: more of the jail's settings.
# Returns: (the client's answers, the gate, the run's hosts record rows, the run's events).
def _jailed(tmp_path: Path, monkeypatch, resolve=None, env: dict | None = None,
            files: dict[str, bytes] | None = None):
    from harness.entries import run as entry_run
    from harness.entries import way_out
    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_scanner_entries import CARGO_LOCK

    run = tmp_path / "run"
    ws = run / "ws"
    ws.mkdir(parents=True)
    (ws / "Cargo.lock").write_text(CARGO_LOCK, encoding="utf-8")
    for name, data in (files or {}).items():
        (ws / name).parent.mkdir(parents=True, exist_ok=True)
        (ws / name).write_bytes(data)
    (ws / "client.py").write_text(CLIENT, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir="/tmp"))
    gates = []
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        g = real_gate(*a, **kw, **({"resolve": resolve} if resolve else {}))
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)
    events: list[dict] = []
    (srv,) = packs.mcp_servers(_entry()).values()
    host_m = registry.get("claude-code").manifest
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    try:
        with entry_run._way_out(host_m, "api_key", False, ptmp, events.append, "g", None,
                                record=run / way_out.RECORD,
                                extra_hosts=_entry().manifest.network.hosts) as relay:
            req = {"entry": "claude-code", "pack": "osv-scanner",
                   "proxy_socket": entry_run._as_tmp(relay, ptmp),
                   "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"),
                                     srv["command"], *srv["args"]],
                            "env": {"HOME": str(ws), "TMPDIR": str(ws), **srv["env"],
                                    **{k: v.format(ws=ws) for k, v in (env or {}).items()}},
                            "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
            cmd, jail_env, tok = b.command(req)
            proc = subprocess.run(cmd, env={**subprocess_env(jail_env, harness_tools=False),
                                            **tok},
                                  capture_output=True, text=True, timeout=600, check=False)
    finally:
        shutil.rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0, proc.stderr[-3000:]
    answers = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    assert_source(_entry(), "the jail wrote into the pinned source")
    (g,) = gates
    return answers, g, way_out.rows(run), events, proc.stderr


def _text(answer: dict) -> str:
    return "\n".join(c.get("text", "") for c in (answer.get("result") or {}).get("content", []))


# The real broker and jail, the server as its host starts it: OSV-Scanner's own handshake and
# exactly its three tools; its scan of the working copy's Cargo.lock asks osv.dev (standing in
# over TLS, its certificate trusted by Go's documented SSL_CERT_FILE) through the host's way
# out, and reports smallvec's advisory; its details come from that scan; its ignore tool gives
# upstream's osv-scanner.toml instructions and changes nothing; a host off its list is refused
# and recorded. Go call analysis is skipped, as upstream skips it without Go.
@pytest.mark.skipif(not _jail_ready(), reason="OSV-Scanner MCP or bubblewrap is not installed")
def test_the_jail_serves_its_tools_and_scans_through_the_way_out(tmp_path, monkeypatch):
    from tests.entries.test_scanner_entries import _OsvStandIn, _stand_in_certs

    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _stand_in_certs("api.osv.dev")
    (certs / "leaf.pem").write_bytes(leaf)
    (certs / "leaf.key").write_bytes(key)
    stand_in = _OsvStandIn(certs / "leaf.pem", certs / "leaf.key")

    def resolve(host: str, port: int):
        if host != "api.osv.dev":
            raise OSError(f"{host} is not reachable in this test")
        return ("127.0.0.1", stand_in.port)

    try:
        answers, gate, rows, events, stderr = _jailed(
            tmp_path, monkeypatch, resolve, env={"SSL_CERT_FILE": "{ws}/ca.pem"},
            files={"ca.pem": ca})
    finally:
        stand_in.close()
    hello, listed, scan, details, ignore, off = answers
    assert hello["result"]["serverInfo"] == {"name": "OSV-Scanner", "version": "2.7.0"}
    assert {t["name"]: set(t["inputSchema"].get("properties") or {})
            for t in listed["result"]["tools"]} == TOOL_ARGS
    said = _text(scan)
    assert not scan["result"].get("isError"), said
    assert "RUSTSEC-2021-0003" in said and "smallvec" in said and "Cargo.lock" in said, said
    assert {"package": {"name": "smallvec", "ecosystem": "crates.io"}, "version": "1.6.0"} in [
        {"package": {k: q["package"].get(k) for k in ("name", "ecosystem")},
         "version": q.get("version")} for q in stand_in.queries]
    assert json.loads(_text(details))["id"] == "RUSTSEC-2021-0003"
    assert "[[IgnoredVulns]]" in _text(ignore)
    assert not (tmp_path / "run" / "ws" / "osv-scanner.toml").exists()
    assert "403" in off["off_list"] or "Forbidden" in off["off_list"], off
    # It reached only api.osv.dev, on 443, through the gate; example.org was refused and recorded.
    assert set(gate.reached()) == {"api.osv.dev:443"}
    assert {"example.org:443"} == {r["target"] for r in rows if not r["allowed"]}
    assert "api.osv.dev:443" in {r["target"] for r in rows if r["allowed"]}
    reached = next(e for e in events if e.get("control") == "hosts_reached")
    assert set(reached["hosts"]) == {"api.osv.dev"}
    assert "Skipping call analysis on Go code" not in stderr  # (a Cargo.lock: no Go here)


# Without osv.dev (this session reaches no host off this computer; its way out is the real
# one, or, where HASKAP_NETWORK_ALLOW lets it reach osv.dev, one that cannot): its scan goes
# as far as the host's way out, which records each try at api.osv.dev.
# Upstream's scan tool then says "No issues found" (the failure is only in its log), as it
# does anywhere osv.dev cannot be reached; its details tool says osv.dev could not be
# reached, which is how the brief has the host tell the two apart. No finding is made up.
@pytest.mark.skipif(not _jail_ready(), reason="OSV-Scanner MCP or bubblewrap is not installed")
def test_the_jail_without_osv_dev_reaches_the_way_out_and_finds_nothing(tmp_path, monkeypatch):
    def unreachable(host: str, port: int):
        raise OSError(f"{host} is not reachable in this test")

    allowed = "api.osv.dev" in os.environ.get("HASKAP_NETWORK_ALLOW", "")
    answers, gate, rows, _events, stderr = _jailed(tmp_path, monkeypatch,
                                                   unreachable if allowed else None)
    _hello, listed, scan, details, *_rest = answers
    assert [t["name"] for t in listed["result"]["tools"]] == sorted(TOOLS)
    assert _text(scan) == "No issues found" and "RUSTSEC" not in json.dumps(scan)
    assert "api.osv.dev/v1/querybatch" in stderr
    assert details["result"]["isError"] and "api.osv.dev" in _text(details)
    tried = [r for r in rows if r["target"] == "api.osv.dev:443"]
    assert tried and not any(r["allowed"] for r in tried), rows
    assert "api.osv.dev:443" in gate.refused() and gate.reached() == []


# Returns: Whether api.osv.dev answers from here, for a run allowed to reach it (the suite
#   reaches only the hosts HASKAP_NETWORK_ALLOW names: tests/conftest.py).
def _osv_online() -> bool:
    import socket

    if "api.osv.dev" not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection(("api.osv.dev", 443), timeout=5).close()
        return True
    except OSError:
        return False


# The real osv.dev, through the same jail and way out: smallvec 1.6.0's advisory, as osv.dev
# has it today, and its full record.
@pytest.mark.skipif(not _jail_ready() or not _osv_online(),
                    reason="OSV-Scanner MCP, bubblewrap or api.osv.dev is missing")
def test_the_jail_scans_against_the_live_osv_dev(tmp_path, monkeypatch):
    # Its way out reaches the public hosts it names (the suite's is local-only otherwise; the
    # socket guard still lets this process reach only HASKAP_NETWORK_ALLOW's hosts).
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    answers, gate, _rows, _events, _stderr = _jailed(tmp_path, monkeypatch)
    _hello, _listed, scan, details, *_rest = answers
    said = _text(scan)
    assert "smallvec" in said and ("RUSTSEC-2021-0003" in said
                                   or "GHSA-43w2-9j62-hq99" in said), said
    assert "CVE-2021-25900" in _text(details)
    assert "api.osv.dev:443" in gate.reached()
    assert set(gate.reached()) <= {f"{h}:443" for h in OSV_HOSTS}


# Returns: Whether this run may reach osv.dev and Go's module proxy (HASKAP_NETWORK_ALLOW names
#   both, tests/conftest.py) and api.osv.dev answers.
def _go_online() -> bool:
    allowed = os.environ.get("HASKAP_NETWORK_ALLOW", "")
    return _osv_online() and all(h in allowed for h in ("proxy.golang.org", "sum.golang.org"))


# Its Go call analysis, in the same jail: the server finds the pinned Go its host is given
# (its pack tool, first on the host's PATH), loads a Go module calling golang.org/x/text's
# language.ParseAcceptLanguage (GO-2022-1059) and requiring golang.org/x/net, none of whose code
# it imports, through Go's proxy on the host's way out: GO-2022-1059 is listed, x/net's
# uncalled vulnerabilities are counted, as upstream's report of a scan with Go writes them.
@pytest.mark.skipif(not _jail_ready() or not _go_online(),
                    reason="OSV-Scanner MCP, bubblewrap, api.osv.dev or Go's proxy is missing")
def test_the_jail_runs_its_go_call_analysis_with_the_pinned_go(tmp_path, monkeypatch):
    from tests.entries.test_osv_scanner_call_analysis import GO_MAIN, GO_MOD, GO_SUM

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    # (In a folder of its own: the jail's TMPDIR here is the working copy, and Go ignores a
    # go.mod in the temporary folder itself.)
    answers, gate, _rows, _events, stderr = _jailed(
        tmp_path, monkeypatch, files={"app/go.mod": GO_MOD.encode(),
                                      "app/go.sum": GO_SUM.encode(),
                                      "app/main.go": GO_MAIN.encode()})
    _hello, _listed, scan, *_rest = answers
    said = _text(scan)
    assert "Skipping call analysis on Go code" not in stderr
    assert "Failed to run code analysis" not in stderr, stderr[-2000:]
    assert "GO-2022-1059" in said and "golang.org/x/text" in said, said
    hidden = re.search(r"Hiding (\d+) number of vulnerabilities deemed unimportant", said)
    assert hidden and int(hidden.group(1)) >= 5, said
    assert "proxy.golang.org:443" in gate.reached()
    assert set(gate.reached()) <= {f"{h}:443" for h in OSV_HOSTS}
