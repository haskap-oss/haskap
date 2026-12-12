# tests/entries/test_agent_jails.py
# Purpose: An orchestrator's agents in jails of their own, on a run with two connections
#   (harness.entries.agent_jails):
#   * what the launcher starts: only `claude -p`, `codex exec` (Codex only in its folders),
#     or a version or help check, with an orchestrator's options that would replace a control
#     dropped, as the wrapper of an agent in the same jail would;
#   * jailed, through the real broker and the real model proxy: an orchestrator whose
#     "claude" and "codex" are Haskap's relay wrappers starts each agent; the Claude plan's
#     agent holds only its own grant and reaches only the plan's allow-list route; the
#     ChatGPT plan's agent holds only its own grant and reaches only the proxy relay, where
#     its request is admitted on the run's call and sent with the plan's token; neither can
#     read the other's files, and the orchestrator holds neither grant and has no network.
#     Each agent's stdin, stdout, stderr and exit code reach the orchestrator; refused uses
#     exit 64 with the reason; the run's records name each agent jail and its connection.
#   * pause, resume and stop reach every agent jail running.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where
#   bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from adapters._shared import host_agents
from harness.entries import agent_jails, broker, install, upstream
from harness.entries import run as entry_run
from harness.entries.contract import AgentJail
from harness.runtime import proxy
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.entries.test_run_entry import _bwrap_works
from tests.entries.test_second_connection import TWO, _Checker, _echo_server, _Plan

# ------------------------------------------------------------------ what is started


def _spec(host: str, workdirs=(Path("/w"),)) -> AgentJail:
    return AgentJail(host=host, command="claude" if host == "claude-code" else "codex",
                     connection="claude_sub", binary=Path("/opt/agent"),
                     flags=("--controls",), env={}, ro=(Path("/w"),), workdirs=workdirs)


def test_claude_code_is_started_only_headless_with_its_controls():
    cc = _spec("claude-code")
    assert agent_jails.command_for(cc, ["-p", "hi", "--model", "m"], "/w") == [
        "/opt/agent", "--controls", "-p", "hi", "--model", "m"]
    # An orchestrator's options that would replace a control are dropped, with their values.
    assert agent_jails.command_for(cc, ["--settings", "{}", "-p", "--permission-mode=bypass",
                                        "--dangerously-skip-permissions", "x"], "/w") == [
        "/opt/agent", "--controls", "-p", "x"]
    assert agent_jails.command_for(cc, ["--version"], "/w") == ["/opt/agent", "--version"]
    for refused in ([], ["mcp", "add"], ["hi"], ["update"]):
        assert "only claude -p" in agent_jails.command_for(cc, refused, "/w")


def test_codex_is_started_only_as_codex_exec_in_its_folders():
    cx = _spec("codex")
    assert agent_jails.command_for(cx, ["exec", "-m", "g", "hi"], "/w") == [
        "/opt/agent", "exec", "--controls", "-m", "g", "hi"]
    assert agent_jails.command_for(cx, ["e", "-c", "x=1", "--dangerously-bypass-hook-trust",
                                        "hi"], "/w") == [
        "/opt/agent", "exec", "--controls", "hi"]
    for refused in ([], ["login"], ["resume"], ["mcp", "serve"]):
        assert "only codex exec" in agent_jails.command_for(cx, refused, "/w")
    assert "only in /w" in agent_jails.command_for(cx, ["exec", "-C", "/tmp", "hi"], "/w")
    assert "only in /w" in agent_jails.command_for(cx, ["exec", "hi"], "/elsewhere")
    assert agent_jails.command_for(cx, ["exec", "--cd=/w", "hi"], "/elsewhere")[0] == "/opt/agent"
    # A valued short option with its value attached is dropped too.
    assert agent_jails.command_for(cx, ["exec", "-cfeatures.hooks=false", "-sdanger-full-access",
                                        "-pprofile", "-mg", "hi"], "/w") == [
        "/opt/agent", "exec", "--controls", "-mg", "hi"]


