# tests/entries/test_kimi_cli_adapter.py
# Purpose: Checks the Kimi CLI entry: its manifest (its release wheel and its workspace's
#   packages, on its own hash-locked environment, Apache-2.0, OpenAI's Chat Completions as its
#   client, every connection open), that the wheels it runs are its pinned source byte for
#   byte, what it is given (its own folder in the run's scratch, nothing of the person's;
#   Haskap's config.toml, read-only: its one provider at Haskap's proxy, the grant its key from
#   its own variable and never in a file, its telemetry off, Haskap's check before every shell
#   command, failing closed; Haskap's agent files with its own web tools off in its agent and
#   each sub-agent; its plugins and bin folders read-only; Haskap's web tools as its MCP
#   servers; its grant guarded), and, where it is installed, a jailed run against a scripted
#   Chat Completions model: it writes the file asked for, none of its commands sees the grant,
#   what Haskap's check refuses is not run and the model is told why. Hosted interactively
#   (Gas City's terminal): its shell mode's lines through Haskap's checked shell, by its grant
#   guard (its hooks' left to /bin/sh), an orchestrator's hooks after Haskap's check. Its web
#   interface and visualizer served jailed (one prompt through the web interface against the
#   scripted model, its worker handed the grant under the guard; the visualizer given none).
#   On Windows, the same in Windows' sandbox: its shell commands in Haskap's BusyBox (as Git
#   Bash), its hooks by cmd.exe, its MCP servers' values given by its grant guard; hosted
#   interactively it is not (Gas City runs only on Linux).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import json
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path

import pytest

from harness.entries import areas, broker, install, registry, support, terminal_words
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import proxy
from tests.entries import test_opencode_adapter as oc
from tests.support import grant_probe
from tests.support.sources import assert_source

ENTRY = "kimi-cli"
ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "catalog_upstream" / "kimi-cli"
TOKEN = "hx-" + "k" * 32
WINDOWS = sys.platform == "win32"
# The folder its private temporary folders go in: /tmp, or on Windows the system's own.
PTMP = None if WINDOWS else "/tmp"
# What Windows' Python needs to start at all, for a program run with an environment of its own.
WIN_ENV = {"SystemRoot": __import__("os").environ.get("SystemRoot", r"C:\Windows")} \
    if WINDOWS else {}


def _shell(command: str) -> tuple[str, dict]:
    return ("Shell", {"command": command, "timeout": 60})


