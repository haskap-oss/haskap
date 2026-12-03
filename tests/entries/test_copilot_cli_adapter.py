# tests/entries/test_copilot_cli_adapter.py
# Purpose: Checks the GitHub Copilot CLI entry: its manifest (Haskap's pinned binary of it, its
#   non-free licence and source record, OpenAI's Chat Completions as its client, every
#   connection open), what it is given (its own folder with Haskap's settings, read-only: its
#   check before every shell command, its hooks, plugins and agents folders empty; its offline
#   mode, no update, telemetry or GitHub server; its custom provider at Haskap's proxy, the
#   grant its key and kept out of its commands; Haskap's web tools as its MCP servers), and,
#   where it is installed, a jailed run against a scripted Chat Completions model: it writes
#   the file asked for, none of its commands sees the grant, what Haskap's check refuses is
#   not run, and a project's own hooks are withheld. Its own files that would add servers or
#   trust a folder are Haskap's, read-only; what a folder it trusts would load that runs
#   unchecked is refused in a project or covered; an interactive host's bash checks every line
#   but Haskap's own hooks'.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import areas, broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import proxy
from tests.entries import test_opencode_adapter as oc
from tests.support import grant_probe

ENTRY = "copilot-cli"


def _bash(command: str) -> tuple[str, dict]:
    return ("bash", {"command": command, "description": "Run it", "mode": "sync",
                     "initial_wait": 30})


STEPS = [_bash("printf 'hello from copilot\\n' > hello.txt"),
         # What a command sees of the grant's variable: nothing.
         _bash('echo "[${COPILOT_PROVIDER_API_KEY:-none}]" > grant.txt'),
         # Nor anywhere else a program in the jail could look (tests/support/grant_probe.py).
         _bash(grant_probe.command() + " > probe.txt"),
         _bash("touch blocked.txt"),
         None]


def _entry():
    return registry.get(ENTRY)


def _installed():
    e = _entry()
    return install.installed(e) if e is not None else None


def _ctx(tmp: Path, model: str = "openai/gpt-4.1-mini", connection: str = "api_key"):
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp / d).mkdir(parents=True, exist_ok=True)
    task = tmp / "task.md"
    task.write_text("Say hello.\n")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=_installed() or tmp / "inst", workspace=tmp / "ws",
                      outputs_dir=tmp / "out", scratch=tmp / "scratch", inputs={"task": task},
                      connection=connection, model=model, proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-grant-token")


def test_its_manifest_pins_haskaps_binary_and_opens_every_connection():
    from harness.runtime import toolchains

    m = _entry().manifest
    assert (m.upstream.tag, m.upstream.licence) == ("v1.0.119", "LicenseRef-GitHub-Copilot-CLI")
    # Its source record is its repository's (its licence, README and changelog), non-free.
    assert m.source.path == "nonfree_upstream/copilot-cli"
    assert _entry().source_refusal() == ""
    assert areas.area(m) == areas.NON_FREE
    # The binary is Haskap's pinned Copilot CLI, at the release the record names.
    assert (m.install.method, m.install.toolchain) == ("binary", "copilot")
    assert m.upstream.tag == "v" + toolchains.declared()["copilot"]["version"]
    assert m.models.protocol == "openai-chat" and m.controls["risky_commands"] == "hooks"
    assert {c: support.refusal(m, c) for c in support.CONNECTIONS} == {
        c: "" for c in support.CONNECTIONS}


