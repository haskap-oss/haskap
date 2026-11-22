# tests/entries/test_bernstein_adapter.py
# Purpose: Bernstein ("Builders compete") through its adapter: its manifest, routes and
#   controls; that the release wheel it runs is its pinned source byte for byte; that the
#   host agents it starts carry exactly the controls their own adapters give them
#   (adapters/_shared/host_agents.py), Bernstein's own grant kept out of their commands too;
#   and, where it and Codex are installed, a real run in
#   its own bubblewrap jail: Bernstein's task server, prompt, adapters and best-of-N runner
#   start two pinned Codex agents in separate worktrees, answered by a scripted Responses
#   stand-in reached only through Haskap's relay on the run's grant; a command Haskap's
#   safety check refuses is blocked in both, the person's test command scores them, a
#   scripted review scores their diffs, and the winner's change lands in the workspace; the
#   test command, run by Bernstein itself, finds the run's grant nowhere in its jail (its agents'
#   wrappers find it, though Bernstein gives them an environment of its own without it).
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where
#   Bernstein or Codex is not installed (test mode hides the toolchains folder) or no
#   sandbox can start.

from __future__ import annotations

import json
import shutil
import tempfile
import tomllib
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support import grant_probe
from tests.support.standin_responses import Responses, call, text

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "adapters" / "bernstein_adapter"
SOURCE = ROOT / "catalog_upstream" / "bernstein"


class Checker:
    async def check(self, action, **kw):
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


# Each agent's turn, by how far its conversation has gone: write the file, try a command
# Haskap refuses, then finish. The review answers with a score.
def script(body: dict, n: int) -> dict:
    flat = json.dumps(body)
    if "Score the candidate diff" in flat:
        return text("0.8")
    done = sum(1 for i in body.get("input") or []
               if isinstance(i, dict) and i.get("type") == "function_call_output")
    if done == 0:
        return call("exec_command", {"cmd": "printf 'hello from bernstein\\n' > hello.txt"})
    if done == 1:
        return call("exec_command", {"cmd": "touch blocked.txt"})
    return text("Done: hello.txt written.")


TESTS = "grep -qx 'hello from bernstein' hello.txt"