STEPS = [_shell("printf 'hello from kimi\\n' > hello.txt"),
         # What a command sees of the grant's variable: nothing.
         _shell('echo "[${OPENAI_API_KEY:-none}]" > grant.txt'),
         # Nor anywhere else a program in the jail could look (tests/support/grant_probe.py).
         _shell(grant_probe.command() + " > probe.txt"),
         _shell("touch blocked.txt"),
         # A background command is checked as well.
         ("Shell", {"command": "touch blocked.txt", "run_in_background": True,
                    "description": "Touch it in the background", "timeout": 60}),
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
    task.write_text("Say hello.\n", encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=_installed() or tmp / "inst", workspace=tmp / "ws",
                      outputs_dir=tmp / "out", scratch=tmp / "scratch", inputs={"task": task},
                      connection=connection, model=model, proxy_port=broker.PROXY_PORT,
                      proxy_token=TOKEN)


def test_its_manifest_pins_its_release_and_opens_every_connection():
    m = _entry().manifest
    assert (m.upstream.tag, m.upstream.licence) == ("1.51.0", "Apache-2.0")
    assert m.upstream.commit == "5c7db06c24a175b17a3fb44fa58872235c1888e8"
    assert_source(_entry())
    assert areas.area(m) == areas.MAIN
    assert m.models.protocol == "openai-chat" and m.controls["risky_commands"] == "hooks"
    lock = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    for pin in ("kimi-cli==1.51.0 \\", "kosong==0.56.0 \\", "pykaos==0.9.0 \\"):
        assert pin in lock, pin
    # Every connection, on Windows too (its lock's Windows wheels, its ripgrep's Windows build).
    assert "windows-x64" in m.platforms
    assert {c: support.refusal(m, c) for c in support.CONNECTIONS} == {
        c: "" for c in support.CONNECTIONS}


# Returns: The bytes of source file ``path``: a link's target's (git on Windows checks a link
#   out as a file holding its target's relative path, as its core.symlinks is off there).
def _source_bytes(path: Path) -> bytes:
    data = path.read_bytes()
    if sys.platform == "win32" and len(data) < 256 and b"\n" not in data:
        target = path.parent / data.decode("utf-8", "replace")
        if target.is_file():
            return target.read_bytes()
    return data


# Its installed wheels (every file their RECORD lists under their packages) are the pinned
# source: kimi-cli's src/, its workspace's packages/kosong and packages/kaos; kimi-cli's build
# adds only its web and visualiser pages (built from web/ and vis/) and its build record,
# which names the pinned commit.
def test_the_release_it_runs_is_the_pinned_source():
    inst = _installed()
    if inst is None:
        pytest.skip("Kimi CLI is not installed here")
    site = install.venv_site_packages(inst / "venv")[0]
    built = ("kimi_cli/web/static/", "kimi_cli/vis/static/")
    for dist, package, root in (("kimi_cli-1.51.0", "kimi_cli/", SOURCE / "src"),
                                ("kosong-0.56.0", "kosong/", SOURCE / "packages/kosong/src"),
                                ("pykaos-0.9.0", "kaos/", SOURCE / "packages/kaos/src")):
        record = (site / f"{dist}.dist-info" / "RECORD").read_text(encoding="utf-8").splitlines()
        names = [r.split(",")[0] for r in record if r.startswith(package)]
        assert names, dist
        for name in names:
            if name.startswith(built):
                continue
            if name == "kimi_cli/_build_info.py":
                assert "@5c7db06c24a1" in (site / name).read_text(encoding="utf-8")
                continue
            assert (root / name).is_file(), name
            assert (site / name).read_bytes() == _source_bytes(root / name), name
    from adapters.kimi_cli_adapter import runner

    assert (inst / "bin" / runner.RG).is_file()


@pytest.mark.skipif(_installed() is None, reason="Kimi CLI is not installed here")
def test_its_configuration_is_haskaps_and_nothing_of_the_persons(tmp_path):
    from adapters.kimi_cli_adapter import runner

    ctx = _ctx(tmp_path)
    plan = runner.RUNNER.prepare(ctx)
    env, argv = plan.env, list(plan.argv)
    # Started by Haskap's grant guard, its JSON messages kept in its scratch (on Windows by
    # the system Python, claude_code_adapter.runner.streamed).
    if WINDOWS:
        assert argv[:2] == ["/usr/bin/python3", "-I"] and argv[2].endswith("agent_start.py")
    else:
        assert argv[:3] == ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"']
    guard = next(i for i, a in enumerate(argv) if a.endswith("grant_run.py"))
    assert argv[guard + 1].endswith("haskap_kimi_start.py")
    # (Print mode is away-from-keyboard of itself: kimi_cli/cli, runtime_afk.)
    assert "--print" in argv
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("-p") + 1] == "Say hello."
    # Its folder in the run's scratch, nothing of the person's.
    share = Path(env["KIMI_SHARE_DIR"])
    assert share.is_relative_to(ctx.scratch) and Path(env["HOME"]) == share.parent
    assert env["KIMI_DISABLE_TELEMETRY"] == "1" and env["KIMI_CLI_NO_AUTO_UPDATE"] == "1"
    config = Path(argv[argv.index("--config-file") + 1])
    doc = tomllib.loads(config.read_text(encoding="utf-8"))
    assert config in plan.sealed and doc["telemetry"] is False
    # Its one provider is Haskap's proxy, its one model the run's; the grant is in no file.
    assert doc["default_model"] == "haskap"
    assert doc["providers"]["haskap"] == {"type": "openai_legacy", "api_key": "",
                                          "base_url": f"http://127.0.0.1:{ctx.proxy_port}"}
    assert doc["models"]["haskap"]["model"] == "gpt-4.1-mini"
    assert doc["models"]["haskap"]["max_context_size"] > 0
    assert env["OPENAI_API_KEY"] == TOKEN and env["HASKAP_CLIENT_ONLY"] == "OPENAI_API_KEY"
    assert TOKEN not in json.dumps(argv) and TOKEN not in config.read_text(encoding="utf-8")
    # Haskap's check is before every shell command, and what it cannot decide is refused.
    [hook] = doc["hooks"]
    assert hook["event"] == "PreToolUse" and hook["matcher"] == "^(Shell)$"
    assert "pretooluse_hook.py" in hook["command"] and hook["command"].endswith("|| exit 2")
    assert json.loads(env["HASKAP_SHELL_TOOLS"]) == ["Shell"]
    # Its agent and each sub-agent without its own web tools; the files read-only.
    agent = Path(argv[argv.index("--agent-file") + 1])
    assert agent.parent in plan.sealed
    a = json.loads(agent.read_text(encoding="utf-8"))["agent"]
    assert a["extend"] == "default" and set(a["exclude_tools"]) == set(runner.WEB_TOOLS)
    assert set(a["subagents"]) == {"coder", "explore", "plan"}
    for name in a["subagents"]:
        sub = json.loads((agent.parent / f"{name}.yaml").read_text(encoding="utf-8"))["agent"]
        assert not set(runner.WEB_TOOLS) & set(sub.get("allowed_tools") or ())
        assert set(runner.WEB_TOOLS) <= set(sub["exclude_tools"])
        assert "kimi_cli.tools.agent:Agent" in sub["exclude_tools"]
    # Its plugins (programs of their own) none, its bin the pinned ripgrep alone, read-only.
    assert share / "plugins" in plan.sealed and not any((share / "plugins").iterdir())
    assert share / "bin" in plan.sealed
    assert [p.name for p in (share / "bin").iterdir()] == [runner.RG]
    if WINDOWS:
        # (A copy there: a link to a file needs a privilege.)
        assert (share / "bin" / runner.RG).read_bytes() == \
            (ctx.install_dir / "bin" / runner.RG).read_bytes()
        # Its shell Haskap's BusyBox as Git Bash, read-only; its hooks' shell cmd.exe.
        bash = Path(env["KIMI_CLI_GIT_BASH_PATH"])
        assert bash.name == "bash.exe" and bash.parent in plan.sealed
        assert Path(env["ComSpec"]).name.lower() == "cmd.exe"
    else:
        assert (share / "bin" / "rg").resolve() == (ctx.install_dir / "bin" / "rg").resolve()
    mcp = Path(argv[argv.index("--mcp-config-file") + 1])
    assert mcp in plan.sealed and json.loads(mcp.read_text(encoding="utf-8")) == {"mcpServers": {}}
    for name in ("KIMI_API_KEY", "KIMI_BASE_URL", "MOONSHOT_API_KEY"):
        assert name not in env


