# tests/entries/test_second_connection.py
# Purpose: An entry run that holds two connections (manifest models.max_connections: 2, an
#   orchestrator whose agents may come from two model families, as Ralph Orchestrator's
#   reviewers do):
#   * only an orchestrator with two host agents may declare it, and a second connection is
#     refused before anything starts when the entry takes one, when it is the run's own
#     connection, or when the support matrix refuses it;
#   * jailed, through the real broker and the real model proxy: the Claude plan's
#     allow-list route and the ChatGPT plan's relay are one way out of the one jail, each
#     connection on a grant of its own, both on the run's one admitted call (so the run's
#     request bound counts both), both revoked at the end, and the run's start records
#     which agent used which connection, model and grant;
#   * it holds a place on both plans while it works (harness.subscription.account_slots): it
#     waits, saying so, while another has the one place there is, and gives both back;
#   * Ralph's adapter gives each connection the agent that serves it, each with its own
#     adapter's controls on its own grant, the coordinator on the run's own connection.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where
#   bubblewrap cannot start a sandbox; Ralph's needs Ralph, Claude Code and Codex installed.

from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, install, registry, upstream, way_out
from harness.entries import manifest as entry_manifest
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from harness.subscription import account_slots
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.entries.test_run_entry import HERE, _bwrap_works

TWO = {"api_key": "proxy", "openrouter": "proxy", "local": "proxy", "claude_sub": "native",
       "chatgpt_sub": "native", "kimi_sub": "rehost", "glm_sub": "rehost",
       "copilot_sub": "rehost", "antigravity_sub": "rehost"}


def _two(**changes) -> dict:
    return _m(**{"agents": ["claude-code", "codex"], "models__connections": dict(TWO),
                 "models__max_connections": 2, **changes})


# ------------------------------------------------------------------ who may hold two


def test_only_an_orchestrator_with_two_host_agents_takes_a_second_connection():
    assert entry_manifest.EntryManifest.model_validate(_m()).models.max_connections == 1
    assert entry_manifest.EntryManifest.model_validate(_two()).models.max_connections == 2
    with pytest.raises(ValueError, match="second connection"):
        entry_manifest.EntryManifest.model_validate(_m(models__max_connections=2))
    with pytest.raises(ValueError):
        entry_manifest.EntryManifest.model_validate(_two(models__max_connections=3))


def test_a_second_connection_is_refused_when_it_cannot_be_held(monkeypatch):
    # (The stand-in entry names no platforms, so runs on Linux and macOS: on one of them, the
    # connection is what refuses it.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    one = entry_manifest.EntryManifest.model_validate(_m())
    two = entry_manifest.EntryManifest.model_validate(_two())
    refuse = entry_run._second_refusal
    assert refuse(one, "openai", "api_key", None, "local") == ""
    with pytest.raises(entry_run.EntryRefused, match="takes one connection"):
        refuse(one, "openai", "api_key", ("anthropic", "anthropic/claude-x"), "local")
    with pytest.raises(entry_run.EntryRefused, match="the run's own connection"):
        refuse(two, "chatgpt", "chatgpt_sub", ("chatgpt", "chatgpt/gpt-6-luna"), "local")
    with pytest.raises(entry_run.EntryRefused, match="names its route and model"):
        refuse(two, "claude-code", "claude_sub", ("chatgpt", ""), "local")
    assert refuse(two, "claude-code", "claude_sub", ("chatgpt", "chatgpt/gpt-6-luna"),
                  "local") == "chatgpt_sub"
    # A connection the entry does not work on is refused as the first would be.
    off = entry_manifest.EntryManifest.model_validate(
        _two(models__connections={**TWO, "chatgpt_sub": "unsupported"}))
    with pytest.raises(entry_run.EntryRefused, match="its second connection: .*ChatGPT"):
        refuse(off, "claude-code", "claude_sub", ("chatgpt", "chatgpt/gpt-6-luna"), "local")


# ------------------------------------------------------------------ jailed, both at once

