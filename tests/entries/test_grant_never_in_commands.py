# tests/entries/test_grant_never_in_commands.py
# Purpose: Checks that the run's grant token never reaches a command an entry runs for its
#   model, where the entry's own launch is what keeps it out (the jailed runs of Codex,
#   OpenCode, goose and the extracted agents check it end to end in their own tests): every
#   host agent's launch names the variable it reads the token from as one no command may see
#   (Codex's shell environment policy, Claude Code's tool shell, OpenCode's plugin, goose's
#   shell, mini-swe-agent's environment class), and mini-swe-agent's environment class, run
#   on its pinned installation, gives a command none of them and puts them back for its model
#   client after.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import install, registry
from harness.paths import harness_root

TOKEN = "hx-" + "g" * 32
SHIM = harness_root() / "adapters" / "mini_swe_agent_adapter" / "shim"
SHARED = harness_root() / "adapters" / "_shared" / "injail"


def _token_vars(env: dict) -> set[str]:
    return {k for k, v in env.items() if v == TOKEN}


@pytest.mark.parametrize("entry,model", [("opencode", "openai/gpt-5.5"),
                                         ("goose", "openai/gpt-5.5"),
                                         ("mini-swe-agent", "openai/gpt-5.5")])
def test_each_launch_names_its_grants_variables_as_never_a_commands(tmp_path, entry, model):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.entries.contract import RunContext

    e = registry.get(entry)
    if e is None:
        pytest.skip(f"{entry} is not listed here")
    for d in ("ws", "out", "scratch", "inst"):
        (tmp_path / d).mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text("Do it.\n", encoding="utf-8")
    point = e.manifest.entry_points[0]
    ctx = RunContext(entry=e, entry_point=point,
                     install_dir=install.installed(e) or tmp_path / "inst",
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "scratch", inputs={"task": task},
                     connection="api_key", model=model, proxy_port=broker.PROXY_PORT,
                     proxy_token=TOKEN, risk_socket=broker.RISK_INSIDE)
    try:
        plan = entry_run.load_runner(e).prepare(ctx)
    except ValueError as exc:
        pytest.skip(f"{entry} cannot be prepared here: {exc}")
    held = _token_vars(plan.env)
    assert held, plan.env
    assert set(plan.env["HASKAP_CLIENT_ONLY"].split(",")) == held


SEARCH = "hx-" + "s" * 32


# An orchestrator's Codex, in its jail, on a run that may search (a skill pack's web access):
# neither grant is written in its wrapper, which every program of the jail can read, nor on its
# command line; its commands see neither, nor the variables the wrapper reads them from.
@pytest.mark.skipif(sys.platform == "win32", reason="its Windows form gives its values apart")
@pytest.mark.parametrize("host,orchestrator", [("codex", "bernstein"), ("goose", "spec-kit")])
def test_an_orchestrators_agent_has_no_grant_in_its_wrapper(tmp_path, monkeypatch, host,
                                                           orchestrator):
    from adapters._shared import host_agents
    from adapters.codex_adapter import runner as codex
    from harness.entries import broker, homes
    from harness.entries.contract import RunContext

    e, agent = registry.get(orchestrator), registry.get(host)
    if e is None or agent is None or install.installed(agent) is None:
        pytest.skip(f"{orchestrator} or {host} is not listed and installed here")
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "homes" / i)
    for d in ("ws", "out", "scratch", "inst"):
        (tmp_path / d).mkdir()
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "scratch", inputs={}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT, proxy_token=TOKEN,
                     search_token=SEARCH, risk_socket=broker.RISK_INSIDE)
    h = host_agents.prepare(ctx, host, tmp_path / "bin")
    text = (tmp_path / "bin" / h.command).read_text(encoding="utf-8")
    assert "HASKAP_FETCH_URL" in text, "it has Haskap's web tools"
    for grant in (TOKEN, SEARCH):
        assert grant not in text and grant not in json.dumps(h.flags)
    assert h.orchestrator_env == {"HASKAP_HOST_GRANT": TOKEN, "HASKAP_HOST_SEARCH": SEARCH}
    if host == "goose" and sys.platform.startswith("linux"):
        # Behind Haskap's relay, which holds both.
        assert "grant_relay.py" in " ".join(map(str, h.prefix))
        return
    policy = next(f for f in h.flags if f.startswith("shell_environment_policy.exclude="))
    kept = json.loads(policy.split("=", 1)[1])
    assert {codex.KEY_ENV, "HASKAP_SEARCH_TOKEN", "HASKAP_HOST_GRANT",
            "HASKAP_HOST_SEARCH"} <= set(kept)


def test_codex_tells_its_shell_policy_to_leave_its_grant_out():
    from adapters.codex_adapter import runner as codex

    # (On Windows the values its MCP servers are reached by too: adapters/codex_adapter.)
    extra = ', "HASKAP_MCP_*"' if sys.platform == "win32" else ""
    assert codex.command_env_exclude() == \
        f'shell_environment_policy.exclude=["{codex.KEY_ENV}"{extra}]'
    nested = codex.nested_settings("http://127.0.0.1:1", "OPENAI_API_KEY", "hook")["after"]
    assert 'shell_environment_policy.exclude=["OPENAI_API_KEY"]' in nested


def _mswea_python() -> Path | None:
    e = registry.get("mini-swe-agent")
    found = install.installed(e) if e is not None else None
    py = Path(found) / "venv" / "bin" / "python" if found else None
    return py if py is not None and py.exists() else None


@pytest.mark.skipif(_mswea_python() is None, reason="mini-swe-agent is not installed as pinned")
def test_mini_swe_agents_environment_class_gives_a_command_no_grant(tmp_path):
    # Haskap's environment class on mini-swe-agent's own local environment, the safety check
    # answering yes (a stand-in risk_client): a command sees neither grant variable, and
    # afterwards the process has them again for its model client.
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "risk_client.py").write_text("def ask(command, cwd):\n    return True, 'fine'\n", encoding="utf-8")
    probe = ('for v in OPENAI_API_KEY ANTHROPIC_API_KEY; do eval "test -n \\"\\${$v+x}\\"" '
             '&& echo "$v present" || echo "$v absent"; done')
    script = (
        "import json, os\n"
        "from haskap_mswea_env import CheckedEnvironment\n"
        f"env = CheckedEnvironment(cwd={json.dumps(str(tmp_path))})\n"
        f"out = env.execute({{'command': {json.dumps(probe)}}})\n"
        "print(json.dumps({'out': out['output'], 'after': sorted(k for k in "
        "('OPENAI_API_KEY', 'ANTHROPIC_API_KEY') if os.environ.get(k))}))\n")
    got = subprocess.run(
        [str(_mswea_python()), "-c", script], capture_output=True, text=True, timeout=120,
        check=True, cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
             "PYTHONPATH": f"{SHIM}:{stub}:{SHARED}",
             "OPENAI_API_KEY": TOKEN, "ANTHROPIC_API_KEY": TOKEN, "MSWEA_SILENT_STARTUP": "1",
             "MSWEA_CONFIGURED": "1", "MSWEA_GLOBAL_CONFIG_DIR": str(tmp_path / "cfg"),
             "HASKAP_CLIENT_ONLY": "OPENAI_API_KEY,ANTHROPIC_API_KEY"})
    res = json.loads(got.stdout.strip().splitlines()[-1])
    assert "OPENAI_API_KEY absent" in res["out"] and "ANTHROPIC_API_KEY absent" in res["out"]
    assert res["after"] == ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]