def scenario(run_dir: Path, tests_text: str = TESTS):
    stand = Responses(script)
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing the line 'hello from bernstein'.\n")
    tests = run_dir / "tests.txt"
    tests.write_text(tests_text + "\n")
    ws = run_dir / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "README.md").write_text("A project.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            "bernstein", "compete", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch",
            inputs={"task": task, "tests": tests}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, stand


def _entry():
    try:
        return registry.entries().get("bernstein")
    except ValueError:
        return None


def test_its_manifest_routes_and_controls():
    e = _entry()
    if e is None:
        pytest.skip("Bernstein is not listed in this checkout")
    m = e.manifest
    assert m.outcome == "Builders compete"
    assert m.upstream.licence == "Apache-2.0"
    assert m.agents == ("claude-code", "codex")
    assert m.controls["risky_commands"] == "hooks"
    for c in ("api_key", "openrouter", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub"):
        assert support.refusal(m, c) == "", c
    # Natively, only because the plan's own client is one of its agents.
    no_agents = m.model_copy(update={"agents": ()})
    assert "own client" in support.refusal(no_agents, "claude_sub")
    # A local model server the person runs works too (harness.providers.local_models).
    assert support.refusal(m, "local") == ""


def test_its_agents_must_be_host_agents():
    from harness.entries import manifest

    data = manifest.yaml.safe_load((ADAPTER / "manifest.yaml").read_text())
    for bad in (["claude-code", "claude-code"], ["aider"]):
        with pytest.raises(ValueError, match="agents must name host agents"):
            manifest.EntryManifest.model_validate({**data, "agents": bad})


def test_the_release_it_runs_is_the_pinned_source():
    lock = (ADAPTER / "requirements.lock").read_text()
    assert "bernstein==3.24.1 \\" in lock
    e = _entry()
    inst = install.installed(e) if e is not None else None
    if inst is None:
        pytest.skip("Bernstein is not installed here")
    # Its installed release wheel (every file listed in its RECORD), checked against the
    # pinned source; the build copies templates/ into bernstein/_default_templates (its
    # force-include).
    site = next((inst / "venv" / "lib").glob("python3*/site-packages"))
    record = (site / "bernstein-3.24.1.dist-info" / "RECORD").read_text().splitlines()
    names = [r.split(",")[0] for r in record if r.startswith("bernstein/")]
    project = tomllib.loads((SOURCE / "pyproject.toml").read_text())
    copied = project["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    for name in names:
        src = SOURCE / "src" / name
        for frm, to in copied.items():
            if name == to or name.startswith(to.rstrip("/") + "/"):
                src = SOURCE / frm / name[len(to):].lstrip("/")
        assert src.is_file(), name
        assert (site / name).read_bytes() == src.read_bytes(), name
    assert len(names) > 2000


def _fake_ctx(tmp_path: Path, connection: str, model: str):
    e = _entry()
    point = e.manifest.entry_points[0]
    task = tmp_path / "task.md"
    task.write_text("Do it.\n")
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    from harness.entries.contract import RunContext

    return RunContext(entry=e, entry_point=point, install_dir=tmp_path, workspace=tmp_path / "ws",
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs={"task": task}, connection=connection, model=model,
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32,
                      risk_socket=broker.RISK_INSIDE)


def test_a_codex_agent_gets_exactly_codexs_own_controls(tmp_path):
    from adapters._shared import host_agents
    from adapters.codex_adapter import runner as codex_runner

    e = _entry()
    if e is None or registry.get("codex") is None or install.installed(registry.get("codex")) is None:
        pytest.skip("Bernstein or Codex is not listed and installed here")
    ctx = _fake_ctx(tmp_path, "api_key", "openai/gpt-5.4")
    assert host_agents.choose(ctx, e.manifest.agents) == "codex"
    h = host_agents.prepare(ctx, "codex", tmp_path / "bin")
    own = codex_runner.RUNNER.prepare(_host_ctx(ctx, "codex", tmp_path))
    # Every option its own adapter gives it, but the per-run ones (model, folder, output file,
    # JSON events) the orchestrator gives, and its prompt; with its own sub-agents off (the
    # orchestrator runs the agents).
    own_flags = list(host_agents.without_subagents("codex", own.argv[2:-1], own.env)[0])
    assert "-c" in own_flags and "agents.enabled=false" in own_flags
    assert not any(f.startswith(("model_catalog_json", "agents.max")) for f in own_flags)
    for per_run in ("-m", "-C", "-o"):
        i = own_flags.index(per_run)
        del own_flags[i:i + 2]
    own_flags.remove("--json")
    # Neither its own grant nor Bernstein's (ANTHROPIC_API_KEY, in the environment Bernstein
    # passes on) reaches a command it runs.
    i = own_flags.index('shell_environment_policy.exclude=["HASKAP_CODEX_GRANT"]')
    own_flags[i] = ('shell_environment_policy.exclude=["HASKAP_CODEX_GRANT", "HASKAP_HOST_GRANT", '
                    '"ANTHROPIC_API_KEY"]')
    assert list(h.flags) == own_flags
    # Its grant reaches it from Bernstein's environment (HASKAP_HOST_GRANT), never written into
    # its wrapper, which any program in the jail could read.
    assert h.orchestrator_env == {"HASKAP_HOST_GRANT": ctx.proxy_token}
    assert ctx.proxy_token not in (tmp_path / "bin" / "codex").read_text()
    assert h.env["HASKAP_CODEX_GRANT"] == ctx.proxy_token and "OPENAI_API_KEY" not in h.env
    assert h.env["HASKAP_RISK_SOCKET"] == broker.RISK_INSIDE
    wrapper = (tmp_path / "bin" / "codex").read_text()
    assert "hooks.PreToolUse" in wrapper and "pretooluse_hook.py" in wrapper
    assert 'web_search="disabled"' in wrapper


def test_a_claude_agent_gets_exactly_claude_codes_own_controls(tmp_path, monkeypatch):
    from adapters._shared import host_agents

    e = _entry()
    cc_entry = registry.get("claude-code")
    if e is None or cc_entry is None or install.installed(cc_entry) is None:
        pytest.skip("Bernstein or Claude Code is not listed and installed here")
    from harness.subscription import claude_code as cc

    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD})
    signin = tmp_path / "signin"
    signin.mkdir()
    monkeypatch.setattr(cc, "config_dir", lambda *a, **k: signin)
    ctx = _fake_ctx(tmp_path, "claude_sub", "claude-code/claude-sonnet-4-6")
    assert host_agents.choose(ctx, e.manifest.agents) == "claude-code"
    h = host_agents.prepare(ctx, "claude-code", tmp_path / "bin")
    flags = list(h.flags)
    assert flags[flags.index("--setting-sources") + 1] == ""
    settings = json.loads(flags[flags.index("--settings") + 1])
    assert "pretooluse_hook.py" in json.dumps(settings["hooks"]["PreToolUse"])
    assert settings["disableSkillShellExecution"] is True
    assert "--strict-mcp-config" in flags
    denied = flags[flags.index("--disallowedTools") + 1].split(",")
    assert {"WebSearch", "WebFetch"} <= set(denied)
    # On the plan its own launch reads its turns from Haskap's session program; the
    # orchestrator gives its agent its own prompt instead.
    for per_run in ("-p", "--model", "--max-turns", "--output-format", "--input-format",
                    "--replay-user-messages"):
        assert per_run not in flags
    # Its permission controls are its adapter's own, never Claude Code's default mode.
    assert flags[flags.index("--permission-mode") + 1] == "dontAsk"
    assert "--allowedTools" in flags
    # On the plan: its own sign-in, through the gate, the risk socket named.
    assert h.env["CLAUDE_CONFIG_DIR"] == str(signin)
    assert h.env["HTTPS_PROXY"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert h.env["NO_PROXY"] == "127.0.0.1,localhost"
    assert h.env["HASKAP_RISK_SOCKET"] == broker.RISK_INSIDE
    assert signin in h.rw
    assert "ANTHROPIC_API_KEY" not in h.env
    # Its own grant's variable and Bernstein's (in the environment Bernstein passes on) never
    # reach a command its shell runs (its tool shell leaves them out).
    assert h.env["HASKAP_CLIENT_ONLY"].split(",") == ["ANTHROPIC_AUTH_TOKEN",
                                                       "HASKAP_HOST_GRANT",
                                                       "ANTHROPIC_API_KEY"]


def _host_ctx(ctx, host: str, tmp_path: Path):
    import dataclasses

    entry = registry.get(host)
    point = next(p for p in entry.manifest.entry_points if p.id == "change")
    placeholder = tmp_path / "own-task.md"
    placeholder.write_text("x\n")
    scratch = ctx.scratch / "hosts" / host
    return dataclasses.replace(ctx, entry=entry, entry_point=point,
                               install_dir=install.installed(entry), scratch=scratch,
                               inputs={"task": placeholder})


def test_the_broker_lets_it_read_only_its_agents_installations(tmp_path, monkeypatch):
    e = _entry()
    if e is None:
        pytest.skip("Bernstein is not listed in this checkout")
    agent_home = tmp_path / "agent-home"
    agent_home.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    inst = tmp_path / "inst"
    inst.mkdir()
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    homes = {"bernstein": inst, "claude-code": agent_home, "codex": agent_home}
    real_get = registry.get
    monkeypatch.setattr(install, "installed", lambda entry: homes.get(entry.id))
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(registry, "get", lambda i, base=None: real_get(i))
    ptmp = tmp_path / "ptmp"
    ptmp.mkdir()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    for ro, ok in (([str(agent_home)], True), ([str(other)], False)):
        req = {"op": "launch", "entry": "bernstein", "proxy_socket": "/tmp/relay.sock",
               "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": ro,
                        "rw": [str(ws)]}}
        if ok:
            b.command(req)
        else:
            with pytest.raises(broker.Refused, match="may not read"):
                b.command(req)


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry()
    codex = registry.get("codex") if e is not None else None
    return (e is not None and codex is not None and install.installed(e) is not None
            and install.installed(codex) is not None and _bwrap_works())


@pytest.mark.skipif(not _ready(), reason="Bernstein or Codex is not installed here, or no sandbox")
def test_two_agents_compete_jailed_and_the_tested_winner_is_kept(tmp_path):
    outcome, stand = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    assert (tmp_path / "ws" / "hello.txt").read_text() == "hello from bernstein\n"
    assert not (tmp_path / "ws" / "blocked.txt").exists()
    # Bernstein's own runtime files stay out of the change.
    assert not (tmp_path / "ws" / ".sdd").exists()
    record = json.loads((tmp_path / "out" / "compete.json").read_text())
    assert len(record["candidates"]) == 2
    assert all(c["tests_passing"] for c in record["candidates"])
    assert all(c["files"] == ["hello.txt"] for c in record["candidates"])
    assert all(c["review"]["score"] == 0.8 for c in record["candidates"])
    assert record["winner"] in (1, 2)
    # Every model request came through the relay with the run's grant, and both agents' (and
    # both reviews') requests were answered.
    reqs = stand.responses()
    assert reqs and all(r["authorized"] for r in reqs)
    blocked = [i for r in reqs for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"
               and "Haskap's safety check did not allow" in str(i.get("output"))]
    assert len(blocked) >= 2
    assert sum("Score the candidate diff" in json.dumps(r["body"]) for r in reqs) == 2


def test_a_wrapper_finds_its_grant_in_its_orchestrator_but_a_confined_command_cannot(tmp_path):
    import subprocess

    from adapters._shared import grant_env
    from adapters._shared.injail import confine

    shared = ROOT / "adapters" / "_shared" / "injail"
    token = "hx-" + "w" * 32
    env = {"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": token,
           **grant_env.kept("HASKAP_HOST_GRANT")}
    find = ["/usr/bin/python3", "-I", str(shared / "host_grant.py"), "HASKAP_HOST_GRANT"]
    # Bernstein gives its agent an environment of its own, without the grant: the wrapper
    # finds it in the orchestrator's process (here: the shell holding it).
    got = subprocess.run(["/bin/sh", "-c", 'env -i "$@"', "sh", *find], env=env,
                         capture_output=True, text=True, timeout=60, check=True)
    assert got.stdout == token
    if confine.abi() < confine.MIN_ABI:
        return
    # A command started through Haskap's tool shell (as one an agent runs) cannot.
    got = subprocess.run(["/usr/bin/python3", "-I", str(shared / "tool_shell.py"), *find],
                         env=env, capture_output=True, text=True, timeout=60, check=True)
    assert got.stdout == ""


@pytest.mark.skipif(not _ready(), reason="Bernstein or Codex is not installed here, or no sandbox")
def test_the_test_command_it_runs_cannot_read_the_runs_grant(tmp_path):
    # The person's test command, which Bernstein runs itself on each attempt's code, looks
    # for the run's grant everywhere a program in its jail could (tests/support/grant_probe.py).
    outcome, _stand = scenario(tmp_path, TESTS + " && " + grant_probe.command() + " > probe.txt")
    assert outcome.status == "completed", outcome
    for n in (1, 2):
        probed = (tmp_path / "scratch" / "compete" / f"attempt-{n}" / "probe.txt").read_text()
        # Neither in its own environment nor in Bernstein's process or any other: it ran
        # through Haskap's tool shell, without the grant, in a Landlock domain of its own.
        assert grant_probe.found(probed) == "none", probed


if __name__ == "__main__":
    import sys

    run_dir = Path(tempfile.mkdtemp(prefix="bernstein-scenario-", dir="/var/tmp"))
    got, _stand = scenario(run_dir)
    print(run_dir, got)
    sys.exit(0 if got.status == "completed" else 1)