# Inside the jail: through its one way out, a tunnel to the Claude plan's host (answered
# by a local echo server standing in for it), a tunnel to a host on no list, two requests on
# the second connection's grant (the ChatGPT plan's relay) and one on the first's; then the
# risk check of a refused command. Writes what it saw.
AGENT = r'''
import json, os, socket, sys, urllib.error, urllib.request
sys.path.insert(0, os.environ["SHARED"])
import risk_client
host, port = os.environ["PROXY"].rsplit(":", 1)
port = int(port)

def tunnel(target):
    s = socket.create_connection((host, port), timeout=10)
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        c = s.recv(1)
        if not c:
            break
        head += c
    return s, head.split(b"\r\n")[0].decode()

s, plan = tunnel("api.anthropic.com:443")
echoed = ""
if " 200 " in plan:
    s.sendall(b"ping")
    echoed = s.recv(16).decode()
s.close()
s, evil = tunnel("evil.example:443")
s.close()

def post(token):
    req = urllib.request.Request(
        f"http://{host}:{port}/responses",
        data=json.dumps({"model": "gpt-6-luna", "input": "hi",
                         "max_output_tokens": 20}).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code

relayed = [post(os.environ["SECOND"]), post(os.environ["SECOND"])]
first = post(os.environ["FIRST"])
allowed, _ = risk_client.ask("rm -rf /", os.getcwd())
open(os.path.join(os.environ["OUT"], "report.md"), "w").write("# Two\n\n" + json.dumps(
    {"plan": plan, "echoed": echoed, "evil": evil, "relayed": relayed, "first": first,
     "rm": allowed}) + "\n")
'''

