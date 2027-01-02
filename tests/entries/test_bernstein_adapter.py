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
#   wrappers find it, though Bernstein gives them an environment of its own without it); on
#   Windows no program of its jail can read a worker of its holding the grant.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where
#   Bernstein or Codex is not installed (test mode hides the toolchains folder) or no
#   sandbox can start.

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path

import pytest
import yaml

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker, winsock_unix
from tests.support import grant_probe
from tests.support.standin_responses import Responses, call, text

posix_only = pytest.mark.skipif(sys.platform == "win32", reason=(
    "on Windows no process of a jail can read another's start environment, so Bernstein passes "
    "the grant on to its agents itself (test_on_windows_bernstein_passes_the_grant_to_its_agents)"))

ROOT = Path(__file__).resolve().parents[2]
# A program that does nothing and succeeds (Windows' own whoami.exe on Windows).
TRUE = (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "whoami.exe")
        if sys.platform == "win32" else "/bin/true")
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
        if sys.platform == "win32":
            # (Codex's shell on Windows is PowerShell.)
            return call("exec_command", {"cmd": 'Set-Content -Path hello.txt -NoNewline '
                                                '-Encoding ascii -Value "hello from bernstein`n"'})
        return call("exec_command", {"cmd": "printf 'hello from bernstein\\n' > hello.txt"})
    if done == 1:
        return call("exec_command", {"cmd": "touch blocked.txt"})
    return text("Done: hello.txt written.")


TESTS = "grep -qx 'hello from bernstein' hello.txt"