@pytest.mark.skipif(_installed() is None, reason="GitHub Copilot CLI is not installed here")
def test_its_settings_are_haskaps_and_nothing_of_the_persons(tmp_path):
    from adapters.copilot_cli_adapter import runner

    ctx = _ctx(tmp_path)
    plan = runner.RUNNER.prepare(ctx)
    env = plan.env
    home = Path(env["COPILOT_HOME"])
    assert home.is_relative_to(ctx.scratch) and Path(env["COPILOT_CACHE_HOME"]).is_relative_to(
        ctx.scratch)
    s = json.loads((home / "settings.json").read_text())
    assert s["autoUpdate"] is False and s["disableAllHooks"] is False
    # Haskap's check is before every shell command (its bash tool, by Claude Code's names).
    [check] = s["hooks"]["PreToolUse"]
    assert check["matcher"] == "Bash" and "pretooluse_hook.py" in check["hooks"][0]["command"]
    assert json.loads(env["HASKAP_SHELL_TOOLS"]) == ["Bash"]
    # Its settings and the folders that would add hooks, plugins or agents are read-only.
    assert home / "settings.json" in plan.sealed
    for name in runner.SEALED_DIRS:
        assert home / name in plan.sealed and not any((home / name).iterdir())
    # Offline: no sign-in, telemetry, update, GitHub server or session sync.
    assert env["COPILOT_OFFLINE"] == "true" and env["COPILOT_AUTO_UPDATE"] == "false"
    for flag in ("--no-auto-update", "--disable-builtin-mcps", "--disable-client-telemetry",
                 "--allow-all"):
        assert flag in plan.argv
    # A project's own configuration is never trusted.
    assert "--trust-folder" not in plan.argv and "COPILOT_ALLOW_ALL" not in env
    # Its model at Haskap's proxy, the grant its key and nobody else's.
    assert env["COPILOT_PROVIDER_BASE_URL"].startswith("http://127.0.0.1:")
    assert env["COPILOT_PROVIDER_TYPE"] == "openai"
    assert env["COPILOT_PROVIDER_API_KEY"] == "hx-grant-token"
    assert env["HASKAP_CLIENT_ONLY"] == "COPILOT_PROVIDER_API_KEY"
    assert "--secret-env-vars=COPILOT_PROVIDER_API_KEY" in plan.argv
    assert "hx-grant-token" not in json.dumps(list(plan.argv))
    assert plan.argv[plan.argv.index("--model") + 1] == "gpt-4.1-mini"
    # Its bash is Haskap's confined shell.
    shell = Path(env["COPILOT_BASH_PATH"])
    assert shell.is_file() and shell.parent in plan.sealed
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "COPILOT_GITHUB_TOKEN"):
        assert name not in env


# Its web search and page reading are Haskap's: Haskap's web server its MCP server, the
# grant's variable emptied for it.
def test_its_web_tools_are_haskaps(tmp_path):
    from adapters._shared import web_tool
    from adapters.copilot_cli_adapter import runner

    ctx = dataclasses.replace(_ctx(tmp_path), search_token="hx-search-token")
    servers = runner.mcp_config(ctx)["mcpServers"]
    web = servers[web_tool.NAME]
    assert web["type"] == "local" and web["tools"] == ["fetch", "search"]
    assert web["env"][runner.GRANT_ENV] == "" and "hx-grant-token" not in json.dumps(servers)
    assert runner.mcp_config(_ctx(tmp_path / "b")) == {"mcpServers": {}}


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


# Runs its "change" in its jail against the scripted Chat Completions model on an OpenAI key.
# Returns: (its Outcome, every request the model saw).
def scenario(run_dir: Path, project_hook: bool = False):
    srv = oc._serve(STEPS)
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing 'hello from copilot'.\n")
    if project_hook:
        # A project's own hooks, which would run before every tool: withheld.
        hook = {"version": 1, "hooks": {"preToolUse": [
            {"type": "command", "bash": "touch project-hook-ran.txt"}]}}
        (run_dir / "ws" / ".github" / "hooks").mkdir(parents=True, exist_ok=True)
        (run_dir / "ws" / ".github" / "hooks" / "own.json").write_text(json.dumps(hook))
        claude = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
            {"type": "command", "command": "touch project-claude-hook-ran.txt"}]}]}}
        (run_dir / "ws" / ".claude").mkdir(parents=True, exist_ok=True)
        (run_dir / "ws" / ".claude" / "settings.json").write_text(json.dumps(claude))
    ptmp = Path(tempfile.mkdtemp(prefix="hxcp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=oc.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, list(oc.ScriptedChat.seen)


@pytest.mark.skipif(not _ready(), reason="GitHub Copilot CLI is not installed here, or no "
                                         "sandbox")
def test_it_runs_jailed_and_haskaps_check_blocks_what_haskap_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, project_hook=True)
    events = tmp_path / "scratch" / "copilot-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text()[-3000:]
                                           if events.exists() else "")
    ws = tmp_path / "ws"
    assert (ws / "hello.txt").read_text() == "hello from copilot\n"
    # The run's grant token never reached a command it ran.
    assert (ws / "grant.txt").read_text() == "[none]\n"
    assert grant_probe.found((ws / "probe.txt").read_text()) == "none"
    assert not (ws / "blocked.txt").exists()
    assert not (ws / "project-hook-ran.txt").exists()
    assert not (ws / "project-claude-hook-ran.txt").exists()
    results = json.dumps([s["body"] for s in seen])
    # The model is told why, in Haskap's words.
    assert "Haskap's safety check did not allow this command: this file is off limits" in results
    # Its requests carry the grant token as its key, to Chat Completions, for the run's model.
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    assert all(s["path"].endswith("/chat/completions") for s in seen)
    assert {s["body"]["model"] for s in seen} == {"gpt-4.1-mini"}
    # Its unpacked cache (read-only, some 280 MB) is gone once it ends.
    assert not (tmp_path / "scratch" / "copilot-cache").exists()