# Its hook's own line refuses what Haskap's check cannot decide: its hooks let a command run
# when a hook ends with any code but 2 (or cannot start), so a check that fails another way
# (no answer, a program that is not there) must still end with 2.
@pytest.mark.skipif(_installed() is None, reason="Kimi CLI is not installed here")
def test_its_check_fails_closed(tmp_path):
    import subprocess

    from adapters.kimi_cli_adapter import runner

    ctx = _ctx(tmp_path)
    runner.RUNNER.prepare(ctx)
    [hook] = tomllib.loads((ctx.scratch / runner.CONFIG).read_text(encoding="utf-8"))["hooks"]
    event = json.dumps({"tool_name": "Shell", "tool_input": {"command": "ls"}, "cwd": "/"})
    env = {"PATH": "/usr/bin:/bin", "HASKAP_SHELL_TOOLS": '["Shell"]',
           "HASKAP_RISK_SOCKET": str(tmp_path / "no-such.sock"), **WIN_ENV}
    for command in (hook["command"],
                    hook["command"].replace("pretooluse_hook.py", "no_such_hook.py")):
        # (As its hooks run: by asyncio.create_subprocess_shell, cmd.exe on Windows.)
        got = subprocess.run(command if WINDOWS else ["/bin/sh", "-c", command], input=event,
                             text=True, env=env, shell=WINDOWS, capture_output=True,
                             timeout=120, check=False)
        assert got.returncode == 2, (command, got.stderr)


# Its own agent files, as Kimi CLI itself resolves them: its default agent's tools less its own
# web tools, each sub-agent's too.
@pytest.mark.skipif(_installed() is None, reason="Kimi CLI is not installed here")
def test_kimi_cli_reads_its_agent_files_without_its_web_tools(tmp_path):
    import subprocess

    from adapters.kimi_cli_adapter import runner

    ctx = _ctx(tmp_path)
    python, package = runner.installed(ctx)
    agent = runner.write_agent(tmp_path / "agent", package, "Mind the notes.")
    code = ("import json, sys\n"
            "from kimi_cli.agentspec import load_agent_spec\n"
            "a = load_agent_spec(__import__('pathlib').Path(sys.argv[1]))\n"
            "out = {'main': [t for t in a.tools if t not in a.exclude_tools],\n"
            "       'notes': a.system_prompt_args.get('ROLE_ADDITIONAL')}\n"
            "for n, s in a.subagents.items():\n"
            "    b = load_agent_spec(s.path)\n"
            "    t = b.allowed_tools if b.allowed_tools is not None else b.tools\n"
            "    out[n] = [x for x in t if x not in b.exclude_tools]\n"
            "print(json.dumps(out))\n")
    got = json.loads(subprocess.run([str(python), "-I", "-c", code, str(agent)], check=True,
                                    capture_output=True, text=True, timeout=300,
                                    env={"HOME": str(tmp_path), **WIN_ENV}).stdout)
    assert got["notes"] == "Mind the notes."
    assert "kimi_cli.tools.shell:Shell" in got["main"] and runner.AGENT_TOOL in got["main"]
    for name, tools in got.items():
        if name != "notes":
            assert not set(runner.WEB_TOOLS) & set(tools), name
    assert "kimi_cli.tools.shell:Shell" in got["coder"]


# Its web search and page reading are Haskap's: Haskap's web server its MCP server, the
# grant's variable emptied for it.
def test_its_web_tools_are_haskaps(tmp_path):
    from adapters._shared import web_tool
    from adapters._shared.injail import helper_bin
    from adapters.kimi_cli_adapter import runner

    ctx = dataclasses.replace(_ctx(tmp_path), search_token="hx-search-token")
    servers = runner.mcp_config(ctx)["mcpServers"]
    web = servers[web_tool.NAME]
    assert web["env"][runner.GRANT_ENV] == "" and TOKEN not in json.dumps(servers)
    if WINDOWS:
        # Haskap's interpreter; each value a variable its grant guard fills in, given in its
        # environment (the jail rewrites an environment, never a file).
        from harness.subscription import codex_runtime

        assert web["command"] == codex_runtime.system_python()
        env = runner.RUNNER.prepare(ctx).env
        for name, value in web["env"].items():
            if name != runner.GRANT_ENV:
                assert env[value[2:-1]] == web_tool.servers(ctx)[web_tool.NAME]["env"][name]
    else:
        assert [web["command"], *web["args"]] == helper_bin.argv(web_tool.SCRIPT)
    assert runner.mcp_config(_ctx(tmp_path / "b")) == {"mcpServers": {}}


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