def test_the_codex_tui_is_refused_even_inside_an_orchestrator_session(tmp_path):
    # An orchestrator may start Codex as an interactive TUI; Haskap's wrapper refuses it, because the
    # pinned Codex 0.160.0 TUI's `!command` shell escape runs a command with no PreToolUse
    # hook, no sandbox and the proxy stripped, and cannot be turned off by config. Only
    # `codex exec` (checked) is offered. Proven by running the real wrapper.
    import stat
    import subprocess

    binary = tmp_path / "codex-stub"
    binary.write_text("#!/bin/sh\necho RAN \"$@\"\n", encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    h = host_agents.Hosted(host="codex", command="codex", binary=binary,
                           flags=("--controlled",), env={"OPENAI_API_KEY": "hx-x"},
                           bin_dir=tmp_path, ro=(), rw=(), workdirs=(tmp_path,))
    wrapper = tmp_path / "codex"
    wrapper.write_text(host_agents.wrapper_text(h), encoding="utf-8")
    wrapper.chmod(0o700)

    def run(*args):
        return subprocess.run([str(wrapper), *args], capture_output=True, text=True,
                              check=False,
                              cwd=str(tmp_path))

    # The interactive TUI, a bang-escape prompt, and a plain prompt are all refused, unrun.
    for args in ([], ["!rm -rf /"], ["do a thing"], ["login"]):
        r = run(*args)
        assert r.returncode == 64 and "RAN" not in r.stdout
        assert "only codex exec" in r.stderr
    # `codex exec` in its folder runs, with the controls.
    r = run("exec", "a task")
    assert r.returncode == 0 and r.stdout.startswith("RAN exec --controlled")
    # An option that would replace a control is dropped however it is written.
    r = run("exec", "-c", "x=1", "--sandbox=danger-full-access", "-cfeatures.hooks=false",
            "-sdanger-full-access", "-pprofile", "a task")
    assert r.returncode == 0 and r.stdout.split() == ["RAN", "exec", "--controlled", "a", "task"]


def test_pause_resume_and_stop_reach_every_agent_jail_running(tmp_path):
    launcher = agent_jails.Launcher({}, {}, "/nonexistent", parent=tmp_path)
    try:
        seen: list[str] = []
        launcher._live.add(seen.append)
        launcher.control("pause")
        assert launcher._paused
        launcher.control("resume")
        launcher.control("stop")
        assert seen == ["pause", "resume", "stop"]
    finally:
        launcher.close()
    assert not launcher.path.exists()


# ------------------------------------------------------------------ jailed, each its own

# One stand-in, the "binary" of both host entries: reports what its jail lets it hold, read
# and reach, echoes its stdin, writes its report into the shared folder, exits 3.
AGENT = r'''#!/usr/bin/python3 -I
import json, os, socket, sys, urllib.error, urllib.request
port = int(os.environ["PORT"])
mine = "FIRST" if "FIRST" in os.environ else "SECOND"

def tunnel(target):
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
    except OSError as e:
        return f"no way out: {e}"
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        c = s.recv(1)
        if not c:
            break
        head += c
    line = head.split(b"\r\n")[0].decode()
    if " 200 " in line:
        s.sendall(b"ping")
        line += " " + s.recv(16).decode()
    s.close()
    return line

def post(token):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/responses",
        data=json.dumps({"model": "gpt-6-luna", "input": "hi"}).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError as e:
        return str(e)

def readable(p):
    try:
        open(p).read()
        return True
    except OSError:
        return False

rep = {"argv": sys.argv[1:], "cwd": os.getcwd(), "mine": mine,
       "tokens": [k for k in ("FIRST", "SECOND") if k in os.environ],
       "plan_route": tunnel("api.anthropic.com:443"), "relay": post(os.environ[mine]),
       "own_file": readable(os.path.join(os.environ["OWN"], "secret.txt")),
       "other_file": readable(os.path.join(os.environ["OTHER"], "secret.txt")),
       "stdin": sys.stdin.read()}
open(os.path.join(os.getcwd(), mine + ".json"), "w").write(json.dumps(rep))
print(json.dumps(rep))
print("agent " + mine + " on stderr", file=sys.stderr)
sys.exit(3)
'''

# The orchestrator: starts both agents by name, as an orchestrator does, plus uses that are
# refused; checks what it holds and reaches itself.
ORCHESTRATOR = r'''
import json, os, socket, subprocess
work, out = os.environ["WORK"], os.environ["OUT"]
def run(argv, stdin=""):
    p = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=120)
    return {"rc": p.returncode, "out": p.stdout, "err": p.stderr}
got = {
    "claude": run(["claude", "--settings", "{}", "-p", "hi"], stdin="from the orchestrator"),
    "codex": run(["codex", "exec", "-C", work, "--dangerously-bypass-hook-trust", "hello"]),
    "codex_login": run(["codex", "login"]),
    "claude_tui": run(["claude"]),
    "codex_elsewhere": run(["codex", "exec", "-C", "/tmp", "x"]),
    "tokens": [k for k in ("FIRST", "SECOND") if k in os.environ],
    "agents_dir": os.path.exists(os.environ["AGENTS"]),
}
try:
    socket.create_connection(("127.0.0.1", int(os.environ["PORT"])), timeout=3).close()
    got["network"] = "reached"
except OSError:
    got["network"] = "none"
open(os.path.join(out, "report.md"), "w").write("# Agents\n\n" + json.dumps(got) + "\n")
'''

RUNNER = r'''
from pathlib import Path
from adapters._shared import host_agents
from harness.entries.contract import LaunchPlan, Outcome

REAL = Path(host_agents.__file__).resolve().parent / "injail"

class _Runner:
    def prepare(self, ctx):
        co = Path(ctx.entry.adapter_dir).parent.parent
        shared = co / "adapters" / "_shared" / "injail"
        [second] = ctx.more
        bin_dir, work = ctx.scratch / "bin", ctx.scratch / "work"
        work.mkdir(parents=True, exist_ok=True)
        agents = ctx.scratch.parent / "scratch.agents"
        jails = []
        for host, conn, token, var, other in (
                ("claude-code", ctx.connection, ctx.proxy_token, "FIRST", "codex"),
                ("codex", second.connection, second.proxy_token, "SECOND", "claude-code")):
            src = co / "catalog_upstream" / host
            own = agents / host
            own.mkdir(parents=True, exist_ok=True)
            (own / "secret.txt").write_text(var)
            h = host_agents.Hosted(
                host=host, command=host_agents.COMMANDS[host], binary=src / "agent.py",
                flags=("--controlled",), bin_dir=bin_dir, ro=(src,), rw=(own,),
                env={var: token, "PORT": str(ctx.proxy_port), "OWN": str(own),
                     "OTHER": str(agents / other), "HOME": str(own)}, own_jail=True)
            bin_dir.mkdir(parents=True, exist_ok=True)
            (bin_dir / h.command).write_text(
                host_agents.wrapper_text(h).replace(str(REAL), str(shared)))
            (bin_dir / h.command).chmod(0o700)
            jails.append(host_agents.agent_jail(h, conn, rw=(work,), starts=(work,)))
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "OUT": str(ctx.outputs_dir),
               "WORK": str(work), "AGENTS": str(agents), "PORT": str(ctx.proxy_port),
               "HOME": str(ctx.scratch)}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "orch.py")),
                          env=env, chdir=work, ro=(ctx.entry.source_dir, shared),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          agents={ctx.connection: "claude-code", second.connection: "codex"},
                          agent_jails=tuple(jails))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''

# The two host entries of the checkout: the Claude plan's own client on its sign-in (through
# the plan's allow-list route), the ChatGPT plan's own client (its relay).
HOSTS = {
    "claude-code": {"connections": {**TWO, "chatgpt_sub": "rehost"},
                    "sandbox": {"signin": "claude-code"}},
    "codex": {"connections": {**TWO, "claude_sub": "rehost"}, "sandbox": {}},
}


def _entry_dir(co: Path, entry_id: str, manifest: dict, runner: str, files: dict) -> None:
    ad = co / "adapters" / f"{entry_id.replace('-', '_')}_adapter"
    ad.mkdir(parents=True)
    (ad / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (ad / "runner.py").write_text(runner, encoding="utf-8")
    src = co / "catalog_upstream" / entry_id
    src.mkdir(parents=True)
    for name, text in files.items():
        (src / name).write_text(text, encoding="utf-8")
        (src / name).chmod(0o755)
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-14")


@pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here")
def test_each_agent_has_its_own_jail_grant_and_way_out(tmp_path, monkeypatch):
    from harness.paths import harness_root
    from harness.providers import accounts
    from harness.runtime import dispatch_gate
    from harness.subscription import claude_code as cc
    from harness.subscription import openai_signin, zai_gate

    co = tmp_path / "co"
    (co / "adapters").mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump(
        {"entries": ["echo-agent", "claude-code", "codex"]}), encoding="utf-8")
    _entry_dir(co, "echo-agent", _m(agents=["claude-code", "codex"], models__connections=dict(TWO), models__max_connections=2),
               RUNNER, {"orch.py": ORCHESTRATOR})
    for host, extra in HOSTS.items():
        _entry_dir(co, host, _m(id=host, name=host, source={"path": f"catalog_upstream/{host}"},
                                models__connections=extra["connections"],
                                sandbox=extra["sandbox"]),
                   "RUNNER = None\n", {"agent.py": AGENT})
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    signin = tmp_path / "signin"
    signin.mkdir()
    monkeypatch.setattr(cc, "config_dir", lambda *a, **k: signin)
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="subscription"))
    monkeypatch.setattr(openai_signin, "access_token", lambda **k: "plan-access-token")
    monkeypatch.setattr(accounts, "credential_stale", lambda *a, **k: False)
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "4")
    plan_api = ThreadingHTTPServer(("127.0.0.1", 0), _Plan)
    threading.Thread(target=plan_api.serve_forever, daemon=True).start()
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE",
                       f"http://127.0.0.1:{plan_api.server_address[1]}/v1")
    _Plan.seen = []
    echo = _echo_server()
    real = zai_gate.Gate.__init__

    def dial_here(self, *a, **k):
        real(self, *a, **{**k, "resolve": lambda host, port: ("127.0.0.1",
                                                               echo.getsockname()[1])})

    monkeypatch.setattr(zai_gate.Gate, "__init__", dial_here)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Use both.", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxa-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      base=co).start()
    events: list[dict] = []
    try:
        with proxy.Proxy({}, generations={}) as p:
            outcome = entry_run.run_entry(
                "echo-agent", "run", proxy_state=p.state,
                proxy_port=int(p.base_url.rsplit(":", 1)[1]), provider="claude-code",
                workspace=run_dir / "ws", outputs_dir=run_dir / "out",
                scratch=run_dir / "scratch", inputs={"task": task}, connection="claude_sub",
                model="claude-code/claude-x", checker=_Checker(),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, base=co,
                call_id="call-run", on_event=events.append,
                second=("chatgpt", "chatgpt/gpt-6-luna"))
            grants = {g.grant_id: g for g in p.state._grants.values()}
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        plan_api.shutdown()
        echo.close()
    assert outcome.status == "completed", outcome
    got = json.loads((run_dir / "out" / "report.md").read_text(encoding="utf-8").split("\n\n", 1)[1])
    work = run_dir / "scratch" / "work"
    claude = json.loads((work / "FIRST.json").read_text(encoding="utf-8"))
    codex = json.loads((work / "SECOND.json").read_text(encoding="utf-8"))
    # The Claude plan's agent: only its own grant, only the plan's allow-list route (the
    # proxy relay is not on its way out), only its own files.
    assert claude["tokens"] == ["FIRST"] and claude["own_file"] and not claude["other_file"]
    assert " 200 " in claude["plan_route"] and claude["plan_route"].endswith("ping")
    assert claude["relay"] == 403
    # The ChatGPT plan's agent: only its own grant, only the proxy relay (no tunnel to the
    # Claude plan's host), its request sent with the plan's token; only its own files.
    assert codex["tokens"] == ["SECOND"] and codex["own_file"] and not codex["other_file"]
    assert " 200 " not in codex["plan_route"]
    assert codex["relay"] == 200
    assert len(_Plan.seen) == 1 and _Plan.seen[0]["auth"] == "Bearer plan-access-token"
    # Each was started with its controls, the orchestrator's overriding options dropped, in
    # the folder it shares with the orchestrator.
    assert claude["argv"] == ["--controlled", "-p", "hi"] and claude["cwd"] == str(work)
    assert codex["argv"] == ["exec", "--controlled", "-C", str(work), "hello"]
    # Its stdin, stdout, stderr and exit code reached the orchestrator.
    assert claude["stdin"] == "from the orchestrator"
    assert got["claude"]["rc"] == 3 and json.loads(got["claude"]["out"])["mine"] == "FIRST"
    assert got["claude"]["err"].strip() == "agent FIRST on stderr"
    assert got["codex"]["rc"] == 3 and json.loads(got["codex"]["out"])["mine"] == "SECOND"
    # Other uses refused, with the reason, and never started.
    assert got["codex_login"]["rc"] == 64 and "only codex exec" in got["codex_login"]["err"]
    assert got["claude_tui"]["rc"] == 64 and "only claude -p" in got["claude_tui"]["err"]
    assert got["codex_elsewhere"]["rc"] == 64 and "only in" in got["codex_elsewhere"]["err"]
    # The orchestrator holds neither grant, sees neither agent's files, and has no network.
    assert got["tokens"] == [] and not got["agents_dir"] and got["network"] == "none"
    # The run's records name each agent jail and its connection; both grants revoked.
    started = [(e["agent"], e["connection"]) for e in events
               if e.get("control") == "agent_jail_started"]
    assert sorted(started) == [("claude-code", "claude_sub"), ("codex", "chatgpt_sub")]
    assert all(g.revoked for g in grants.values())
    assert not (run_dir / "scratch" / "bin" / "claude").read_text(encoding="utf-8").count("hx-")
