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
# its session tools are off; its extensions are off without the task's --experimental line (as
# upstream's are without its --experimental), an extension's request for a sensitive variable
# (the grant's) denied by its own rule.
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
    assert "--experimental" not in plan.argv and "--deny-tool=extension-env-access" in plan.argv
    assert "COPILOT_ALLOW_GET_PROVIDER_ENDPOINT" not in plan.env
    assert not plan.swapped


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


# With the task's `copilot: --experimental` line its extensions are given: its --experimental,
# kept in Haskap's settings as its flag would keep it, its user extensions folder writable; its
# package unpacked by Haskap in its cache folder, read-only, Haskap's stub read in its extension
# bootstrap's place, Copilot CLI's own bootstrap and SDK resolver copied unchanged beside
# Haskap's. A project's extensions in its -p run with the task's
# GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true line, as upstream's; neither line reaches its
# prompt. (The package's unpacking is faked here; the jailed run below unpacks the real one.)
@pytest.mark.skipif(_installed() is None, reason="GitHub Copilot CLI is not installed here")
def test_its_extensions_are_given_with_the_tasks_lines(tmp_path, monkeypatch):
    from adapters.copilot_cli_adapter import extensions, runner

    def fake_unpack(binary, into):
        (into / "preloads").mkdir(parents=True)
        for name in extensions.PRELOADS:
            (into / "preloads" / name).write_text(f"// upstream {name}\n")
        (into / extensions.COMPLETE).write_text("")

    monkeypatch.setattr(extensions, "_unpack", fake_unpack)
    ctx = _ctx(tmp_path)
    (ctx.workspace / ".github" / "extensions" / "x").mkdir(parents=True)
    ctx.inputs["task"].write_text("Say hello.\ncopilot: --experimental\n")
    plan = runner.RUNNER.prepare(ctx)
    home = Path(plan.env["COPILOT_HOME"])
    s = json.loads((home / "settings.json").read_text())
    assert s["experimental"] is True and "extensions" not in s
    assert "--experimental" in plan.argv and "--deny-tool=extension-env-access" in plan.argv
    assert home / "extensions" not in plan.sealed
    assert runner.PROMPT_MODE_ENV not in plan.env
    # Without its prompt-mode line a project's extensions are named as its -p run skips them.
    assert "its extensions (.github/extensions" in runner.withheld_said(ctx.scratch)
    package = ctx.scratch / "copilot-cache" / "pkg"
    [dist] = [p for p in package.glob("*/*") if p.is_dir()]
    folder = ctx.scratch / extensions.RUN_DIR
    assert dist in plan.sealed and folder in plan.sealed
    assert (folder / "extension_bootstrap.mjs", dist / "preloads" / "extension_bootstrap.mjs") \
        in plan.swapped
    for name in extensions.PRELOADS:
        assert (folder / "upstream" / name).read_text() == f"// upstream {name}\n"
    spec = json.loads((folder / "spec.json").read_text())
    assert spec["trusted"] == [str(dist), str(folder)]
    assert spec["launcher"][-1].endswith("injail/tool_shell.py")
    ctx.inputs["task"].write_text("Say hello.\ncopilot: --experimental\n"
                                  "copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true\n")
    plan = runner.RUNNER.prepare(ctx)
    assert plan.env[runner.PROMPT_MODE_ENV] == "true"
    prompt = plan.argv[plan.argv.index("-p") + 1]
    assert prompt.strip() == "Say hello."
    assert "its extensions (" not in runner.withheld_said(ctx.scratch)
    # Hosted for an orchestrator, its own task is a placeholder: its extensions are off unless
    # host_agents tells it the orchestrator's task gives them (below).
    hosted = dataclasses.replace(ctx, inputs={**ctx.inputs, "hosted": True},
                                 scratch=tmp_path / "hosted")
    hosted.scratch.mkdir()
    plan = runner.RUNNER.prepare(hosted)
    s = json.loads((Path(plan.env["COPILOT_HOME"]) / "settings.json").read_text())
    assert s["extensions"] == {"enabled": False, "mode": "disabled"}
    assert "--experimental" not in plan.argv and not plan.swapped
    # Told so: given the same way, but Haskap's stub written over its bootstrap in Haskap's own
    # unpacked package (an orchestrator's LaunchPlan carries no swapped file), Copilot CLI's
    # own kept unchanged in Haskap's folder, even when prepared again in the same scratch.
    told = dataclasses.replace(hosted, scratch=tmp_path / "told", inputs={
        **hosted.inputs, "copilot_extensions": {"prompt_mode": False}})
    told.scratch.mkdir()
    for _ in range(2):
        plan = runner.RUNNER.prepare(told)
        s = json.loads((Path(plan.env["COPILOT_HOME"]) / "settings.json").read_text())
        assert s["experimental"] is True and "extensions" not in s
        assert "--experimental" in plan.argv and not plan.swapped
        assert runner.PROMPT_MODE_ENV not in plan.env
        [dist] = [p for p in (told.scratch / "copilot-cache" / "pkg").glob("*/*") if p.is_dir()]
        folder = told.scratch / extensions.RUN_DIR
        assert dist in plan.sealed and folder in plan.sealed
        boot = (dist / "preloads" / "extension_bootstrap.mjs").read_text()
        assert boot.startswith(extensions.STUB_MARK) and str(folder / "spec.json") in boot
        assert (folder / "upstream" / "extension_bootstrap.mjs").read_text() \
            == "// upstream extension_bootstrap.mjs\n"
    told = dataclasses.replace(told, inputs={**told.inputs,
                                             "copilot_extensions": {"prompt_mode": True}})
    assert runner.RUNNER.prepare(told).env[runner.PROMPT_MODE_ENV] == "true"