RUNNER = r'''
from pathlib import Path
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        shared = Path(ctx.entry.adapter_dir).parent / "_shared" / "injail"
        [second] = ctx.more
        # (Its way out as one address, as an adapter names it: model_env.base_url; Windows'
        # jail carries an address it names to the launch's own port, never a bare port.)
        env = {"PROXY": f"127.0.0.1:{ctx.proxy_port}", "FIRST": ctx.proxy_token,
               "SECOND": second.proxy_token, "OUT": str(ctx.outputs_dir),
               "HOME": str(ctx.scratch), "SHARED": str(shared)}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "agent.py")),
                          env=env, chdir=ctx.workspace,
                          ro=(ctx.entry.source_dir, shared, ctx.inputs["task"].parent),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          agents={ctx.connection: "claude-code",
                                  second.connection: "codex"})

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


# The ChatGPT plan's API, standing in: records each request, answers every one.
class _Plan(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        _Plan.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                           "body": json.loads(self.rfile.read(n) or b"{}")})
        out = json.dumps({"id": "resp_1", "object": "response", "status": "completed",
                          "model": "gpt-6-luna",
                          "output": [{"type": "message", "role": "assistant",
                                      "content": [{"type": "output_text", "text": "ok"}]}],
                          "usage": {"input_tokens": 7, "output_tokens": 2,
                                    "total_tokens": 9}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class _Checker:
    async def check(self, action, **kw):
        ok = "rm -rf" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "deletes everything")


# A TCP server on loopback that echoes what it is sent: the plan's host, as the tunnel sees
# it (the gate dials it instead of the real host).
def _echo_server():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                data = c.recv(16)
                if data:
                    c.sendall(data)

    threading.Thread(target=serve, daemon=True).start()
    return srv


def _world(tmp_path: Path, monkeypatch):
    from harness.paths import harness_root
    from harness.providers import accounts
    from harness.runtime import dispatch_gate
    from harness.subscription import openai_signin

    co = tmp_path / "co"
    ad = co / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    # (It runs on this computer's platform, Windows too, which an entry names itself.)
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_two(**HERE)), encoding="utf-8")
    (ad / "runner.py").write_text(RUNNER, encoding="utf-8")
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "agent.py").write_text(AGENT, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-14")
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    # Both plans on (their switches), the ChatGPT plan's token read by the supervisor.
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="subscription"))
    monkeypatch.setattr(openai_signin, "access_token", lambda **k: "plan-access-token")
    monkeypatch.setattr(accounts, "credential_stale", lambda *a, **k: False)
    # The run's request bound: one request in all, whichever connection's grant sends it.
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "1")
    plan = ThreadingHTTPServer(("127.0.0.1", 0), _Plan)
    threading.Thread(target=plan.serve_forever, daemon=True).start()
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", f"http://127.0.0.1:{plan.server_address[1]}/v1")
    _Plan.seen = []
    echo = _echo_server()
    gates: list = []
    real = way_out.HostsGate.__init__

    def dial_here(self, *a, **k):
        gates.append(k)
        real(self, *a, **{**k, "resolve": lambda host, port: ("127.0.0.1",
                                                               echo.getsockname()[1])})

    monkeypatch.setattr(way_out.HostsGate, "__init__", dial_here)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Use both.", encoding="utf-8")
    return co, run_dir, task, gates, (plan, echo)


@pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here")
def test_two_connections_one_way_out_one_budget_and_both_grants_revoked(tmp_path, monkeypatch):
    co, run_dir, task, gates, servers = _world(tmp_path, monkeypatch)
    ptmp = Path(tempfile.mkdtemp(prefix="hx2-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      base=co).start()
    events: list[dict] = []
    # One step at once on each plan, and another run on the ChatGPT plan now.
    monkeypatch.setenv("HASKAP_PLAN_MAX_CONCURRENT", "1")
    other = account_slots.wait_for(["chatgpt"], {})
    held: list[bool] = []

    def on_event(e: dict) -> None:
        events.append(e)
        if e.get("control") == "plan_place":
            account_slots.release(other)
        elif e["event"] == "adapter_started":
            held.extend(account_slots.try_local(a, 1) is None for a in ("claude-code", "chatgpt"))

    try:
        with proxy.Proxy({}, generations={}) as p:
            outcome = entry_run.run_entry(
                "echo-agent", "run", proxy_state=p.state,
                proxy_port=int(p.base_url.rsplit(":", 1)[1]), provider="claude-code",
                workspace=run_dir / "ws", outputs_dir=run_dir / "out",
                scratch=run_dir / "scratch", inputs={"task": task}, connection="claude_sub",
                model="claude-code/claude-x", checker=_Checker(),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, base=co,
                call_id="call-run", on_event=on_event,
                second=("chatgpt", "chatgpt/gpt-6-luna"))
            calls = list(p.state.calls)
            grants = {g.grant_id: g for g in p.state._grants.values()}
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        servers[0].shutdown()
        servers[1].close()
    assert outcome.status == "completed", outcome
    # It waited for the ChatGPT plan before it started, held both plans, and gave both back.
    assert [(e["control"], e["reason"]) for e in events[:2]] == [
        ("plan_place", "ChatGPT plan"), ("plan_place_taken", "ChatGPT plan")]
    assert held == [True, True]
    again = account_slots.wait_for(["claude-code", "chatgpt"], {}, stop=lambda: False)
    account_slots.release(again)
    seen = json.loads((run_dir / "out" / "report.md").read_text(encoding="utf-8").split("\n\n", 1)[1])
    # One way out: the Claude plan's host tunnelled, a host on no list refused, and the
    # ChatGPT plan's relay on the same socket.
    assert " 200 " in seen["plan"] and seen["echoed"] == "ping", seen
    assert " 403 " in seen["evil"]
    assert gates and gates[0]["plan_hosts"][0] == "api.anthropic.com"
    assert gates[0]["relay_port"] == int(p.base_url.rsplit(":", 1)[1])
    refused = [e for e in events if e.get("control") == "gate_refused"]
    assert [e["reason"].split(":")[0] for e in refused] == ["evil.example"]
    # The second connection's first request was relayed with the plan's token (never the
    # grant's); its second passed the run's request bound, which both grants share, and was
    # not sent; the first connection's grant reaches no model through the proxy.
    assert seen["relayed"] == [200, 400] and seen["first"] != 200
    assert len(_Plan.seen) == 1 and _Plan.seen[0]["auth"] == "Bearer plan-access-token"
    # The run's start names each connection, its model, its grant and the agent that used it.
    [started] = [e for e in events if e["event"] == "adapter_started"]
    conns = started["connections"]
    assert [(c["connection"], c["model"], c["agent"]) for c in conns] == [
        ("claude_sub", "claude-code/claude-x", "claude-code"),
        ("chatgpt_sub", "chatgpt/gpt-6-luna", "codex")]
    first, second = (grants[c["grant_id"]] for c in conns)
    assert started["grant_id"] == first.grant_id
    assert (first.adapter, second.adapter) == ("claude-code", "chatgpt")
    # Both on the run's one admitted call (its budget), both revoked when it ended.
    assert first.call_id == second.call_id == "call-run"
    assert first.revoked and second.revoked
    relayed = [c for c in calls if c.grant_id == second.grant_id]
    assert relayed and all(c.call_id == "call-run" and c.provider == "chatgpt"
                           for c in relayed)
    # Each revocation is on the record: what the grant was for and what it carried.
    revoked = {e["grant_id"]: e for e in events if e["event"] == "adapter_grant_revoked"}
    assert {g: (e["use"], e["reason"]) for g, e in revoked.items()} == {
        first.grant_id: ("model", "finished"), second.grant_id: ("second_connection",
                                                                 "finished")}
    assert revoked[second.grant_id]["requests"] == len(relayed)
    assert seen["rm"] is False


# ------------------------------------------------------------------ Ralph's two families


def _ralph_ready() -> bool:
    try:
        return all(registry.get(e) is not None and install.installed(registry.get(e))
                   is not None for e in ("ralph-orchestrator", "claude-code", "codex"))
    except ValueError:
        return False


def _ralph_ctx(tmp_path: Path, connection: str, model: str, more=()):
    from harness.entries.contract import Connection, RunContext

    e = registry.get("ralph-orchestrator")
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text("Make div() return a whole number.\n", encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=install.installed(e), workspace=tmp_path / "ws",
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs={"task": task}, connection=connection, model=model,
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-first-" + "a" * 24,
                      risk_socket=broker.RISK_INSIDE,
                      more=tuple(Connection(connection=c, model=m, proxy_token=t)
                                 for c, m, t in more))


@pytest.mark.skipif(not _ralph_ready(), reason="Ralph, Claude Code or Codex is not installed")
def test_ralph_gives_each_connection_its_own_agent_and_controls(tmp_path, monkeypatch):
    from adapters.ralph_orchestrator_adapter import runner as ralph
    from harness.subscription import claude_code as cc

    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD})
    signin = tmp_path / "signin"
    signin.mkdir()
    monkeypatch.setattr(cc, "config_dir", lambda *a, **k: signin)
    second = "hx-second-" + "b" * 24
    ctx = _ralph_ctx(tmp_path / "a", "claude_sub", "claude-code/claude-haiku-5-5",
                     [("chatgpt_sub", "chatgpt/gpt-6-luna", second)])
    plan = ralph.RUNNER.prepare(ctx)
    assert plan.agents == {"claude_sub": "claude-code", "chatgpt_sub": "codex"}
    cfg = json.loads((ctx.scratch / "ralph.yml").read_text(encoding="utf-8"))
    backends = {h: (v["backend"]["type"], v["backend"]["args"][1])
                for h, v in cfg["hats"].items()}
    assert backends == {"reviewer_correctness": ("claude", "claude-haiku-5-5"),
                        "reviewer_safety": ("codex", "gpt-6-luna"),
                        "coordinator": ("claude", "claude-haiku-5-5")}
    review_plan = json.loads((ctx.scratch / "review-plan.json").read_text(encoding="utf-8"))
    assert [(r["host"], r["connection"]) for r in review_plan["reviewers"]] == [
        ("claude-code", "claude_sub"), ("codex", "chatgpt_sub")]
    # Each agent in a jail of its own: its own adapter's controls, on its own connection and
    # grant only. Ralph's jail holds neither grant: its "claude" and "codex" only relay.
    bin_dir = ctx.scratch / "bin"
    for name in ("claude", "codex"):
        relay = (bin_dir / name).read_text(encoding="utf-8")
        assert "agent_client.py" in relay and "hx-" not in relay and "HTTPS_PROXY" not in relay
    jails = {j.host: j for j in plan.agent_jails}
    claude, codex = jails["claude-code"], jails["codex"]
    assert (claude.connection, codex.connection) == ("claude_sub", "chatgpt_sub")
    assert "HTTPS_PROXY" in claude.env and "pretooluse_hook.py" in " ".join(claude.flags)
    assert signin in claude.rw and signin not in codex.rw and signin not in plan.rw
    assert "--permission-mode" in claude.flags and second not in json.dumps(claude.env)
    assert codex.env["HASKAP_CODEX_GRANT"] == second and "pretooluse_hook.py" in " ".join(codex.flags)
    assert "HTTPS_PROXY" not in codex.env and "hx-first-" not in json.dumps(codex.env)
    assert any("web_search=" in f for f in codex.flags)
    assert "--dangerously-bypass-hook-trust" in codex.flags
    assert "hx-" not in json.dumps(plan.env)
    # Both share the review folder Ralph's hats hand off in, and read the working copy only.
    review = ctx.scratch / "review"
    for j in (claude, codex):
        assert review in j.rw and j.workdirs == (review,)
        assert ctx.workspace in j.ro and ctx.workspace not in j.rw
        assert ctx.scratch not in j.rw and ctx.outputs_dir not in j.rw
    assert plan.env["PATH"].startswith(f"{bin_dir}{os.pathsep}")
    # The run's own connection's agent coordinates: given the other way round, Codex does.
    ctx2 = _ralph_ctx(tmp_path / "b", "chatgpt_sub", "chatgpt/gpt-6-luna",
                      [("claude_sub", "claude-code/claude-haiku-5-5", second)])
    ralph.RUNNER.prepare(ctx2)
    hats = json.loads((ctx2.scratch / "ralph.yml").read_text(encoding="utf-8"))["hats"]
    assert [hats[h]["backend"]["type"] for h in
            ("reviewer_correctness", "reviewer_safety", "coordinator")] == [
        "codex", "claude", "codex"]


@pytest.mark.skipif(not _ralph_ready(), reason="Ralph, Claude Code or Codex is not installed")
def test_ralph_refuses_two_connections_one_agent_would_serve(tmp_path, monkeypatch):
    from adapters.ralph_orchestrator_adapter import runner as ralph

    ctx = _ralph_ctx(tmp_path, "api_key", "anthropic/claude-sonnet-4-6",
                     [("openrouter", "openrouter/anthropic/claude-sonnet-4.6", "hx-x")])
    with pytest.raises(ValueError, match="both connections would run on claude-code"):
        ralph.RUNNER.prepare(ctx)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))