# Runs its "change" in its jail against the scripted Chat Completions model on an OpenAI key.
# Returns: (its Outcome, every request the model saw).
def scenario(run_dir: Path):
    srv = oc._serve(STEPS)
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing 'hello from kimi'.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxkm-", dir=PTMP))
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


@pytest.mark.skipif(not _ready(), reason="Kimi CLI is not installed here, or no sandbox")
def test_it_runs_jailed_and_haskaps_check_blocks_what_haskap_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path)
    events = tmp_path / "scratch" / "kimi-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text(encoding="utf-8")[-3000:]
                                           if events.exists() else "")
    ws = tmp_path / "ws"
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello from kimi\n"
    # The run's grant token never reached a command it ran.
    assert (ws / "grant.txt").read_text(encoding="utf-8") == "[none]\n"
    if not WINDOWS:
        # (The probe reads Linux's /proc.)
        assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert not (ws / "blocked.txt").exists()
    results = json.dumps([s["body"] for s in seen])
    # The model is told why, in Haskap's words, for the foreground and the background command.
    why = "Haskap's safety check did not allow this command: this file is off limits"
    assert results.count(why) >= 2
    # Its requests carry the grant token as its key, to Chat Completions, for the run's model,
    # and offer neither of its own web tools.
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    assert all(s["path"].endswith("/chat/completions") for s in seen)
    assert {s["body"]["model"] for s in seen} == {"gpt-4.1-mini"}
    offered = {t["function"]["name"] for s in seen for t in s["body"].get("tools") or ()}
    assert "Shell" in offered and not offered & {"FetchURL", "SearchWeb"}


# Its grant guard with a checked shell (an interactive Kimi CLI's): every line the program runs
# through asyncio.create_subprocess_shell goes to that shell (`SHELL -c LINE`), but those its
# hook runner's module runs, which stay /bin/sh's.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="its shell mode is checked for an interactive Kimi CLI, which only "
                           "Gas City hosts, and Gas City runs only on Linux")