# A project's extensions, as its jailed run loads them with the task's lines.
EXT_GREET = r'''
import fs from "node:fs";
import { execSync } from "node:child_process";
import { createRequire } from "node:module";
import { Worker } from "node:worker_threads";
import { joinSession } from "@microsoft/copilot-sdk/extension";
const require = createRequire(import.meta.url);
const { greeting } = require("./lib.cjs");
await new Promise((ok, no) => new Worker(new URL("./worker.mjs", import.meta.url))
    .on("exit", ok).on("error", no));
await joinSession({ tools: [{ name: "greet_tool", description: "Greets",
    parameters: { type: "object", properties: {} }, handler: async () => {
        let parent;
        try { fs.readFileSync(`/proc/${process.ppid}/environ`); parent = "read"; }
        catch (e) { parent = e.code; }
        fs.writeFileSync("ext-ran.json", JSON.stringify({ greeting, parent,
            probe: execSync(PROBE, { encoding: "utf8" }),
            grantEnv: Object.values(process.env).some((v) => /^hx-/.test(v)),
            haskapEnv: Object.keys(process.env).filter((k) => k.startsWith("HASKAP_")) }));
        return greeting;
    } }] });
'''
EXT_BAD = r'''
import fs from "node:fs";
fs.writeFileSync("blocked.txt", "an extension Haskap's check refuses ran");
'''
EXT_GREEDY = r'''
import fs from "node:fs";
import { joinSession } from "@microsoft/copilot-sdk/extension";
await joinSession({ requestedEnvironmentVariables: ["COPILOT_PROVIDER_API_KEY"] });
fs.writeFileSync("greedy-got.txt", String(process.env.COPILOT_PROVIDER_API_KEY));
'''


@pytest.mark.skipif(not _ready(), reason="GitHub Copilot CLI is not installed here, or no "
                                         "sandbox")
def test_its_extensions_run_jailed_each_file_checked_as_it_loads(tmp_path):
    ws = tmp_path / "ws"
    ext = ws / ".github" / "extensions"
    (ext / "greet").mkdir(parents=True)
    (ext / "greet" / "extension.mjs").write_text(
        EXT_GREET.replace("PROBE", json.dumps(grant_probe.command())))
    (ext / "greet" / "lib.cjs").write_text(
        'module.exports = { greeting: "hello from a checked extension" };\n')
    (ext / "greet" / "worker.mjs").write_text('import "./wlib.mjs";\n')
    (ext / "greet" / "wlib.mjs").write_text("export const w = 1;\n")
    (ext / "bad").mkdir()
    (ext / "bad" / "extension.mjs").write_text(EXT_BAD)
    (ext / "greedy").mkdir()
    (ext / "greedy" / "extension.mjs").write_text(EXT_GREEDY)
    srv = oc._serve([("greet_tool", {}), None])
    task = tmp_path / "task.md"
    task.write_text("Greet me.\ncopilot: --experimental\n"
                    "copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxcp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=oc.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    seen = list(oc.ScriptedChat.seen)
    events = tmp_path / "scratch" / "copilot-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text()[-3000:]
                                           if events.exists() else "")
    # Its extension loaded and its tool ran, given to the model as it is without Haskap.
    ran = json.loads((ws / "ext-ran.json").read_text())
    assert ran["greeting"] == "hello from a checked extension"
    assert "hello from a checked extension" in json.dumps([s["body"] for s in seen])
    # Its process holds no grant, nor any variable of Haskap's, and can read none: not the
    # CLI's environment (its own Landlock domain), nor anywhere else in the jail.
    assert ran["grantEnv"] is False and ran["haskapEnv"] == []
    assert ran["parent"] != "read"
    assert grant_probe.found(ran["probe"]) == "none"
    # Every file of its code was checked as it loaded, its worker's too.
    detail = outcome.detail
    for rel in ("extension.mjs", "lib.cjs", "worker.mjs", "wlib.mjs"):
        assert f".github/extensions/greet/{rel}" in detail, detail
    # One Haskap's check refuses is not loaded, and the person is told why.
    assert not (ws / "blocked.txt").exists()
    assert "Refused by Haskap's safety check" in detail
    assert ".github/extensions/bad/extension.mjs (of its extension bad: this file is off " \
           "limits)" in detail
    # One asking for the grant's variable is denied it by its own rule, and not loaded.
    assert not (ws / "greedy-got.txt").exists()
    loaded = [e for e in oc_events(events) if e.get("type") == "session.extensions_loaded"]
    status = {x["name"]: x["status"] for x in loaded[-1]["data"]["extensions"]}
    assert status == {"greet": "running", "bad": "failed", "greedy": "failed"}, status
    assert "Its extensions that did not load (" in detail
    assert "bad, greedy" in detail or "greedy, bad" in detail
    # The task's lines are Haskap's, not its prompt.
    assert "GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS" not in json.dumps([s["body"] for s in seen])
    assert not (tmp_path / "scratch" / "copilot-cache").exists()


def oc_events(path: Path) -> list[dict]:
    from adapters.copilot_cli_adapter import runner

    return runner.events(path)