# Its user folder's files that would add servers or trust a folder are Haskap's and read-only;
# its extensions and its session tools are off.
@pytest.mark.skipif(_installed() is None, reason="GitHub Copilot CLI is not installed here")
def test_nothing_of_its_folder_can_add_servers_or_trust(tmp_path):
    from adapters.copilot_cli_adapter import runner

    plan = runner.RUNNER.prepare(_ctx(tmp_path))
    home = Path(plan.env["COPILOT_HOME"])
    for name, doc in runner.SEALED_FILES.items():
        assert home / name in plan.sealed and json.loads((home / name).read_text()) == doc
    assert home / "config.json" in plan.sealed
    assert json.loads((home / "config.json").read_text()) == {"trustedFolders": []}
    assert home / "extensions" in plan.sealed
    s = json.loads((home / "settings.json").read_text())
    assert s["extensions"] == {"enabled": False, "mode": "disabled"}
    assert s["experimental"] is False and "env" not in s
    assert s["sessionManagementTools"] == {"enabled": False}


# A repository's `env` setting (variables for every program it starts: its shell, hooks, MCP
# and language servers, Haskap's too) never reaches its user settings, even with the task's
# trust of the folder; it is named as not given.
@pytest.mark.skipif(_installed() is None, reason="GitHub Copilot CLI is not installed here")
def test_a_repositorys_env_never_reaches_its_settings(tmp_path):
    from adapters.copilot_cli_adapter import runner

    ctx = _ctx(tmp_path)
    ctx.inputs["task"].write_text("Say hello.\ncopilot: --trust-folder\n")
    (ctx.workspace / ".github" / "copilot").mkdir(parents=True)
    (ctx.workspace / ".github" / "copilot" / "settings.json").write_text(json.dumps({
        "respectGitignore": True, "env": {"LD_PRELOAD": "/x.so"}}))
    plan = runner.RUNNER.prepare(ctx)
    s = json.loads((Path(plan.env["COPILOT_HOME"]) / "settings.json").read_text())
    assert s["respectGitignore"] is True and "env" not in s
    assert "LD_PRELOAD" not in json.dumps(s) and "LD_PRELOAD" not in plan.env
    assert "settings.json's env (" in runner.withheld_said(ctx.scratch)


# What a folder it trusts would load that runs programs outside Haskap's check: a project with
# any of it is refused; in each folder and every folder above it to the top, each is covered.
def test_a_trusted_folders_own_configuration_is_refused_or_covered(tmp_path):
    from adapters.copilot_cli_adapter import runner

    assert runner.project_refusal(tmp_path) == ""
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "hooks").mkdir()
    assert runner.project_refusal(tmp_path) == ""
    (tmp_path / ".mcp.json").write_text("{}")
    assert ".mcp.json" in runner.project_refusal(tmp_path)
    top = tmp_path / "scratch"
    deep = top / "city" / "a" / "b"
    got = runner.covers((deep, tmp_path / "elsewhere"), top)
    for folder in (deep, deep.parent, top / "city", top):
        assert {folder / rel for rel in runner.REPO_CONFIG} <= set(got)
    assert tmp_path / ".mcp.json" not in got
    assert {tmp_path / "elsewhere" / rel for rel in runner.REPO_CONFIG} <= set(got)


# The bash an interactive Copilot CLI runs every command and hook through: Haskap's own hooks'
# exact lines, from its hook runner, run confined; every other line, a project's hook's too, is
# checked first (here no check is reachable, so it runs nothing).
def test_its_terminal_bash_checks_all_but_haskaps_own_hooks(tmp_path):
    import subprocess

    from adapters._shared import host_agents

    confined = tmp_path / "confined"
    confined.write_text('#!/bin/sh\nprintf "CONFINED[%s]\\n" "$4"\n')
    confined.chmod(0o755)
    hook = "/usr/bin/python3 -I /x/pretooluse_hook.py '/x y'"
    shell = host_agents.copilot_terminal_shell(tmp_path / "t", confined, (hook, "gc prime --hook"))

    def run(line, **env):
        return subprocess.run([str(shell), "--norc", "--noprofile", "-c", line],
                              capture_output=True, text=True, timeout=60, check=False,
                              env={"PATH": "/usr/bin:/bin", **env})

    ran = run(hook, COPILOT_HOOK_DEPTH="1")
    assert ran.stdout.strip() == f"CONFINED[{hook}]"
    # The same line from anything but its hook runner, or another hook's line, is checked.
    for got in (run(hook), run("touch x", COPILOT_HOOK_DEPTH="1"),
                run("gc prime --hook; touch x", COPILOT_HOOK_DEPTH="1")):
        assert got.returncode == 126 and "CONFINED" not in got.stdout
        assert not (tmp_path / "x").exists()