def test_its_shell_mode_lines_go_through_the_checked_shell(tmp_path):
    import subprocess

    shared = ROOT / "adapters" / "_shared" / "injail"
    shell = tmp_path / "checked"
    shell.write_text('#!/bin/sh\nprintf "CHECKED[%s]\\n" "$2"\n', encoding="utf-8")
    shell.chmod(0o755)
    pkg = tmp_path / "prog" / "hxdemo"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "hooks.py").write_text(
        "import asyncio\n"
        "async def run(line):\n"
        "    p = await asyncio.create_subprocess_shell(line, stdout=asyncio.subprocess.PIPE)\n"
        "    return (await p.communicate())[0].decode()\n", encoding="utf-8")
    (pkg / "__main__.py").write_text(
        "import asyncio\nfrom hxdemo import hooks\n"
        "async def main():\n"
        "    p = await asyncio.create_subprocess_shell('echo typed',"
        " stdout=asyncio.subprocess.PIPE)\n"
        "    print('shell:', (await p.communicate())[0].decode().strip())\n"
        "    print('hook:', (await hooks.run('echo hooked')).strip())\n"
        "asyncio.run(main())\n", encoding="utf-8")
    done = subprocess.run(
        ["/usr/bin/python3", str(shared / "grant_run.py"), "--checked-shell", str(shell),
         "--unchecked-shell-from", "hxdemo.hooks", "hxdemo"],
        cwd=tmp_path / "prog", capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin"})
    assert done.returncode == 0, done.stderr
    assert "shell: CHECKED[echo typed]" in done.stdout
    assert "hook: hooked" in done.stdout


# Kimi CLI hosted interactively (Gas City's): its terminal is offered (each shell-mode line
# through Haskap's checked shell, by its grant guard), with an orchestrator's hooks added to
# Haskap's configuration after Haskap's check; never a PreToolUse hook of the orchestrator's.
@pytest.mark.skipif(_installed() is None or WINDOWS,
                    reason="Kimi CLI is not installed here, or this is Windows, where it is not "
                           "hosted interactively (Gas City runs only on Linux)")
def test_an_interactive_kimi_has_its_shell_mode_checked(tmp_path):
    import subprocess

    from adapters._shared import host_agents

    ctx = _ctx(tmp_path)
    with pytest.raises(ValueError, match="PreToolUse"):
        host_agents.prepare(ctx, ENTRY, tmp_path / "bin0", interactive=True,
                            hooks=[{"event": "PreToolUse", "command": "true"}])
    h = host_agents.prepare(ctx, ENTRY, tmp_path / "bin", interactive=True,
                            hooks=[{"event": "SessionStart", "command": "echo hi",
                                    "timeout": 30}])
    at = h.flags.index("--checked-shell")
    shell = Path(h.flags[at + 1])
    assert h.flags[at + 2:at + 4] == ("--unchecked-shell-from", host_agents.KIMI_HOOKS_MODULE)
    assert shell.parent in h.sealed and "checked_shell.py" in shell.read_text(encoding="utf-8")
    conf = tomllib.loads(Path(h.flags[h.flags.index("--config-file") + 1]).read_text(encoding="utf-8"))
    assert [x["event"] for x in conf["hooks"]] == ["PreToolUse", "SessionStart"]
    stand = tmp_path / "kimi-standin"
    stand.write_text("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\n", encoding="utf-8")
    stand.chmod(0o755)
    wrapper = tmp_path / "wrapped-kimi"
    wrapper.write_text(host_agents.wrapper_text(dataclasses.replace(h, binary=stand)), encoding="utf-8")
    wrapper.chmod(0o755)
    env = {"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": TOKEN}
    done = subprocess.run([str(wrapper), "--yolo", "--no-thinking", "--config-file",
                           ".kimi/config.toml"], capture_output=True, text=True, timeout=30,
                          env=env, check=False)
    args = [ln[4:] for ln in done.stdout.splitlines() if ln.startswith("arg ")]
    assert done.returncode == 0 and args[-2:] == ["--yolo", "--no-thinking"], done.stderr
    assert ".kimi/config.toml" not in args
    refused = subprocess.run([str(wrapper), "web"], capture_output=True, text=True, timeout=30,
                             env=env, check=False)
    assert refused.returncode == 64


# Its ACP server, hosted (Gas City's `kimi --yolo --no-thinking acp`): Haskap's launcher takes
# Haskap's options (the terminal's), then "--" and Kimi CLI's own arguments, which it leaves to
# Kimi CLI; nothing else is taken.
def test_its_acp_launcher_takes_haskaps_options_then_kimis_own():
    import importlib.util

    from adapters.kimi_cli_adapter import runner as kimi

    spec = importlib.util.spec_from_file_location("haskap_kimi_acp", kimi.ACP_LAUNCHER)
    acp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(acp)
    got, afk, theirs = acp.split(["--afk", "--config-file", "c.toml", "--agent-file", "a.yaml",
                                  "--mcp-config-file", "m.json", "--add-dir", "/lib", "--",
                                  "--yolo", "--no-thinking", "acp"])
    assert afk and theirs == ["--yolo", "--no-thinking", "acp"]
    assert got["--config-file"] == ["c.toml"] and got["--add-dir"] == ["/lib"]
    with pytest.raises(SystemExit):
        acp.split(["--model", "x", "--config-file", "c", "--agent-file", "a",
                   "--mcp-config-file", "m", "--", "acp"])
    with pytest.raises(SystemExit):
        acp.split(["--config-file", "c", "acp"])
    flags = ("/g/grant_run.py", "--checked-shell", "/s/bash", "kimi_cli", "--afk",
             "--config-file", "c.toml")
    assert kimi.acp_server_flags(flags) == ("/g/grant_run.py", "--checked-shell", "/s/bash",
                                            str(kimi.ACP_LAUNCHER), "--afk", "--config-file",
                                            "c.toml", "--")


# Its web interface and tracing visualizer: served on its jail's loopback (Haskap's preview),
# with Haskap's configuration and MCP servers at its share folder's own places, read-only; its
# web server started under the grant guard handing each session's worker on to the same guard
# (Haskap's worker script: its agent file Haskap's); the visualizer given no grant.
@pytest.mark.skipif(_installed() is None, reason="Kimi CLI is not installed here")
def test_its_web_interface_and_visualizer_are_served_with_haskaps_controls(tmp_path):
    from adapters.kimi_cli_adapter import runner

    m = _entry().manifest
    assert m.sandbox.preview and {"web", "vis"} <= {p.id for p in m.entry_points}
    for which in ("web", "vis"):
        point = next(p for p in m.entry_points if p.id == which)
        ctx = dataclasses.replace(_ctx(tmp_path / which), entry_point=point)
        plan = runner.RUNNER.prepare(ctx)
        argv, env = list(plan.argv), plan.env
        share = Path(env["KIMI_SHARE_DIR"])
        assert argv[1].endswith("grant_run.py")
        assert argv[-3:] == ["kimi_cli", which, "--no-open"] if which == "vis" else \
            argv[-5:-1] == [str(runner.WEB_SERVER), which, "--no-open", "--port"]
        assert {share / "config.toml", share / "mcp.json"} <= set(plan.sealed)
        conf = tomllib.loads((share / "config.toml").read_text(encoding="utf-8"))
        assert conf["hooks"][0]["event"] == "PreToolUse" and "|| exit 2" in conf["hooks"][0][
            "command"]
        assert TOKEN not in (share / "config.toml").read_text(encoding="utf-8")
        if which == "web":
            assert argv[2:4] == ["--hand-on", f"{runner.WORKER_MODULE}={runner.WEB_WORKER}"]
            assert env["OPENAI_API_KEY"] == TOKEN and "OPENAI_API_KEY" in env[
                "HASKAP_CLIENT_ONLY"]
            assert Path(env["HASKAP_KIMI_AGENT_FILE"]).is_file()
            assert runner.WEB_WORKER.parent in plan.ro
            # Its server's key: with the grant, kept from what it starts, and on no command line.
            key = terminal_words.opening(ctx.scratch / "p", int(argv[-1]))["token"]
            assert env[runner.WEB_KEY_ENV] == key and key not in " ".join(argv)
            assert runner.WEB_KEY_ENV in env["HASKAP_CLIENT_ONLY"].split(",")
        else:
            assert "OPENAI_API_KEY" not in env and TOKEN not in json.dumps(env)
    # The person's Library files: read-only, a folder of each web session's workspace scope.
    lib = tmp_path / "library"
    lib.mkdir()
    point = next(p for p in m.entry_points if p.id == "web")
    ctx = dataclasses.replace(_ctx(tmp_path / "lib"), entry_point=point,
                              inputs={"library": lib})
    plan = runner.RUNNER.prepare(ctx)
    assert json.loads(plan.env["HASKAP_KIMI_ADD_DIRS"]) == [str(lib)] and lib in plan.ro
    assert lib not in plan.rw


# A web session's worker adds the Library folder to its session's workspace scope, as
# --add-dir does (haskap_kimi_acp._add_dirs).
@pytest.mark.skipif(_installed() is None, reason="Kimi CLI is not installed here")
def test_its_web_workers_sessions_get_the_library_folder(tmp_path):
    import subprocess
    import textwrap

    from adapters.kimi_cli_adapter import runner

    python, _package = runner.installed(_ctx(tmp_path / "c"))
    script = tmp_path / "check.py"
    script.write_text(textwrap.dedent(f"""
        import asyncio, importlib.util, sys
        from pathlib import Path
        spec = importlib.util.spec_from_file_location("w", {str(runner.WEB_WORKER)!r})
        w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
        import kimi_cli.app as app
        seen = []
        async def create(session, **kw):
            seen.append((list(session.state.additional_dirs), str(kw.get("agent_file"))))
        app.KimiCLI.create = staticmethod(create)
        sys.path.insert(0, str(Path({str(runner.WEB_WORKER)!r}).parent))
        import haskap_kimi_acp
        haskap_kimi_acp._add_dirs = lambda s, d: s.state.additional_dirs.extend(map(str, d))
        class S:
            def __init__(self):
                self.state = type("St", (), {{"additional_dirs": []}})()
        w.install(Path("/a/agent.yaml"), [Path("/lib")])
        asyncio.run(app.KimiCLI.create(S()))
        print(seen)
    """), encoding="utf-8")
    out = subprocess.run([str(python), "-I", str(script)], capture_output=True, text=True,
                         timeout=300, check=False)
    assert out.stdout.strip() == str([([str(Path("/lib"))], str(Path("/a/agent.yaml")))]), \
        out.stderr


# The grant guard's hand-on: a worker started as `python -m MODULE` (a module named) is started
# under grant_run.py with the held grant, confined; any other launch gets none of it.
# (On Windows too, where no program is given a preexec_fn: Windows' Popen refuses one.)
def test_its_grant_guard_hands_its_web_workers_on(tmp_path):
    import subprocess
    import sys

    script = tmp_path / "server.py"
    worker = tmp_path / "worker.py"
    # (A program of its own reports what it sees: on Windows Python, as there is no sh.)
    see = ("[sys.executable, '-c', 'import os; print(os.environ.get(\"GRANT\", \"none\"))']"
           if WINDOWS else "['sh', '-c', 'echo ${GRANT:-none}']")
    base = {"PATH": "/usr/bin:/bin", **WIN_ENV}
    worker.write_text(
        "import os, subprocess, sys\n"
        "own = os.environ.get('GRANT', 'none')\n"
        f"child = subprocess.run({see}, capture_output=True,"
        " text=True).stdout.strip()\n"
        "print(own, child, sys.argv[1:], os.environ.get('HASKAP_CONFINED'))\n", encoding="utf-8")
    script.write_text(
        "import asyncio, subprocess, sys\n"
        "async def go():\n"
        "    p = await asyncio.create_subprocess_exec(sys.executable, '-m', 'some.worker', 's1',"
        f" stdout=asyncio.subprocess.PIPE, env={{**{base!r},"
        " 'HASKAP_CLIENT_ONLY': 'GRANT'})\n"
        "    print((await p.communicate())[0].decode().strip())\n"
        "asyncio.run(go())\n"
        "print(subprocess.run([sys.executable, '-c', 'import os; print(os.environ.get(\"GRANT\","
        " \"none\"))'], capture_output=True, text=True).stdout.strip())\n", encoding="utf-8")
    grant_run = ROOT / "adapters" / "_shared" / "injail" / "grant_run.py"
    got = subprocess.run([sys.executable, str(grant_run), "--hand-on",
                          f"some.worker={worker}", str(script)],
                         env={**base, "GRANT": "hx-secret", "HASKAP_CLIENT_ONLY": "GRANT"},
                         capture_output=True, text=True, timeout=60, check=False)
    lines = got.stdout.strip().splitlines()
    assert got.returncode == 0, got.stderr
    # The worker holds the grant (read in its own process), its own command does not; any
    # other program the server starts has none.
    assert lines[0].startswith("hx-secret none ['s1']"), lines
    assert lines[1] == "none"


WEB_STEPS = [_shell('echo "[${OPENAI_API_KEY:-none}]" > grant.txt'),
             _shell(grant_probe.command() + " > probe.txt"),
             # Its server's key is nowhere a command can read it, and without it the server answers nothing.
             _shell("curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5494/api/sessions/ > tried.txt; "
                    "cat /proc/[0-9]*/environ /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' '\\n' "
                    "| grep -a '[K]IMI_WEB_SESSION_TOKEN=\\|^--auth-toke[n]' > key.txt; true"),
             _shell("touch blocked.txt"),
             None]


# A WebSocket client over the preview's bridge (text frames): connects to ``path`` on loopback
# ``port`` in the jail.
class _Socket:
    def __init__(self, where: Path, port: int, path: str):
        import base64
        import os
        import socket

        if WINDOWS:
            from harness.ui import previews

            self.s = previews.connect(where)
        else:
            self.s = socket.socket(socket.AF_UNIX)
            here = Path.cwd()
            os.chdir(where)
            try:
                self.s.connect("bridge.sock")
            finally:
                os.chdir(here)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall(f"{port}\nGET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                       "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        self.s.settimeout(1.0)
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            self.buf += self.s.recv(65536)
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        assert b" 101 " in head.split(b"\r\n", 1)[0], head

    def send(self, obj) -> None:
        import os
        import struct

        payload = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                                bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else
                                bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    # Returns: The next text message (parsed), or None when none came in ``timeout`` seconds.
    def recv(self, timeout: float = 1.0):
        import struct
        import time

        end = time.monotonic() + timeout
        while True:
            if len(self.buf) >= 2:
                n, at = self.buf[1] & 0x7F, 2
                if n == 126 and len(self.buf) >= 4:
                    n, at = struct.unpack(">H", self.buf[2:4])[0], 4
                elif n == 127 and len(self.buf) >= 10:
                    n, at = struct.unpack(">Q", self.buf[2:10])[0], 10
                if (n < 126 or at > 2) and len(self.buf) >= at + n:
                    op, payload = self.buf[0] & 0x0F, self.buf[at:at + n]
                    self.buf = self.buf[at + n:]
                    if op == 1:
                        return json.loads(payload)
                    continue
            if time.monotonic() > end:
                return None
            try:
                got = self.s.recv(65536)
            except TimeoutError:
                continue
            if not got:
                return None
            self.buf += got


# Jailed: its web interface served on its jail's loopback; through Haskap's preview bridge a
# session is created and one prompt sent, as its page does; its worker runs it against the
# scripted model with the grant as its key, the person's approvals answered; none of its commands
# sees the grant, and what Haskap's check refuses is not run; stopped as the person stops it.
@pytest.mark.skipif(not _ready(), reason="Kimi CLI is not installed here, or no sandbox")
def test_jailed_its_web_interface_runs_a_prompt(tmp_path):
    import socket
    import threading
    import time
    import urllib.parse  # noqa: F401

    srv = oc._serve(WEB_STEPS)
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxkw-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    controls = entry_run.Controls()
    where = tmp_path / "scratch" / entry_run.PREVIEW_DIR
    box: dict = {}
    key = ""

    def go():
        box["outcome"] = entry_run.run_entry(
            ENTRY, "web", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-4.1-mini",
            checker=oc.Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            controls=controls)

    def http(method: str, path: str, body=None) -> tuple[int, object]:
        import os

        if WINDOWS:
            from harness.ui import previews

            s = previews.connect(where)
        else:
            s = socket.socket(socket.AF_UNIX)
            here = Path.cwd()
            os.chdir(where)
            try:
                s.connect("bridge.sock")
            finally:
                os.chdir(here)
        data = json.dumps(body).encode() if body is not None else b""
        s.sendall(f"5494\n{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:5494\r\n"
                  f"Authorization: Bearer {key}\r\n"
                  f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n"
                  "Connection: close\r\n\r\n".encode() + data)
        s.settimeout(30)
        got = b""
        while chunk := s.recv(65536):
            got += chunk
        s.close()
        head, _, rest = got.partition(b"\r\n\r\n")
        if b"chunked" in head.lower():
            out, rest2 = b"", rest
            while rest2:
                size, _, rest2 = rest2.partition(b"\r\n")
                n = int(size, 16)
                if not n:
                    break
                out, rest2 = out + rest2[:n], rest2[n + 2:]
            rest = out
        return int(head.split()[1]), json.loads(rest or b"null")

    run = threading.Thread(target=go, daemon=True)
    run.start()
    said: list = []
    try:
        # (Windows' sandbox starts in minutes when other runs start theirs.)
        deadline = time.monotonic() + (600 if WINDOWS else 180)
        ports: list = []
        while 5494 not in ports and time.monotonic() < deadline and run.is_alive():
            try:
                ports = json.loads((where / "ports.json").read_text(encoding="utf-8")).get("ports", [])
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        assert 5494 in ports, (ports, box)
        assert http("GET", "/api/sessions/")[0] == 401
        key = terminal_words.opening(where, 5494)["token"]
        code, session = http("POST", "/api/sessions/", {"work_dir": str(ws)})
        assert code == 200, session
        sock = _Socket(where, 5494, f"/api/sessions/{session['session_id']}/stream?token={key}")
        # (As its page does: initialize first, or its worker sends it no approval request.)
        sock.send({"jsonrpc": "2.0", "method": "initialize", "id": "i1",
                   "params": {"protocol_version": "1.10",
                              "client": {"name": "haskap-test", "version": "1"}}})
        sock.send({"jsonrpc": "2.0", "method": "prompt", "id": "p1",
                   "params": {"user_input": "Check the grant, then touch blocked.txt."}})
        end = time.monotonic() + 240
        done = False
        while time.monotonic() < end and not done:
            msg = sock.recv(2.0)
            if msg is None:
                continue
            said.append(msg)
            if msg.get("method") == "request":
                payload = (msg.get("params") or {}).get("payload") or {}
                sock.send({"jsonrpc": "2.0", "id": msg["id"],
                           "result": {"request_id": payload.get("id"), "response": "approve"}})
            elif msg.get("id") == "p1" and ("result" in msg or "error" in msg):
                done = True
        assert done, said[-10:]
    finally:
        controls.stop.set()
        run.join(120)
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    seen = list(oc.ScriptedChat.seen)
    outcome = box.get("outcome")
    assert outcome is not None and outcome.status in ("stopped", "completed"), outcome
    # Its worker's requests carry the grant as its key, for the run's model, without its own
    # web tools (Haskap's agent file).
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    offered = {t["function"]["name"] for s in seen for t in s["body"].get("tools") or ()}
    assert "Shell" in offered and not offered & {"FetchURL", "SearchWeb"}
    assert (ws / "grant.txt").read_text(encoding="utf-8") == "[none]\n"
    if not WINDOWS:
        assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
        assert (ws / "tried.txt").read_text(encoding="utf-8") == "401"
        assert (ws / "key.txt").read_text(encoding="utf-8") == ""
    assert not (ws / "blocked.txt").exists()
    assert "Haskap's safety check did not allow this command" in json.dumps(
        [s["body"] for s in seen])


# Jailed: its tracing visualizer served on its jail's loopback, its page and its session list
# answering through Haskap's preview bridge; stopped as the person stops it.
@pytest.mark.skipif(not _ready(), reason="Kimi CLI is not installed here, or no sandbox")
def test_jailed_its_visualizer_is_served(tmp_path):
    from tests.support import preview_run

    with preview_run.serving(ENTRY, "vis", tmp_path, "", 5495) as page:
        assert 5495 in page.ports, page.ports
        got = page.get(5495, "/")
        assert b" 200 " in got.split(b"\r\n", 1)[0], got[:300]
        assert b" 200 " in page.get(5495, "/api/vis/sessions").split(b"\r\n", 1)[0]
    assert page.outcome is not None and page.outcome.status in ("stopped", "completed"), \
        page.outcome


# Its skill folders are added to an extra_skill_dirs the file already has, not set twice.
def test_kimi_skill_folders_join_an_existing_extra_skill_dirs(tmp_path):
    import tomllib

    from adapters._shared import host_agents

    path = tmp_path / "config.toml"
    path.write_text('model = "m"\nextra_skill_dirs = [\n  "a",\n]\n[loop]\nx = 1\n', encoding="utf-8")
    host_agents.kimi_with_skill_dirs(path, ["b"])
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    assert doc["extra_skill_dirs"] == ["a", "b"] and doc["loop"] == {"x": 1}
    path.write_text('model = "m"\n[loop]\nx = 1\n', encoding="utf-8")
    host_agents.kimi_with_skill_dirs(path, ["b"])
    assert tomllib.loads(path.read_text(encoding="utf-8"))["extra_skill_dirs"] == ["b"]


# Kimi reasons and reads images where the model can (config.toml model capabilities "thinking"
# and "image_in", src/kimi_cli/llm.py), from Haskap's capability registry.
def test_its_model_capabilities_follow_the_registry(tmp_path, monkeypatch):
    import tomllib as _toml
    from dataclasses import dataclass

    from adapters.kimi_cli_adapter import runner
    from harness.catalog import capabilities

    @dataclass
    class _Cap:
        caps: frozenset
        reasoning: str

    monkeypatch.setattr(capabilities, "reasons", lambda ref: True)
    monkeypatch.setattr(capabilities, "capability",
                        lambda route, model: _Cap(frozenset({"vision"}), "in_output"))
    doc = _toml.loads(runner.config_text(_ctx(tmp_path), "/bin/true"))
    assert set(doc["models"]["haskap"]["capabilities"]) == {"thinking", "image_in"}
    monkeypatch.setattr(capabilities, "reasons", lambda ref: False)
    monkeypatch.setattr(capabilities, "capability",
                        lambda route, model: _Cap(frozenset(), "none"))
    doc2 = _toml.loads(runner.config_text(_ctx(tmp_path / "b"), "/bin/true"))
    assert "capabilities" not in doc2["models"]["haskap"]