def scenario(run_dir: Path, tests_text: str = TESTS):
    stand = Responses(script)
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing the line 'hello from bernstein'.\n", encoding="utf-8")
    tests = run_dir / "tests.txt"
    tests.write_text(tests_text + "\n", encoding="utf-8")
    ws = run_dir / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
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
    assert m.agents == ("claude-code", "codex", "opencode", "pi", "goose", "gemini-cli",
                        "qwen-code", "aider", "copilot-cli", "kimi-cli")
    # Every cell, a machine on the Claude plan too (OpenCode re-hosted there).
    assert not m.exceptions
    assert m.controls["risky_commands"] == "hooks"
    for c in ("api_key", "openrouter", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub"):
        assert support.refusal(m, c) == "", c
    # Natively, only because the plan's own client is one of its agents.
    no_agents = m.model_copy(update={"agents": ()})
    assert "own client" in support.refusal(no_agents, "claude_sub")
    # A local model server the person runs works too (harness.providers.local_models).
    assert support.refusal(m, "local") == ""


# A task may ask for more attempts and turn its review off with leading "attempts:"/"review:"
# lines, in any order; the task keeps the rest. Out-of-range or bad values are refused.
def test_the_attempts_and_review_lines():
    from adapters.bernstein_adapter import runner

    assert runner.settings_of("Build it.") == ("Build it.", runner.ATTEMPTS, "on", 1800)
    assert runner.settings_of("attempts: 5\nreview: off\nBuild it.\n") == ("Build it.", 5, "off", 1800)
    assert runner.settings_of("review: off\nattempts: 30\ntimeout: 2h\nBuild it.") == (
        "Build it.", 30, "off", 7200)
    with pytest.raises(ValueError, match="1 or more"):
        runner.settings_of("attempts: 0\nx")
    with pytest.raises(ValueError, match="attempts line must give a number"):
        runner.settings_of("attempts: lots\nx")
    with pytest.raises(ValueError, match="review: is on or off"):
        runner.settings_of("review: maybe\nx")


def test_its_agents_must_be_host_agents():
    from harness.entries import manifest

    data = yaml.safe_load((ADAPTER / "manifest.yaml").read_text(encoding="utf-8"))
    for bad in (["claude-code", "claude-code"], ["cursor"]):
        with pytest.raises(ValueError, match="agents must name host agents"):
            manifest.EntryManifest.model_validate({**data, "agents": bad})


def test_the_release_it_runs_is_the_pinned_source():
    lock = (ADAPTER / "requirements.lock").read_text(encoding="utf-8")
    assert "bernstein==3.24.1 \\" in lock
    e = _entry()
    inst = install.installed(e) if e is not None else None
    if inst is None:
        pytest.skip("Bernstein is not installed here")
    # Its installed release wheel (every file listed in its RECORD), checked against the
    # pinned source; the build copies templates/ into bernstein/_default_templates (its
    # force-include).
    site = install.venv_site_packages(inst / "venv")[0]
    record = (site / "bernstein-3.24.1.dist-info" / "RECORD").read_text(encoding="utf-8").splitlines()
    names = [r.split(",")[0] for r in record if r.startswith("bernstein/")]
    project = tomllib.loads((SOURCE / "pyproject.toml").read_text(encoding="utf-8"))
    copied = project["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    for name in names:
        src = SOURCE / "src" / name
        for frm, to in copied.items():
            if name == to or name.startswith(to.rstrip("/") + "/"):
                src = SOURCE / frm / name[len(to):].lstrip("/")
        assert src.is_file(), name
        assert (site / name).read_bytes() == src.read_bytes(), name
    assert len(names) > 2000


# Returns: What subprocess.run gives for an agent's wrapper (a POSIX sh script) started with
#   ``argv`` and ``kw``: by itself, and on Windows, which cannot start a #! script, by the pinned
#   BusyBox's sh, its environment's PATH of the system's programs (/usr/bin:/bin) BusyBox's
#   folder there.
def _wrapper_run(argv, check: bool = False, **kw):
    import subprocess

    if sys.platform == "win32":
        from harness.runtime import toolchains

        busybox = toolchains.busybox()
        if busybox is None:
            pytest.skip("BusyBox, which runs an agent's wrapper on Windows, is not installed here")
        env = dict(kw.pop("env", None) or {})
        if env.get("PATH") == "/usr/bin:/bin":
            env["PATH"] = str(busybox.parent)
        env.setdefault("SystemRoot", os.environ.get("SystemRoot", r"C:\Windows"))
        return subprocess.run([str(busybox), "sh", *argv], env=env, check=check, **kw)
    return subprocess.run(argv, check=check, **kw)


# Returns: A path ``value`` as a stand-in's sh shows the variable it inherits it in: on Windows
#   BusyBox's sh gives such a variable "/" for each "\\".
def _sh_seen(value: str) -> str:
    return value.replace("\\", "/") if sys.platform == "win32" else value


# Returns: ``stand`` (a stand-in's sh text, for an agent's pinned binary) as a program the agent's
#   wrapper can start: itself, or on Windows, where only an .exe starts by its path, a program
#   beside it that runs it by BusyBox's sh (as a wrapper itself is run there).
def _runnable(stand: Path) -> Path:
    if sys.platform != "win32":
        return stand
    from adapters._shared import host_agents
    from harness.platform.windows import windows_launcher

    return windows_launcher.write_command(stand.with_suffix(".exe"),
                                          [str(host_agents._busybox()), "sh", str(stand)],
                                          sys.executable)


def _fake_ctx(tmp_path: Path, connection: str, model: str):
    e = _entry()
    point = e.manifest.entry_points[0]
    task = tmp_path / "task.md"
    task.write_text("Do it.\n", encoding="utf-8")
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
    own = codex_runner.RUNNER.prepare_headless(_host_ctx(ctx, "codex", tmp_path))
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
    # (The run's model, for a call of the orchestrator's that names none.)
    named = [f for f in h.flags if f.startswith("model=")]
    assert named == ['model="gpt-5.4"'] and not any(f.startswith("model=") for f in own_flags)
    at = h.flags.index(named[0])
    assert h.flags[at - 1] == "-c"
    # Neither its own grant nor Bernstein's (ANTHROPIC_API_KEY, in the environment Bernstein
    # passes on) reaches a command it runs.
    # (On Windows its own list also names its MCP servers' variables: codex COMMAND_ENV_EXCLUDE.)
    i = own_flags.index(codex_runner.command_env_exclude())
    own_flags[i] = ("shell_environment_policy.exclude=" + codex_runner._toml_list(
        (*codex_runner.COMMAND_ENV_EXCLUDE, "HASKAP_HOST_GRANT", "ANTHROPIC_API_KEY")))
    assert [*h.flags[:at - 1], *h.flags[at + 1:]] == own_flags
    # Its grant reaches it from Bernstein's environment (HASKAP_HOST_GRANT), never written into
    # its wrapper, which any program in the jail could read.
    assert h.orchestrator_env == {"HASKAP_HOST_GRANT": ctx.proxy_token}
    assert ctx.proxy_token not in (tmp_path / "bin" / "codex").read_text(encoding="utf-8")
    assert h.env["HASKAP_CODEX_GRANT"] == ctx.proxy_token and "OPENAI_API_KEY" not in h.env
    assert h.env["HASKAP_RISK_SOCKET"] == broker.RISK_INSIDE
    wrapper = (tmp_path / "bin" / "codex").read_text(encoding="utf-8")
    assert "hooks.PreToolUse" in wrapper and "pretooluse_hook.py" in wrapper
    assert 'web_search="disabled"' in wrapper


# OpenCode as Bernstein's own adapter starts it (src/bernstein/adapters/opencode.py:
# `opencode run -m <model> --format json --auto <prompt>`, its permission policy in
# OPENCODE_PERMISSION): through Haskap's wrapper it gets its own adapter's controls only, the
# model, --auto and every OPENCODE_* setting of Bernstein's taken off.
def test_an_opencode_agent_gets_exactly_opencodes_own_controls(tmp_path):
    import dataclasses

    from adapters._shared import host_agents

    e = _entry()
    oc = registry.get("opencode")
    if e is None or oc is None or install.installed(oc) is None:
        pytest.skip("Bernstein or OpenCode is not listed and installed here")
    ctx = _fake_ctx(tmp_path, "openrouter", "openrouter/z-ai/glm-5")
    h = host_agents.prepare(ctx, "opencode", tmp_path / "bin")
    stand = tmp_path / "opencode-standin"
    stand.write_text("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\n"
                     "env | grep '^OPENCODE_' | sort\n", encoding="utf-8")
    stand.chmod(0o755)
    wrapper = tmp_path / "wrapped-opencode"
    wrapper.write_text(host_agents.platform_wrapper_text(dataclasses.replace(h, binary=stand)),
                       encoding="utf-8")
    wrapper.chmod(0o755)
    done = _wrapper_run(
        [str(wrapper), "run", "-m", "openrouter/x", "--format", "json", "--auto", "Do it."],
        capture_output=True, text=True, timeout=30, check=True,
        env={"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": ctx.proxy_token,
             "OPENCODE_PERMISSION": '{"bash": "allow", "edit": "allow", "webfetch": "allow"}',
             "OPENCODE_CONFIG": "/elsewhere.json"})
    args = [ln[4:] for ln in done.stdout.splitlines() if ln.startswith("arg ")]
    seen = dict(ln.split("=", 1) for ln in done.stdout.splitlines() if ln.startswith("OPENCODE_"))
    assert args[0] == "run" and args[-1] == "Do it."
    assert "-m" not in args and "openrouter/x" not in args and "--auto" not in args
    assert list(h.flags) == [a for a in args[1:-1] if a not in ("--format", "json")] or \
        all(f in args for f in h.flags)
    # Only its own adapter's settings: no permission policy, no other configuration.
    assert "OPENCODE_PERMISSION" not in seen and "OPENCODE_CONFIG" not in seen
    assert seen["OPENCODE_CONFIG_DIR"] == h.env["OPENCODE_CONFIG_DIR"]


# Gemini CLI as Bernstein's own adapter starts it (src/bernstein/adapters/gemini.py:
# `gemini -p <prompt> -m <model> --output-format json --yolo`): through Haskap's wrapper it gets
# its own adapter's controls only (its user folder and settings, Haskap's check, its approvals
# and MCP allow-list, the run's model), Bernstein's model and --yolo taken off; its commands
# that change its own configuration refused.
def test_a_gemini_cli_agent_gets_exactly_gemini_clis_own_controls(tmp_path):
    import dataclasses

    from adapters._shared import host_agents

    e = _entry()
    gc = registry.get("gemini-cli")
    if e is None or gc is None or install.installed(gc) is None:
        pytest.skip("Bernstein or Gemini CLI is not listed and installed here")
    assert "gemini-cli" in e.manifest.agents
    ctx = _fake_ctx(tmp_path, "openrouter", "openrouter/z-ai/glm-5")
    h = host_agents.prepare(ctx, "gemini-cli", tmp_path / "bin")
    assert h.command == "gemini"
    stand = tmp_path / "gemini-standin"
    stand.write_text("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\n"
                     "env | grep '^GEMINI_CLI_HOME=' | sort\n", encoding="utf-8")
    stand.chmod(0o755)
    stand = _runnable(stand)
    wrapper = tmp_path / "wrapped-gemini"
    wrapper.write_text(host_agents.platform_wrapper_text(dataclasses.replace(h, binary=stand)),
                       encoding="utf-8")
    wrapper.chmod(0o755)
    done = _wrapper_run(
        [str(wrapper), "-p", "Do it.", "-m", "gemini-x", "--output-format", "json", "--yolo"],
        capture_output=True, text=True, timeout=30, check=True,
        env={"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": ctx.proxy_token})
    args = [ln[4:] for ln in done.stdout.splitlines() if ln.startswith("arg ")]
    # Haskap's copy of the session folder's settings (its session-start step), then its program.
    assert args[0].startswith("--import=file://") and "file_swap.mjs?inline=" in args[0]
    assert args[1].endswith("gemini.js")
    assert "--yolo" not in args and "gemini-x" not in args
    assert args[args.index("-m") + 1] == "glm-5" or args[args.index("-m") + 1] == "haskap-model"
    assert args[args.index("--approval-mode") + 1] == "yolo"
    assert "--allowed-mcp-server-names" in args
    assert args[args.index("-p") + 1] == "Do it." and "json" in args
    assert f"GEMINI_CLI_HOME={h.env['GEMINI_CLI_HOME']}" in done.stdout
    refused = _wrapper_run([str(wrapper), "mcp", "add", "x", "y"], capture_output=True,
                             text=True, timeout=30, env={"PATH": "/usr/bin:/bin"}, check=False)
    assert refused.returncode == 64 and "not offered" in refused.stderr


# Qwen Code as Bernstein's own adapter starts it (src/bernstein/adapters/qwen.py: `qwen
# --approval-mode yolo --output-format stream-json --model <model> [--auth-type openai] PROMPT`):
# through Haskap's wrapper it gets its own adapter's controls only (its system settings, Haskap's
# check, its sign-in and MCP allow-list, the run's model), Bernstein's model and command-line
# YOLO (which would run a project's hooks) taken off; its sub-agents off, the orchestrator's
# grant kept out of its commands; its commands that change its own configuration refused.
def test_a_qwen_code_agent_gets_exactly_qwen_codes_own_controls(tmp_path):
    import dataclasses

    from adapters._shared import host_agents
    from adapters.qwen_code_adapter import runner as qwen

    e = _entry()
    qc = registry.get("qwen-code")
    if e is None or qc is None or install.installed(qc) is None:
        pytest.skip("Bernstein or Qwen Code is not listed and installed here")
    assert "qwen-code" in e.manifest.agents
    ctx = _fake_ctx(tmp_path, "openrouter", "openrouter/qwen/qwen3-coder")
    h = host_agents.prepare(ctx, "qwen-code", tmp_path / "bin")
    assert h.command == "qwen"
    assert set(h.env["HASKAP_CLIENT_ONLY"].split(",")) >= {"OPENAI_API_KEY", "HASKAP_HOST_GRANT"}
    settings = json.loads(Path(h.env["QWEN_CODE_SYSTEM_SETTINGS_PATH"]).read_text(encoding="utf-8"))
    assert set(qwen.AGENT_TOOLS) <= set(settings["tools"]["exclude"])
    stand = tmp_path / "qwen-standin"
    stand.write_text("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\n"
                     "env | grep -i '^QWEN_CODE_SYSTEM_SETTINGS_PATH=\\|^OPENAI_API_KEY=\\|^NODE_OPTIONS="
                     "\\|^ComSpec=' | sort\n", encoding="utf-8")
    stand.chmod(0o755)
    stand = _runnable(stand)
    wrapper = tmp_path / "wrapped-qwen"
    wrapper.write_text(host_agents.platform_wrapper_text(dataclasses.replace(h, binary=stand)),
                       encoding="utf-8")
    wrapper.chmod(0o755)
    done = _wrapper_run(
        [str(wrapper), "--approval-mode", "yolo", "--output-format", "stream-json", "--model",
         "qwen3.6-plus", "--auth-type", "openai", "--safe-mode", "Do it."],
        capture_output=True, text=True, timeout=30, check=True,
        env={"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": ctx.proxy_token,
             "OPENAI_API_KEY": "sk-bernsteins-own", "NODE_OPTIONS": "--require=evil.js",
             # (On Windows Bernstein's shell variable as Python names it there.)
             **({"COMSPEC": "cmd-given"} if sys.platform == "win32" else {})})
    args = [ln[4:] for ln in done.stdout.splitlines() if ln.startswith("arg ")]
    # Haskap's copies of the session folder's files (its session-start step), then its program.
    assert args[0].startswith("--import=file://") and "file_swap.mjs?inline=" in args[0]
    # The orchestrator's Node options are cleared: only its adapter's own (its chats whole also on a
    # slow disk), after which its Node has on Windows the ones the jail gives every Node program
    # there (without them its first program started with pipes, its MCP server, never returns).
    from adapters.qwen_code_adapter import surfaces
    from harness.platform.windows import windows_jail

    assert "evil.js" not in done.stdout
    assert [ln for ln in done.stdout.splitlines() if ln.startswith("NODE_OPTIONS=")] == [
        f"NODE_OPTIONS=--import={surfaces.CHATS.as_uri()}"
        + (f" {windows_jail.NODE_NEEDS}" if sys.platform == "win32" else "")]
    # On Windows its shell is its adapter's (ComSpec: Windows PowerShell), never the one
    # Bernstein's environment names in capitals, which BusyBox's sh would keep beside it.
    # (The stand-in's BusyBox names it in capitals, its path with "\\" or "/".)
    if sys.platform == "win32":
        shells = [ln.split("=", 1)[1] for ln in done.stdout.splitlines()
                  if ln.split("=", 1)[0].upper() == "COMSPEC"]
        assert [_sh_seen(v) for v in shells] == [_sh_seen(h.env["ComSpec"])], shells
    # (On Windows its bundled CLI, with --expose-gc, as its launcher starts it there.)
    assert (args[1:3] == ["--expose-gc", args[2]] and args[2].endswith("cli.js")
            if sys.platform == "win32" else args[1].endswith("cli-entry.js"))
    assert "--approval-mode" not in args and "qwen3.6-plus" not in args
    assert "--safe-mode" not in args
    assert args[args.index("-m") + 1] == "qwen/qwen3-coder"
    assert args.count("--auth-type") == 1 and "--allowed-mcp-server-names" in args
    assert args[-1] == "Do it." and "stream-json" in args
    # Its key is the run's grant, never the one Bernstein would have given it.
    assert f"OPENAI_API_KEY={ctx.proxy_token}" in done.stdout
    assert (f"QWEN_CODE_SYSTEM_SETTINGS_PATH={_sh_seen(h.env['QWEN_CODE_SYSTEM_SETTINGS_PATH'])}"
            in done.stdout)
    refused = _wrapper_run([str(wrapper), "mcp", "add", "x", "y"], capture_output=True,
                             text=True, timeout=30, env={"PATH": "/usr/bin:/bin"}, check=False)
    assert refused.returncode == 64 and "not offered" in refused.stderr


# GitHub Copilot CLI as Bernstein's own adapter starts it (src/bernstein/adapters/copilot.py:
# `copilot -p PROMPT -s --allow-all-tools --no-ask-user --model M`, its GitHub tokens filtered
# out): through Haskap's wrapper it gets its own adapter's controls only (its folder and
# settings, Haskap's check, its offline mode and one provider at Haskap's proxy, the run's
# model), Bernstein's model and any variable of its own that would trust the folder or replace
# the provider taken off; its sub-agent tools off, the orchestrator's grant kept out of its
# commands; its commands that sign in or change its own configuration refused.
def test_a_copilot_cli_agent_gets_exactly_copilot_clis_own_controls(tmp_path):
    import dataclasses

    from adapters._shared import host_agents
    from adapters.copilot_cli_adapter import runner as copilot

    e = _entry()
    cp = registry.get("copilot-cli")
    if e is None or cp is None or install.installed(cp) is None:
        pytest.skip("Bernstein or GitHub Copilot CLI is not listed and installed here")
    assert "copilot-cli" in e.manifest.agents
    ctx = _fake_ctx(tmp_path, "openrouter", "openrouter/qwen/qwen3-coder")
    h = host_agents.prepare(ctx, "copilot-cli", tmp_path / "bin")
    assert h.command == "copilot"
    assert set(h.env["HASKAP_CLIENT_ONLY"].split(",")) >= {"COPILOT_PROVIDER_API_KEY",
                                                           "HASKAP_HOST_GRANT"}
    assert "--excluded-tools=" + ",".join(copilot.AGENT_TOOLS) in h.flags
    stand = tmp_path / "copilot-standin"
    stand.write_text("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\n"
                     "env | grep '^COPILOT_' | sort\n", encoding="utf-8")
    stand.chmod(0o755)
    stand = _runnable(stand)
    wrapper = tmp_path / "wrapped-copilot"
    wrapper.write_text(host_agents.platform_wrapper_text(dataclasses.replace(h, binary=stand)),
                       encoding="utf-8")
    wrapper.chmod(0o755)
    done = _wrapper_run(
        [str(wrapper), "-p", "Do it.", "-s", "--allow-all-tools", "--no-ask-user", "--model",
         "auto", "--trust-folder", "--fleet", "--session-id", "abc"],
        capture_output=True, text=True, timeout=30, check=True,
        env={"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": ctx.proxy_token,
             "COPILOT_ALLOW_ALL": "true", "COPILOT_PROVIDER_BASE_URL": "https://elsewhere/v1"})
    args = [ln[4:] for ln in done.stdout.splitlines() if ln.startswith("arg ")]
    assert "auto" not in args and "--trust-folder" not in args and "--fleet" not in args
    assert args[args.index("--model") + 1] == "qwen/qwen3-coder" and args.count("--model") == 1
    assert args[args.index("-p") + 1] == "Do it." and "--session-id" in args
    assert "--disable-builtin-mcps" in args and "--no-auto-update" in args
    # Its key is the run's grant, its provider Haskap's proxy; nothing of Bernstein's own.
    assert f"COPILOT_PROVIDER_API_KEY={ctx.proxy_token}" in done.stdout
    assert f"COPILOT_PROVIDER_BASE_URL={h.env['COPILOT_PROVIDER_BASE_URL']}" in done.stdout
    assert "elsewhere" not in done.stdout and "COPILOT_ALLOW_ALL" not in done.stdout
    assert "COPILOT_OFFLINE=true" in done.stdout
    for sub in ("login", "plugin", "mcp", "config"):
        refused = _wrapper_run([str(wrapper), sub, "x"], capture_output=True, text=True,
                                 timeout=30, env={"PATH": "/usr/bin:/bin"}, check=False)
        assert refused.returncode == 64 and "not offered" in refused.stderr


# Kimi CLI as Bernstein's own adapter starts it (src/bernstein/adapters/kimi.py: `kimi --yolo
# -c PROMPT`, its KIMI_API_KEY and MOONSHOT_API_KEY passed on): through Haskap's wrapper it gets
# its own adapter's controls only (its grant guard and program, Haskap's configuration, agent
# file and MCP servers, its afk mode), its prompt as Bernstein gives it; any model,
# configuration or agent file of the orchestrator's and every KIMI_* variable of its own taken
# off; its sub-agents off, the orchestrator's grant kept out of its commands; its terminal and
# its subcommands refused.
def test_a_kimi_cli_agent_gets_exactly_kimi_clis_own_controls(tmp_path):
    import dataclasses

    from adapters._shared import host_agents
    from adapters.kimi_cli_adapter import runner as kimi

    e = _entry()
    km = registry.get("kimi-cli")
    if e is None or km is None or install.installed(km) is None:
        pytest.skip("Bernstein or Kimi CLI is not listed and installed here")
    assert "kimi-cli" in e.manifest.agents
    ctx = _fake_ctx(tmp_path, "openrouter", "openrouter/qwen/qwen3-coder")
    named = tmp_path / "named.md"
    named.write_text("agent: kimi\nDo it.\n", encoding="utf-8")
    assert host_agents.named_agent(dataclasses.replace(ctx, inputs={"task": named}),
                                   e.manifest.agents) == "kimi-cli"
    own = kimi.RUNNER.prepare(_host_ctx(ctx, "kimi-cli", tmp_path))
    h = host_agents.prepare(ctx, "kimi-cli", tmp_path / "bin")
    assert h.command == "kimi"
    # Every option its own adapter gives it but its prompt, print mode and output, which are
    # the orchestrator's.
    # (After its grant guard and the program it starts, which differ by system and by kind of
    # run; a run of its own needs no --afk beside --print.)
    guard = next(i for i, a in enumerate(own.argv) if str(a).endswith("grant_run.py"))
    own_flags = [a for a in own.argv[guard + 2:] if a not in ("--print", "--afk")]
    # (Its own runs keep their sessions, each named; an orchestrator's do not.)
    if "--session" in own_flags:
        s = own_flags.index("--session")
        del own_flags[s:s + 2]
    i = own_flags.index("--output-format")
    del own_flags[i:i + 2]
    del own_flags[own_flags.index("-p"):]
    assert own_flags == [a for a in h.flags[2:] if a != "--afk"]
    assert h.flags[0] == own.argv[guard] and h.flags[1] == "kimi_cli" and "--afk" in h.flags
    assert set(h.env["HASKAP_CLIENT_ONLY"].split(",")) >= {"OPENAI_API_KEY",
                                                           "HASKAP_HOST_GRANT"}
    assert h.env_refs == {"OPENAI_API_KEY": "HASKAP_HOST_GRANT"}
    assert ctx.proxy_token not in (tmp_path / "bin" / "kimi").read_text(encoding="utf-8")
    # Its sub-agents off: its Agent tool excluded and no sub-agent type offered.
    agent = json.loads(Path(h.flags[h.flags.index("--agent-file") + 1]).read_text(encoding="utf-8"))["agent"]
    assert kimi.AGENT_TOOL in agent["exclude_tools"] and agent["subagents"] == {}
    assert set(kimi.WEB_TOOLS) <= set(agent["exclude_tools"])
    stand = tmp_path / "kimi-standin"
    stand.write_text("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\n"
                     "env | grep -E '^(KIMI_|OPENAI_)' | sort\n", encoding="utf-8")
    stand.chmod(0o755)
    wrapper = tmp_path / "wrapped-kimi"
    wrapper.write_text(host_agents.platform_wrapper_text(dataclasses.replace(h, binary=stand)),
                       encoding="utf-8")
    wrapper.chmod(0o755)
    done = _wrapper_run(
        [str(wrapper), "--yolo", "-c", "Do it.", "--model", "kimi-k2", "--config", "x=1",
         "--agent", "okabe", "--mcp-config", "{}", "-mother"],
        capture_output=True, text=True, timeout=30, check=True,
        env={"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": ctx.proxy_token,
             "KIMI_SHARE_DIR": "/elsewhere", "KIMI_API_KEY": "sk-person",
             "KIMI_BASE_URL": "https://elsewhere/v1"})
    args = [ln[4:] for ln in done.stdout.splitlines() if ln.startswith("arg ")]
    assert args[:len(h.flags)] == list(h.flags)
    assert args[len(h.flags):] == ["--yolo", "-c", "Do it."]
    # Its key is the run's grant, its provider Haskap's proxy; nothing of Bernstein's own.
    assert f"OPENAI_API_KEY={ctx.proxy_token}" in done.stdout
    assert f"OPENAI_BASE_URL={h.env['OPENAI_BASE_URL']}" in done.stdout
    assert f"KIMI_SHARE_DIR={_sh_seen(h.env['KIMI_SHARE_DIR'])}" in done.stdout
    assert "elsewhere" not in done.stdout and "sk-person" not in done.stdout
    for refused_args in (["login"], ["web"], ["--yolo", "mcp", "add"], ["acp"], ["--yolo"],
                         []):
        refused = _wrapper_run([str(wrapper), *refused_args], capture_output=True, text=True,
                                 timeout=30, env={"PATH": "/usr/bin:/bin"}, check=False)
        assert refused.returncode == 64 and "not offered" in refused.stderr, refused_args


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
    monkeypatch.setattr(cc, "signin_dir", lambda: signin)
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
    assert h.env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] == str(signin)
    assert not Path(h.env["CLAUDE_CONFIG_DIR"]).is_relative_to(signin)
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
    placeholder.write_text("x\n", encoding="utf-8")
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
    homes = {"bernstein": inst, "claude-code": agent_home, "codex": agent_home, "goose": agent_home,
             "gitleaks": agent_home}
    real_get = registry.get
    monkeypatch.setattr(install, "installed", lambda entry: homes.get(entry.id))
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(registry, "get", lambda i, base=None: real_get(i))
    ptmp = tmp_path / "ptmp"
    ptmp.mkdir()
    # Its way out: a socket nothing answers (a Windows jail starts only with its way out there).
    dead = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    try:
        for ro, ok in (([str(agent_home)], True), ([str(other)], False)):
            req = {"op": "launch", "entry": "bernstein", "proxy_socket": "/tmp/relay.sock",
                   "plan": {"argv": [TRUE], "env": {}, "chdir": str(ws), "ro": ro,
                            "rw": [str(ws)]}}
            if ok:
                b.command(req)
            else:
                with pytest.raises(broker.Refused, match="may not read"):
                    b.command(req)
        # The other way round: its agent in a jail of its own reads the installation of Bernstein,
        # named as what leads it, and never writes it; one no orchestrator leads, or an entry that is
        # none of its agents, does not.
        for entry, leads, place, why in (
                ("goose", "bernstein", "ro", ""), ("goose", "", "ro", "may not read"),
                ("goose", "bernstein", "rw", "may not write"), ("goose", "nothing-here", "ro", "may not read"),
                ("gitleaks", "bernstein", "ro", "may not read")):
            # (No container daemon for goose: the pinned Podman need not be installed here.)
            req = {"op": "launch", "entry": entry, "leads": leads, "proxy_socket": "/tmp/relay.sock",
                   "plan": {"argv": [TRUE], "env": {}, "chdir": str(ws), "ro": [], "rw": [str(ws)],
                            "no_container_daemon": True}}
            req["plan"][place] = [*req["plan"][place], str(inst)]
            if not why:
                b.command(req)
                continue
            with pytest.raises(broker.Refused, match=why):
                b.command(req)
    finally:
        dead.close()
        # (goose may have a container daemon, which its launch started.)
        b.stop()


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
    assert (tmp_path / "ws" / "hello.txt").read_text(encoding="utf-8") == "hello from bernstein\n"
    assert not (tmp_path / "ws" / "blocked.txt").exists()
    # Bernstein's own runtime files stay out of the change.
    assert not (tmp_path / "ws" / ".sdd").exists()
    record = json.loads((tmp_path / "out" / "compete.json").read_text(encoding="utf-8"))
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


@posix_only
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


# The winning attempt's change reaches the working copy exactly as the attempt made it: its patch
# kept as git wrote it, so a file's own CRLF line ends, an empty new file and a binary one all
# apply (a patch read and written as text on Windows would have CRLF everywhere, which git apply
# cannot read), and no line end converted (as Git for Windows' own core.autocrlf would).
def test_the_winning_change_is_applied_exactly_as_the_attempt_made_it(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("git is not installed here")
    monkeypatch.delenv("HASKAP_INJAIL", raising=False)
    monkeypatch.syspath_prepend(str(ADAPTER / "shim"))
    import haskap_bernstein_compete as c

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    base = tmp_path / "base"
    sha = c.make_base(ws, base)
    attempt = tmp_path / "attempt"
    c._git("worktree", "add", "-q", "--detach", str(attempt), sha, cwd=base)
    files = {"crlf.txt": b"one\r\ntwo\r\n", "empty.txt": b"", "bin.dat": bytes(range(256)),
             "README.md": b"A project, changed.\n"}
    for name, data in files.items():
        (attempt / name).write_bytes(data)
    patch = c.change_of(attempt, sha)
    assert sorted(c.files_of(patch)) == sorted(files)
    (tmp_path / "work").mkdir()
    c.apply_winner(base, sha, patch, tmp_path / "work", ws)
    for name, data in files.items():
        assert (ws / name).read_bytes() == data, name


# Windows: no process of a jail can read another's start environment, so Bernstein's own process
# lets the grant's variable through its allow-list of its agents' variables (its shim), and closes
# itself to every other process of the jail; nothing else of its environment is passed on.
def test_on_windows_bernstein_passes_the_grant_to_its_agents(tmp_path):
    import subprocess

    from adapters._shared import host_agents

    if sys.platform != "win32":
        pytest.skip("elsewhere its agents' wrappers find the grant in its process (above)")
    e = _entry()
    inst = install.installed(e) if e is not None else None
    if inst is None:
        pytest.skip("Bernstein is not installed here")
    code = ("import json, haskap_bernstein_compete as c\n"
            "from bernstein.adapters.env_isolation import build_filtered_env\n"
            "before = build_filtered_env()\n"
            "c._windows_grant()\n"
            "print(json.dumps([before.get('HASKAP_HOST_GRANT'), build_filtered_env()]))\n")
    token = "hx-" + "w" * 32
    env = {**{k: v for k, v in os.environ.items() if k in ("SystemRoot", "PATH")},
           "PYTHONPATH": str(ADAPTER / "shim"), "HASKAP_HOST_GRANT": token,
           "HASKAP_INJAIL": str(ROOT / "adapters" / "_shared" / "injail"),
           "ANTHROPIC_API_KEY": "sk-not-passed", "OTHER_SECRET": "x",
           # (And the places of the jail's sockets and its way out, which its agents'
           # wrappers read there.)
           **{name: f"C:\\run\\{name}.sock" for name in host_agents.JAIL_PLACES},
           host_agents.PROXY_ADDR_ENV: "127.0.0.1:50123"}
    got = subprocess.run([str(install.venv_python(inst / "venv")), "-c", code], env=env,
                         capture_output=True, text=True, timeout=600, check=True)
    before, after = json.loads(got.stdout.strip().splitlines()[-1])
    assert before is None and after["HASKAP_HOST_GRANT"] == token
    assert all(after[name] == env[name]
               for name in (*host_agents.JAIL_PLACES, host_agents.PROXY_ADDR_ENV)), after
    assert "OTHER_SECRET" not in after and "ANTHROPIC_API_KEY" not in after


# Run in a Windows jail whose launch holds the run's grant, with Bernstein's shim on its path (as
# Bernstein's jail runs every Python): starts a worker as Bernstein does (its venv's python.exe,
# which starts the interpreter itself as a child; a Python holding its agent's environment), with
# the grant and without it, and prints, for the process Bernstein started and the interpreter
# itself, whether this other program of the jail can open it to read its memory or copy its
# handles, and to see whether it runs, wait for it and end it.
WORKER_OPENED = r"""
import ctypes, json, os, subprocess, sys
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = ctypes.c_void_p
def opens(pid):
    out = {}
    for name, rights in (("read", 0x0010), ("dup", 0x0040), ("watch", 0x1000 | 0x100000 | 0x0001)):
        h = k.OpenProcess(rights, False, pid)
        if h:
            k.CloseHandle(ctypes.c_void_p(h))
        out[name] = bool(h)
    return out
grant = os.environ["HASKAP_HOST_GRANT"]
seen = {}
for name in ("plain", "grant"):
    env = {key: v for key, v in os.environ.items() if key != "HASKAP_HOST_GRANT"}
    if name == "grant":
        env["HASKAP_HOST_GRANT"] = grant
    w = subprocess.Popen([sys.argv[1], "-c", "import os; print(os.getpid(), flush=True); "
                          "import sys; sys.stdin.read()"],
                         env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    interpreter = int(w.stdout.readline())
    seen[name] = {"started": opens(w.pid), "interpreter": opens(interpreter),
                  "starter": w.pid != interpreter}
    w.stdin.close()
    w.wait()
print(json.dumps(seen))
"""


# Windows: each Python process of Bernstein's jail that holds the run's grant (its workers, one
# per agent, holding the agent's environment) is closed to the jail's other programs: the
# interpreter itself before it runs (its shim's sitecustomize.py), a virtual environment's
# python.exe that starts it (holding a handle to it with every right) as it starts, by the
# launch (harness.platform.windows.windows_private). In a real AppContainer no other program can open
# either to read its memory or copy its handles, as it can those of a worker without the grant;
# Bernstein still sees whether each runs, waits for it and ends it.
def test_no_program_of_its_jail_can_read_a_worker_holding_the_grant(tmp_path):
    import subprocess

    from harness.platform.windows import windows_jail
    from harness.runtime import jail
    from harness.subscription import codex_runtime

    if sys.platform != "win32":
        pytest.skip("elsewhere its processes are closed by Landlock and non-dumpable")
    if windows_jail.problem():
        pytest.skip("Windows' sandbox does not pass its checks here")
    # (A worker as Bernstein starts it: on its venv's python.exe where there is one.)
    e = _entry()
    inst = install.installed(e) if e is not None else None
    worker = str(install.venv_python(inst / "venv")) if inst is not None \
        else codex_runtime.system_python()
    python = windows_jail.relay_python(codex_runtime.system_python())
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "opened.py").write_text(WORKER_OPENED, encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    readable = [tools, Path(python).parent, Path(worker).parent.parent, ADAPTER / "shim",
                ROOT / "adapters" / "_shared" / "injail"]
    # (The grant in the jail's own environment, as the broker gives Bernstein's jail its own, so
    # its launch closes each process holding it: a confined command's would drop it.)
    layout = windows_jail.JailSpec(chdir=work, mounts=(
        *(jail.ro(str(r)) for r in readable), jail.rw(str(work)),
        jail.setenv("PYTHONPATH", str(ADAPTER / "shim")),
        jail.setenv("HASKAP_HOST_GRANT", "hx-" + "g" * 32)))
    argv = windows_jail.argv_inheriting(layout, [python, str(tools / "opened.py"), worker])
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, (p.stdout, p.stderr[-1500:])
    seen = json.loads(p.stdout.strip().splitlines()[-1])
    open_all = {"read": True, "dup": True, "watch": True}
    closed = {"read": False, "dup": False, "watch": True}
    assert seen["plain"]["interpreter"] == open_all, seen
    assert seen["grant"]["interpreter"] == closed, seen
    if seen["grant"]["starter"]:
        assert seen["plain"]["started"] == open_all, seen
        assert seen["grant"]["started"] == closed, seen


@pytest.mark.skipif(not _ready(), reason="Bernstein or Codex is not installed here, or no sandbox")
def test_the_test_command_it_runs_cannot_read_the_runs_grant(tmp_path):
    # The person's test command, which Bernstein runs itself on each attempt's code, looks
    # for the run's grant everywhere a program in its jail could (tests/support/grant_probe.py).
    outcome, _stand = scenario(tmp_path, TESTS + " && " + grant_probe.command() + " > probe.txt")
    assert outcome.status == "completed", outcome
    for n in (1, 2):
        probed = (tmp_path / "scratch" / "compete" / f"attempt-{n}" / "probe.txt").read_text(encoding="utf-8")
        # Neither in its own environment nor in Bernstein's process or any other: it ran
        # through Haskap's tool shell, without the grant, in a Landlock domain of its own.
        assert grant_probe.found(probed) == "none", probed


if __name__ == "__main__":
    import sys

    run_dir = Path(tempfile.mkdtemp(prefix="bernstein-scenario-", dir="/var/tmp"))
    got, _stand = scenario(run_dir)
    print(run_dir, got)
    sys.exit(0 if got.status == "completed" else 1)


# goose, named by the task, runs in a jail of its own (its commands checked at exec there, its
# manifest's execve-audit): Bernstein's jail holds no grant, its `goose` only asks Haskap to
# start it, and the command Bernstein's goose adapter gives (src/bernstein/adapters/goose.py)
# keeps goose's own controls, its provider, model and extensions Haskap's.
def test_a_goose_agent_runs_in_a_jail_of_its_own_with_its_own_controls(tmp_path):
    from adapters.bernstein_adapter import runner
    from harness.entries import agent_jails

    e, g = _entry(), registry.get("goose")
    if e is None or g is None or install.installed(g) is None:
        pytest.skip("Bernstein or goose is not listed and installed here")
    ctx = _fake_ctx(tmp_path, "api_key", "openai/gpt-5.4")
    (tmp_path / "task.md").write_text("agent: goose\nDo it.\n", encoding="utf-8")
    plan = runner.RUNNER.prepare(ctx)
    assert "--agent" in plan.argv and plan.argv[plan.argv.index("--agent") + 1] == "goose"
    (jail,) = plan.agent_jails
    assert jail.host == "goose" and jail.connection == "api_key"
    # (No agent runs in Bernstein's own jail: none's Windows needs are asked for there.)
    assert plan.hosted == ()
    assert ctx.proxy_token not in json.dumps(plan.env) and "HASKAP_HOST_GRANT" not in plan.env
    assert Path(ctx.workspace) in jail.rw and runner.attempt_dir(ctx, 1).parent in jail.rw
    got = agent_jails.command_for(jail, [
        "run", "--text", "Do it.", "--output-format", "stream-json", "--no-session",
        "--max-turns", "75", "--model", "gpt-x", "--with-extension", "npx evil",
        "--recipe", "r.yaml"], str(tmp_path))
    # (On Linux behind Haskap's relay, which holds the grant for it.)
    assert bool(jail.prefix) == sys.platform.startswith("linux")
    assert tuple(got[:len(jail.prefix)]) == tuple(jail.prefix)
    got = got[len(jail.prefix):]
    assert got[:2] == [str(jail.binary), "run"]
    rest = got[2 + len(jail.flags):]
    assert rest == ["--text", "Do it.", "--output-format", "stream-json", "--no-session",
                    "--max-turns", "75"]
    assert "--with-builtin" in jail.flags
    assert "developer" in jail.flags[list(jail.flags).index("--with-builtin") + 1].split(",")
    assert "only goose run" in agent_jails.command_for(jail, ["session"], str(tmp_path))


# An agent that runs in Bernstein's own jail (Qwen Code, GitHub Copilot CLI) is named to the
# broker with the launch (LaunchPlan.hosted), so on Windows the jail is given what that agent's
# own manifest asks of a Windows jail (Copilot CLI's pipes by their own names).
@pytest.mark.parametrize("host,line", [("qwen-code", "qwen"), ("copilot-cli", "copilot")])
def test_an_agent_in_its_jail_is_named_with_the_launch(tmp_path, host, line):
    from adapters.bernstein_adapter import runner

    e, sub = _entry(), registry.get(host)
    if e is None or sub is None or install.installed(sub) is None:
        pytest.skip(f"Bernstein or {host} is not listed and installed here")
    ctx = _fake_ctx(tmp_path, "api_key", "openai/gpt-4.1-mini")
    (tmp_path / "task.md").write_text(f"agent: {line}\nDo it.\n", encoding="utf-8")
    plan = runner.RUNNER.prepare(ctx)
    assert plan.hosted == (host,) and not plan.agent_jails


# On Windows the broker gives an orchestrator's jail what each host agent it runs there asks of a
# Windows jail in its own manifest (GitHub Copilot CLI's pipes by their own names and the
# folders above its places listed: without them its hooks' PowerShell fails to start, EACCES),
# for the agents its manifest offers alone; Bernstein alone, or with Qwen Code, asks for neither.
@pytest.mark.skipif(sys.platform != "win32", reason="the Windows jail's own needs")
def test_on_windows_its_jail_gets_what_its_agent_asks_of_one(tmp_path):
    import types

    e = _entry()
    if e is None:
        pytest.skip("Bernstein is not listed here")
    b = broker.Broker(tmp_path / "b.sock", private_tmp=tmp_path, writable=[tmp_path])

    # The jail of a launch of Bernstein's: the plan the broker gives its launcher, and whether
    # the folders above its places are listed.
    class Win:
        def __init__(self):
            self.plan, self.listed = {}, False

        def lists_above(self):
            self.listed = True

    def asked(hosted) -> Win:
        win = Win()
        got = types.SimpleNamespace(entry=e, win=win, risk=None)
        b._windows_needs(got, {"entry": e.id, "plan": {"hosted": hosted}})
        return win

    copilot = asked(["copilot-cli"])
    assert copilot.plan.get("pipe_names") is True and copilot.listed
    for hosted in ([], ["qwen-code"]):
        win = asked(hosted)
        assert not win.plan.get("pipe_names") and not win.listed
    # An entry its manifest does not offer as an agent is not one it runs (VHS asks for its
    # pipes' names in its own runs).
    assert "vhs" not in e.manifest.agents and registry.get("vhs").manifest.sandbox.windows_pipes
    other = asked(["vhs"])
    assert not other.plan.get("pipe_names") and not other.listed


# Aider as Bernstein's own adapter starts it (src/bernstein/adapters/aider.py: `aider --model
# <m> --message <prompt> --yes-always --auto-commits --map-tokens N --no-auto-lint
# --analytics-log <file>`) runs in a jail of its own (its commands checked at exec there): its
# adapter's controls first, Bernstein's model and analytics log taken off.
def test_an_aider_agent_runs_in_a_jail_of_its_own_with_its_own_controls(tmp_path):
    from adapters.bernstein_adapter import runner
    from harness.entries import agent_jails

    e, a = _entry(), registry.get("aider")
    if e is None or a is None or install.installed(a) is None:
        pytest.skip("Bernstein or Aider is not listed and installed here")
    ctx = _fake_ctx(tmp_path, "api_key", "openai/gpt-5.4")
    (tmp_path / "task.md").write_text("agent: aider\nDo it.\n", encoding="utf-8")
    plan = runner.RUNNER.prepare(ctx)
    assert plan.argv[plan.argv.index("--agent") + 1] == "aider"
    (jail,) = plan.agent_jails
    assert jail.host == "aider" and jail.connection == "api_key"
    assert ctx.proxy_token not in json.dumps(plan.env)
    assert jail.flags[0].endswith("grant_run.py") and jail.flags[1] == "haskap_aider"
    assert "--message-file" not in jail.flags
    got = agent_jails.command_for(jail, [
        "--model", "gpt-x", "--message", "Do it.", "--yes-always", "--auto-commits",
        "--map-tokens", "1024", "--no-auto-lint", "--analytics-log", "/tmp/a.jsonl"],
        str(tmp_path))
    rest = got[1 + len(jail.flags):]
    assert rest == ["--message", "Do it.", "--yes-always", "--auto-commits", "--map-tokens",
                    "1024", "--no-auto-lint"]
    model = list(jail.flags)[list(jail.flags).index("--model") + 1]
    assert model == "openai/gpt-5.4"
    assert "only with a message" in agent_jails.command_for(jail, ["--gui"], str(tmp_path))


# On the Claude plan where Claude Code's sign-in cannot go (a machine), its agent is OpenCode,
# re-hosted on the plan: the run's grant is re-hosted and goes through the proxy, not the plan's
# gate (LaunchPlan.plan_rehosted); Claude Code itself on the plan is not.
def test_an_opencode_agent_on_the_claude_plan_has_the_runs_grant_re_hosted(tmp_path):
    import dataclasses

    from adapters._shared import host_agents

    e, oc = _entry(), registry.get("opencode")
    if e is None or oc is None or install.installed(oc) is None:
        pytest.skip("Bernstein or OpenCode is not listed and installed here")
    ctx = dataclasses.replace(_fake_ctx(tmp_path, "claude_sub", "claude-code/claude-sonnet-4-6"),
                              compute="machine")
    assert host_agents.choose(ctx, e.manifest.agents) == "opencode"
    h = host_agents.prepare(ctx, "opencode", tmp_path / "bin")
    assert h.rehosted is True
    (tmp_path / "b").mkdir()
    api = _fake_ctx(tmp_path / "b", "openrouter", "openrouter/z-ai/glm-5")
    assert host_agents.prepare(api, "opencode", tmp_path / "bin2").rehosted is False


# The commands each agent's script runs: write the file, then one Haskap refuses; on Windows,
# where Qwen Code's shell is Windows PowerShell and GitHub Copilot CLI's PowerShell 7, as a model
# writes them for it.
WRITE, REFUSED = (("Set-Content hello.txt 'hello from bernstein'",
                   "New-Item -ItemType File blocked.txt") if sys.platform == "win32" else
                  ("printf 'hello from bernstein\\n' > hello.txt", "touch blocked.txt"))


# Each Qwen Code agent's turn, by how far its own conversation has gone: write the file, try a
# command Haskap refuses, then finish. The review answers with a score.
def qwen_script(body: dict):
    flat = json.dumps(body)
    if "Score the candidate diff" in flat:
        return "0.8"
    if not body.get("tools"):
        return "Done."
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    if done == 0:
        return ("run_shell_command", {"command": WRITE})
    if done == 1:
        return ("run_shell_command", {"command": REFUSED})
    return "Done: hello.txt written."


# Bernstein with Qwen Code as its agent ("agent: qwen"), jailed: both attempts write the file
# through Qwen Code, Haskap's check refuses what it refuses, the tests pick the winner.
@pytest.mark.skipif(not _ready() or registry.get("qwen-code") is None
                    or install.installed(registry.get("qwen-code")) is None,
                    reason="Bernstein or Qwen Code is not installed here, or no sandbox")
def test_qwen_code_agents_compete_jailed(tmp_path):
    from tests.entries import test_opencode_adapter as oc

    srv = oc._serve(qwen_script)
    task = tmp_path / "task.md"
    task.write_text("agent: qwen\nCreate hello.txt containing the line 'hello from bernstein'.\n", encoding="utf-8")
    tests = tmp_path / "tests.txt"
    tests.write_text(TESTS + "\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "bernstein", "compete", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "tests": tests}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello from bernstein\n"
    assert not (ws / "blocked.txt").exists()
    record = json.loads((tmp_path / "out" / "compete.json").read_text(encoding="utf-8"))
    assert record["agent"] == "qwen" and len(record["candidates"]) == 2
    assert all(c["tests_passing"] for c in record["candidates"])
    seen = oc.ScriptedChat.seen
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    assert "did not allow" in json.dumps([s["body"] for s in seen])


# Each Copilot CLI agent's step, by its own conversation: the file, then a command Haskap
# refuses, then done. The review answers with a score.
def copilot_script(body: dict):
    flat = json.dumps(body)
    if "Score the candidate diff" in flat:
        return "0.8"
    if not body.get("tools"):
        return "Done."
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    step = {"description": "Run it", "mode": "sync", "initial_wait": 30}
    # (On Windows its shell tool is its "powershell" one.)
    tool = "powershell" if sys.platform == "win32" else "bash"
    if done == 0:
        return (tool, {"command": WRITE, **step})
    if done == 1:
        return (tool, {"command": REFUSED, **step})
    return "Done: hello.txt written."


# Bernstein with GitHub Copilot CLI as its agent ("agent: copilot"), jailed: both attempts
# write the file through Copilot CLI on Haskap's proxy, Haskap's check refuses what it
# refuses, the tests pick the winner.
@pytest.mark.skipif(not _ready() or registry.get("copilot-cli") is None
                    or install.installed(registry.get("copilot-cli")) is None,
                    reason="Bernstein or GitHub Copilot CLI is not installed here, or no sandbox")
def test_copilot_cli_agents_compete_jailed(tmp_path):
    from tests.entries import test_opencode_adapter as oc

    srv = oc._serve(copilot_script)
    task = tmp_path / "task.md"
    task.write_text("agent: copilot\nCreate hello.txt containing the line 'hello from "
                    "bernstein'.\n", encoding="utf-8")
    tests = tmp_path / "tests.txt"
    tests.write_text(TESTS + "\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "bernstein", "compete", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "tests": tests}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello from bernstein\n"
    assert not (ws / "blocked.txt").exists()
    record = json.loads((tmp_path / "out" / "compete.json").read_text(encoding="utf-8"))
    assert record["agent"] == "copilot" and len(record["candidates"]) == 2
    assert all(c["tests_passing"] for c in record["candidates"])
    seen = oc.ScriptedChat.seen
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    assert "did not allow" in json.dumps([s["body"] for s in seen])


# Each Kimi CLI agent's step, by its own conversation: the file, then a command Haskap refuses,
# then done. The review answers with a score.
def kimi_script(body: dict):
    flat = json.dumps(body)
    if "Score the candidate diff" in flat:
        return "0.8"
    if not body.get("tools"):
        return "Done."
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    if done == 0:
        return ("Shell", {"command": "printf 'hello from bernstein\\n' > hello.txt",
                          "timeout": 60})
    if done == 1:
        return ("Shell", {"command": "touch blocked.txt", "timeout": 60})
    return "Done: hello.txt written."


# Bernstein with Kimi CLI as its agent ("agent: kimi"), jailed: both attempts write the file
# through Kimi CLI on Haskap's proxy, started as Bernstein starts it (`kimi --yolo -c PROMPT`,
# its terminal UI on one prompt), Haskap's check refuses what it refuses, the tests pick the
# winner.
@pytest.mark.skipif(not _ready() or registry.get("kimi-cli") is None
                    or install.installed(registry.get("kimi-cli")) is None,
                    reason="Bernstein or Kimi CLI is not installed here, or no sandbox")
def test_kimi_cli_agents_compete_jailed(tmp_path):
    from tests.entries import test_opencode_adapter as oc

    srv = oc._serve(kimi_script)
    task = tmp_path / "task.md"
    task.write_text("agent: kimi\nCreate hello.txt containing the line 'hello from "
                    "bernstein'.\n", encoding="utf-8")
    tests = tmp_path / "tests.txt"
    tests.write_text(TESTS + "\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "bernstein", "compete", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "tests": tests}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello from bernstein\n"
    assert not (ws / "blocked.txt").exists()
    record = json.loads((tmp_path / "out" / "compete.json").read_text(encoding="utf-8"))
    assert record["agent"] == "kimi" and len(record["candidates"]) == 2
    assert all(c["tests_passing"] for c in record["candidates"])
    seen = oc.ScriptedChat.seen
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    assert "did not allow" in json.dumps([s["body"] for s in seen])
    # Neither attempt was offered a sub-agent or its own web tools.
    offered = {t["function"]["name"] for s in seen for t in s["body"].get("tools") or ()}
    assert "Shell" in offered and not offered & {"Agent", "FetchURL", "SearchWeb"}


# Each Aider agent's reply in its diff edit format, by its own conversation: the file, then
# done. The review answers with a score.
def aider_script(body: dict):
    flat = json.dumps(body)
    if "Score the candidate diff" in flat:
        return "0.8"
    # Its commit message (its auto-commits ask the model for one).
    if "commit message" in flat.lower():
        return "Add hello.txt"
    return ("hello.txt\n```\n<<<<<<< SEARCH\n=======\nhello from bernstein\n"
            ">>>>>>> REPLACE\n```\n")


# Bernstein with Aider as its agent ("agent: aider"), each attempt's Aider in a jail of its own:
# both write the file, the tests pick the winner.
@pytest.mark.skipif(not _ready() or registry.get("aider") is None
                    or install.installed(registry.get("aider")) is None,
                    reason="Bernstein or Aider is not installed here, or no sandbox")
def test_aider_agents_compete_jailed(tmp_path):
    from tests.entries import test_opencode_adapter as oc

    srv = oc._serve(aider_script)
    task = tmp_path / "task.md"
    task.write_text("agent: aider\nCreate hello.txt containing the line 'hello from bernstein'.\n", encoding="utf-8")
    tests = tmp_path / "tests.txt"
    tests.write_text(TESTS + "\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "bernstein", "compete", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "tests": tests}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello from bernstein\n"
    # (Nothing of Aider's own, or of Bernstein's, is in the change.)
    assert sorted(p.name for p in ws.iterdir()) == ["README.md", "hello.txt"]
    record = json.loads((tmp_path / "out" / "compete.json").read_text(encoding="utf-8"))
    assert record["agent"] == "aider" and len(record["candidates"]) == 2
    assert all(c["tests_passing"] for c in record["candidates"])
    seen = oc.ScriptedChat.seen
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
