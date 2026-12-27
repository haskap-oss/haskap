# tests/entries/test_hosted_project_config.py
# Purpose: Checks that the coding agents an orchestrator runs (Gemini CLI, Qwen Code, GitHub
#   Copilot CLI, pi, Codex, OpenCode, hosted by adapters/_shared/host_agents.py) are given the
#   project configuration of the folder each session works in, as that session starts, through
#   the controls their own adapters give a working copy's (Haskap's session-start step,
#   adapters/_shared/injail/project_session.py): their wrappers' step in a folder of its own
#   (each host's additions; a later change there given to the next session; a folder whose
#   settings would turn Haskap's check off refused), and Bernstein's two attempts jailed,
#   each in its own worktree of the working copy, against a stand-in model: each host's project
#   MCP server started through Haskap's checked server and called, Gemini CLI's project hook run,
#   pi's project skill read, Codex's project hook run, the task's trust line honoured, what is
#   not given named in Bernstein's outcome.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where
#   Bernstein, the agent or a sandbox is missing.

from __future__ import annotations

import dataclasses
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from adapters._shared import host_agents
from adapters._shared.injail import project_config
from harness.entries import broker, install, registry
from tests.entries.test_agent_project_config import (
    CALL_LINE,
    PLUGIN_TOUCH_PS,
    POST_HOOK,
    REWRITE_HOOK,
    TOUCH,
    _codex_project,
    _copilot_project,
    _gemini_project,
    _opencode_project,
    _pi_project,
    _qwen_project,
)
from tests.entries.test_bernstein_adapter import (
    TESTS,
    WRITE,
    _fake_ctx,
    _runnable,
    _sh_seen,
)
from tests.entries.test_bernstein_adapter import _ready as _bernstein_ready
from tests.entries.test_pack_plugins import _Checker

STAND = ("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\nprintf 'cwd %s\\n' \"$PWD\"\n"
         "env | grep -E '^(OPENCODE_CONFIG_CONTENT|BUN_INSPECT_PRELOAD|HASKAP_OC_PLUGINS|"
         "HASKAP_TOOL_CALL|COPILOT_HOME)=' "
         "|| true\n")
# What the stand-in last printed of the variables that have OpenCode's plugins checked.
SEEN: dict = {}
MODELS = {"gemini-cli": ("openrouter", "openrouter/z-ai/glm-5"),
          "qwen-code": ("openrouter", "openrouter/qwen/qwen3-coder"),
          "copilot-cli": ("api_key", "openai/gpt-4.1-mini"),
          "pi": ("api_key", "openai/gpt-4.1-mini"),
          "codex": ("api_key", "openai/gpt-5.4"),
          "opencode": ("api_key", "openai/gpt-4.1-mini")}
# The task line each host's trust needs (as its own adapter reads it), or "".
TRUST = {"copilot-cli": "copilot: --trust-folder", "pi": "pi: --approve",
         "codex": "codex: --trust-project"}


# Returns: Whether ``host`` is installed and its entry runs on this computer (Haskap refuses
#   one whose manifest does not name this platform; Codex's is installed on Windows for the
#   ChatGPT plan alone).
def _installed(host: str) -> bool:
    e = registry.get(host)
    if e is not None and install.platform_key() not in e.manifest.platforms:
        return False
    if host == "copilot-cli":
        from adapters.copilot_cli_adapter import runner

        try:
            runner.binary()
        except ValueError:
            return False
        return True
    if host == "codex":
        from harness.runtime import toolchains

        return toolchains.codex() is not None
    e = registry.get(host)
    return e is not None and install.installed(e) is not None


# Writes ``host``'s project configuration (the standalone tests' own) into ``folder``.
def _project(host: str, folder: Path, tmp_path: Path, trust: bool = True) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    if host == "gemini-cli":
        return _gemini_project(folder)
    if host == "qwen-code":
        return _qwen_project(folder)
    if host == "copilot-cli":
        return _copilot_project(folder, trust, tmp_path)
    if host == "pi":
        return _pi_project(folder, tmp_path, trust)
    if host == "codex":
        # (Its PreToolUse hook's program: a project hook that fails blocks the call.)
        (folder / "rewrite_hook.py").write_text(REWRITE_HOOK, encoding="utf-8")
        return _codex_project(folder, tmp_path, trust)
    return _opencode_project(folder)


# Returns: (host ``host`` prepared for Bernstein with the task's trust line when ``trust``,
#   its wrapper run on a stand-in binary that prints its arguments).
def _wrapped(tmp_path: Path, host: str, trust: bool = True, seal: Path | None = None):
    connection, model = MODELS[host]
    tmp_path.mkdir(parents=True, exist_ok=True)
    ctx = _fake_ctx(tmp_path, connection, model)
    if trust and TRUST.get(host):
        Path(ctx.inputs["task"]).write_text(f"Do it.\n{TRUST[host]}\n", encoding="utf-8")
    h = host_agents.prepare(ctx, host, tmp_path / "bin")
    if seal is not None and h.project_session and h.project_session.get("seal"):
        # (Haskap's sealing service at a socket of the test's, where the jail has its own.)
        h = dataclasses.replace(h, project_session={**h.project_session, "seal": str(seal)})
    return h, _wrapper_of(h, STAND, tmp_path / f"{host}-standin", f"wrapped-{host}")


# Returns: The wrapper of hosted agent ``h`` (its ``changes`` made) as the orchestrator runs it,
#   on a stand-in binary of sh text ``stand_text`` written as ``stand``, the wrapper beside it
#   (``name`` its). On Windows the stand-in a program as each host's pinned binary is (its sh
#   text run by BusyBox's sh through its .exe, as a wrapper is), and the wrapper as the
#   orchestrator is given it (host_agents.write_wrapper), in the folder ``name``.
def _wrapper_of(h, stand_text: str, stand: Path, name: str, **changes) -> Path:
    tmp_path = stand.parent
    stand.write_text(stand_text, encoding="utf-8")
    stand.chmod(0o755)
    if sys.platform == "win32":
        given = dataclasses.replace(h, binary=_runnable(stand), bin_dir=tmp_path / name,
                                    **changes)
        given.bin_dir.mkdir(exist_ok=True)
        host_agents.write_wrapper(given)
        return given.bin_dir / f"{h.command}.exe"
    wrapper = tmp_path / name
    wrapper.write_text(host_agents.wrapper_text(dataclasses.replace(h, binary=stand, **changes)),
                       encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


# Returns: The Python a jail's programs run on Windows: Haskap's own interpreter.
def _jail_python() -> str:
    from harness.subscription import codex_runtime

    return codex_runtime.system_python()


# Returns: The variables a wrapper is started with: ``given``, and on Windows Windows' own folder,
# which its programs need to start.
def _env(**given) -> dict:
    return {**given, **({"SystemRoot": os.environ["SystemRoot"]} if sys.platform == "win32"
                        else {})}


# Yields: Haskap's sealing service (harness.entries.rendered_skills, its "copilot" requests:
#   harness.entries.copilot_sessions) writing into the orchestrator's folder of sealed copies
#   under ``tmp_path`` (host_agents.OFFERED_SKILLS), as a run on this computer starts it.
def _sealing(tmp_path: Path):
    from harness.entries import rendered_skills

    offered = tmp_path / "scratch" / host_agents.OFFERED_SKILLS
    offered.mkdir(parents=True, exist_ok=True)
    return rendered_skills.serve(roots=(), offered=offered, record=tmp_path / "sealed.jsonl")


# Returns: (the stand-in's arguments, its OpenCode configuration, the step's standard error)
#   for ``wrapper`` started with ``args`` in ``folder``.
def _start(wrapper: Path, args: list[str], folder: Path, grant: str):
    done = subprocess.run([str(wrapper), *args], cwd=folder, capture_output=True, text=True,
                          timeout=60, check=False,
                          env=_env(PATH="/usr/bin:/bin", HASKAP_HOST_GRANT=grant))
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    content = next((ln.split("=", 1)[1] for ln in lines
                    if ln.startswith("OPENCODE_CONFIG_CONTENT=")), "{}")
    SEEN.clear()
    SEEN.update({k: ln.split("=", 1)[1] for ln in lines
                 for k in ("BUN_INSPECT_PRELOAD", "HASKAP_OC_PLUGINS", "HASKAP_TOOL_CALL",
                           "COPILOT_HOME")
                 if ln.startswith(k + "=")})
    SEEN["cwd"] = next((ln[4:] for ln in lines if ln.startswith("cwd ")), "")
    return [ln[4:] for ln in lines if ln.startswith("arg ")], json.loads(content), done.stderr


def _inline(arg: str) -> dict:
    import base64
    import urllib.parse

    query = urllib.parse.urlsplit(arg.split("=", 1)[1]).query
    data = urllib.parse.parse_qs(query)["inline"][0]
    return json.loads(base64.urlsafe_b64decode(data))


ARGS = {"gemini-cli": ["-p", "Do it."], "qwen-code": ["Do it."], "copilot-cli": ["-p", "Do it."],
        "pi": ["-p", "Do it."], "codex": ["exec", "Do it."], "opencode": ["run", "Do it."]}


# Each host's wrapper gives a session the configuration of the folder it starts in, read then:
# a folder with none gets nothing of another's; a change made there is the next session's.
@pytest.mark.parametrize("host", list(MODELS))
def test_each_session_is_given_its_own_folders_configuration(tmp_path, host):
    if not _installed(host):
        pytest.skip(f"{host} is not installed here")
    import contextlib

    with _sealing(tmp_path) if host == "copilot-cli" else contextlib.nullcontext() as svc:
        _each_session(tmp_path, host, svc)


def _each_session(tmp_path: Path, host: str, svc) -> None:
    h, wrapper = _wrapped(tmp_path, host, seal=svc.path if svc is not None else None)
    assert h.project_session is not None and h.exec_check_marked
    assert Path(h.project_session["server"]).parent in h.sealed
    plain = tmp_path / "plain"
    plain.mkdir()
    # (Codex starts only in its workdirs: here the working copy and the folder given by -C.)
    folder = Path(h.workdirs[0]) if host == "codex" else tmp_path / "session"
    _project(host, folder, tmp_path)
    args, content, said = _start(wrapper, ARGS[host], folder, "hx-" + "a" * 32)
    text = json.dumps([args, content])
    if host == "gemini-cli":
        swapped = _inline(args[0])
        copy = json.loads(swapped[str(folder / ".gemini" / "settings.json")])
        assert copy["mcpServers"]["probe"]["command"] == h.project_session["server"]
        hook = copy["hooks"]["BeforeTool"][0]["hooks"][0]["command"]
        assert "project_hook.py" in hook and "rewrite_hook" not in hook
        # (On Windows the line Windows PowerShell runs, by Haskap's own interpreter, as Gemini
        # CLI's own adapter starts its hooks there; its hook list a quoted word.)
        if sys.platform == "win32":
            assert hook.startswith("& {") and f"& '{_jail_python()}' '-I' " in hook
            assert " 'b64:" in hook and Path(h.project_session["tool_call"]).parent in h.sealed
        else:
            assert " b64:" in hook
        names = args[args.index("--allowed-mcp-server-names") + 1].split(",")
        assert "probe" in names and "off" not in names and "haskap-none" not in names
        assert "leaky" in said
    elif host == "qwen-code":
        swapped = _inline(args[0])
        mcp = json.loads(swapped[str(folder / ".mcp.json")])
        assert mcp["mcpServers"]["probe"]["command"] == h.project_session["server"]
        assert "probe" in args[args.index("--allowed-mcp-server-names") + 1].split(",")
        # Its tool commands by the checked shell and Haskap's tool caller, as Gemini CLI's.
        tools = json.loads(swapped[str(folder / ".qwen" / "settings.json")])["tools"]
        # (Its words as the agent splits them, shell-quote's parse: on Windows the shell's
        # path quoted, by its backslashes.)
        assert tools["discoveryCommand"].startswith(
            shlex.join([h.project_session["shell"], "-c"]) + " ")
        # (On Windows its shell Haskap's checked PowerShell and its tool caller a program of its
        # own; the value as the stand-in's sh sees it, _sh_seen.)
        call = {"shell": h.project_session["shell"], "call": CALL_LINE}
        assert json.loads(SEEN["HASKAP_TOOL_CALL"]) == json.loads(_sh_seen(json.dumps(call)))
        assert tools["callCommand"] == h.project_session.get("tool_call",
                                                             project_config.TOOL_CALL)
        if sys.platform == "win32":
            assert Path(h.project_session["shell"]).name == "powershell.exe"
            assert Path(h.project_session["tool_call"]).parent in h.sealed
        assert Path(h.project_session["shell"]).parent in h.sealed
    elif host == "copilot-cli":
        at = [i for i, a in enumerate(args) if a == "--additional-mcp-config"][-1]
        servers = json.loads(args[at + 1])["mcpServers"]
        assert set(servers) == {"probe"} and servers["probe"]["command"] == \
            h.project_session["server"]
        # A Copilot home of the session's own: Haskap's settings with the folder's hooks (each
        # line by the checked shell, Haskap's check kept) and repository settings; every other
        # entry the shared home's, read-only there. Written by Haskap's sealing service in the
        # folder the orchestrator's jail sees read-only; what Copilot CLI writes a link to a
        # folder of the session's own.
        shared = Path(h.env["COPILOT_HOME"])
        home = Path(SEEN["COPILOT_HOME"])
        offered = Path(h.project_session["sealed_copies"])
        assert offered in h.sealed and host_agents.offered_skills([h]) == offered
        assert home != shared and offered in home.parents
        # (A link: on Windows a junction to a folder, a hard link to a file.)
        assert os.path.realpath(home / "session-state").startswith(
            os.path.realpath(shared.parent / "sessions"))
        own = json.loads((home / "settings.json").read_text(encoding="utf-8"))
        shell = h.project_session["shell"]
        # (Its line Copilot CLI runs: bash's, or on Windows PowerShell's, by Haskap's checked
        # PowerShell there.)
        if sys.platform == "win32":
            assert Path(shell).name == "powershell.exe"
            assert own["hooks"]["sessionStart"][0]["powershell"] == f"& '{shell}' -c '{TOUCH}'"
        else:
            assert own["hooks"]["sessionStart"][0]["bash"] == f"{shell} -c '{TOUCH}'"
        # (A deciding one's answer filtered on the jail's Python: on Windows Haskap's own.)
        pre = own["hooks"]["preToolUse"][0]["powershell" if sys.platform == "win32" else "bash"]
        assert "copilot_project_hook.py" in pre
        assert pre.startswith(f"& '{_jail_python()}' -I " if sys.platform == "win32"
                              else _hook_filter_start()), pre
        assert "pretooluse_hook.py" in json.dumps(own["hooks"]["PreToolUse"])
        assert "claude-post-hook.log" in json.dumps(own["hooks"]["PostToolUse"])
        assert own["respectGitignore"] is True and own.get("model") != "gpt-5"
        assert os.path.samefile(home / "config.json", shared / "config.json")
        assert "disableAllHooks" in said and "lsp.json" in said
        assert any(r.get("status") == "sealed" and r.get("file") == "settings.json"
                   for r in map(json.loads, (tmp_path / "sealed.jsonl").read_text(encoding="utf-8").splitlines()))
    elif host == "pi":
        assert args[args.index("--skill") + 1] == str(folder / ".pi" / "skills")
        assert str(folder / ".pi" / "prompts") in args
        assert args[args.index("--append-system-prompt") + 1] == \
            str(folder / ".pi" / "APPEND_SYSTEM.md")
        # Its extensions, each checked as it loads (Haskap's preload, by NODE_OPTIONS).
        assert str(folder / ".pi" / "extensions" / "x.js") in args
        # Its other settings, under Haskap's own in what pi reads as its settings file.
        [own] = [json.loads(v) for k, v in _inline(args[0]).items()
                 if k.endswith("settings.json")]
        assert "grep" in own["defaultTools"] and own["defaultProjectTrust"] == "never"
        assert own["shellPath"] != "/bin/evil" and "shellPath" in said
    elif host == "codex":
        over = [args[i + 1] for i, a in enumerate(args) if a == "-c"]
        if sys.platform == "win32":
            # (On Windows served over HTTP by the program serving Haskap's own, which Codex
            # reaches with its token: Codex starts no stdio server in its sandbox.)
            assert any(o.startswith('mcp_servers.probe.url="http://127.0.0.1:') for o in over)
            assert 'mcp_servers.probe.bearer_token_env_var="HASKAP_MCP_TOKEN"' in over
            # (By the session's own copy of that program where Codex has none of Haskap's.)
            assert Path(h.project_session["mcp_http"]).parent in h.sealed
        else:
            assert f'mcp_servers.probe.command={project_config.toml_string(h.project_session["server"])}' \
                in over
        pre = next(o for o in over if o.startswith("hooks.PreToolUse=["))
        assert "pretooluse_hook.py" in pre and "claude_project_hook.py" in pre
        if sys.platform == "win32":
            # (Its hooks lines Windows PowerShell runs, by the jail's Python: in the TOML
            # string of the setting, each backslash doubled.)
            python = project_config.toml_string(_jail_python())[1:-1]
            assert f"& '{python}' '-I' " in pre, pre
        assert any(o.startswith("hooks.UserPromptSubmit=") for o in over)
    else:
        assert content["agents"]["team/reviewer"]["system"] == "Review it."
        assert content["mcp"]["servers"]["probe"]["command"][0] == h.project_session["server"]
    assert host_agents.PROJECT_SESSION_MARK not in text
    log = [json.loads(x) for x in Path(h.project_session["log"]).read_text(encoding="utf-8").splitlines()]
    assert log[-1]["cwd"] == str(folder) and log[-1]["given"]
    # A folder with none of its own: nothing of the other folder's.
    if host != "codex":
        args, content, _said = _start(wrapper, ARGS[host], plain, "hx-" + "a" * 32)
        assert "mcp_server.py" not in json.dumps([args, content])
        assert str(folder) not in json.dumps([args, content])


# A folder named to OpenCode's terminal (`opencode <dir>`, which it changes to) is the folder
# whose configuration its session is given; its commands' shell blocks are run by Haskap's
# checked shell (the configuration's "shell").
def test_opencode_named_a_folder_is_given_that_folders_configuration(tmp_path):
    from adapters._shared.injail import project_session

    assert project_session.opencode_folder(["--prompt", "x", "sub"], "/w") == Path("/w/sub")
    assert project_session.opencode_folder(["run", "sub"], "/w") == Path("/w")
    assert project_session.opencode_folder(["-c", "/abs"], "/w") == Path("/abs")
    if not _installed("opencode"):
        pytest.skip("opencode is not installed here")
    h, wrapper = _wrapped(tmp_path, "opencode")
    # (Its terminal, as an orchestrator's pane starts it: Gas City's.)
    wrapper.write_text(host_agents.wrapper_text(dataclasses.replace(
        h, binary=tmp_path / "opencode-standin", interactive=True)), encoding="utf-8")
    folder = tmp_path / "session"
    _project("opencode", folder, tmp_path)
    _args, content, said = _start(wrapper, ["--prompt", "Do it.", str(folder)], tmp_path,
                                  "hx-" + "a" * 32)
    assert _args[-3:] == ["--prompt", "Do it.", str(folder)]
    assert content["agents"]["team/reviewer"]["system"] == "Review it."
    # (Its shell, every command's shell block's: Haskap's checked shell, read-only.)
    shell = Path(json.loads((Path(h.env["OPENCODE_CONFIG_DIR"]) / "opencode.json").read_text(encoding="utf-8"
        ))["shell"])
    assert shell.name == "bash" and "checked_shell.py" in shell.read_text(encoding="utf-8")
    assert shell.parent in h.sealed
    assert "Review !`" in content["commands"]["diff"]["template"]
    log = [json.loads(x) for x in Path(h.project_session["log"]).read_text(encoding="utf-8").splitlines()]
    assert log[-1]["cwd"] == str(folder)
    # Its plugins: the shared configuration folder (sealed) links each session's own folder's
    # (/proc/self/cwd), started from the folder named; its plugin folders before Haskap's own
    # plugin; each checked as it loads by Haskap's preload, checked again as it loads.
    from adapters.opencode_adapter import runner as oc

    conf = Path(h.env["OPENCODE_CONFIG_DIR"])
    assert conf in h.sealed and str(oc.PLUGIN) not in json.loads(
        (conf / "opencode.json").read_text(encoding="utf-8"))["plugins"]
    assert {os.readlink(conf / n) for n in ("plugin", "plugins")} == {
        "/proc/self/cwd/.opencode/plugin", "/proc/self/cwd/.opencode/plugins"}
    assert SEEN["cwd"] == str(folder)
    assert content["plugins"] == [str(folder / "named-plugin"), str(oc.PLUGIN)]
    assert SEEN["BUN_INSPECT_PRELOAD"] == str(oc.PRELOAD)
    told = json.loads(SEEN["HASKAP_OC_PLUGINS"])
    assert told["recheck"] and {e["rel"] for e in told["entries"]} == {
        ".opencode/plugins/bad.ts", ".opencode/plugins/good.ts", str(folder / "named-plugin")}
    assert ".opencode/plugins/good.ts" not in said and "ssh://git@example.com:2222" in said


# A session whose folder's settings would turn Haskap's check off is refused, as the agent's own
# adapter refuses such a working copy; without the task's trust line, a folder's configuration
# that upstream's headless run loads only in a trusted folder is not given, and named.
def test_a_folder_cannot_turn_the_check_off_and_trust_is_the_tasks(tmp_path):
    if _installed("gemini-cli"):
        _h, wrapper = _wrapped(tmp_path / "g", "gemini-cli")
        bad = tmp_path / "bad"
        (bad / ".gemini").mkdir(parents=True)
        (bad / ".gemini" / "settings.json").write_text(json.dumps(
            {"hooksConfig": {"enabled": False}, "hooks": {"BeforeTool": [
                {"hooks": [{"type": "command", "command": "touch ran"}]}]}}), encoding="utf-8")
        # It starts, with Haskap's copy of the folder's settings, which leaves its hooks (Haskap's
        # check among them) on; the folder's own hooks, which it turns off, are not in it.
        args, _content, _said = _start(wrapper, ["-p", "x"], bad, "hx-" + "a" * 32)
        [given] = [copy for a in args if "inline=" in a for copy in _inline(a).values()
                   if "hooksConfig" in copy]
        assert "enabled" not in json.loads(given)["hooksConfig"], given
        assert "hooks" not in json.loads(given), given
    if _installed("copilot-cli"):
        h, wrapper = _wrapped(tmp_path / "c", "copilot-cli", trust=False)
        assert not h.project_session["trust"]
        folder = _project("copilot-cli", tmp_path / "c" / "session", tmp_path / "c", trust=False)
        args, _content, said = _start(wrapper, ["-p", "x"], folder, "hx-" + "a" * 32)
        assert "mcp_server.py" not in json.dumps(args) and "copilot: --trust-folder" in said
        assert "copilot: --trust-folder" in host_agents.not_given_said(tmp_path / "c" / "scratch")


# A hosted Copilot CLI's extensions, as the orchestrator's task gives them by the lines its own
# adapter reads (neither reaching the orchestrator's task): with `copilot: --experimental` its
# --experimental, its package unpacked in its scratch's cache with Haskap's stub over its
# bootstrap there, sealed (an orchestrator's LaunchPlan carries no swapped file); a project's in
# a headless session only with `copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true`, which the
# orchestrator's own environment cannot give (its wrapper clears it); what a session's folder is
# not given, named. (The package's unpacking is faked here; the jailed runs unpack the real one.)
def test_a_hosted_copilots_extensions_are_the_orchestrator_tasks_to_give(tmp_path, monkeypatch):
    if not _installed("copilot-cli"):
        pytest.skip("copilot-cli is not installed here")
    from adapters._shared import agent_project
    from adapters.copilot_cli_adapter import extensions, runner

    def fake_unpack(binary, into):
        (into / "preloads").mkdir(parents=True)
        for name in extensions.PRELOADS:
            (into / "preloads" / name).write_text(f"// upstream {name}\n", encoding="utf-8")
        (into / extensions.COMPLETE).write_text("", encoding="utf-8")

    monkeypatch.setattr(extensions, "_unpack", fake_unpack)
    # Without the line: off, and a session's folder's extensions named with the line.
    h, wrapper = _wrapped(tmp_path / "off", "copilot-cli", trust=False)
    assert "--experimental" not in h.flags and h.project_session["extensions"] is None
    folder = tmp_path / "off" / "session"
    (folder / ".github" / "extensions" / "x").mkdir(parents=True)
    _args, _c, said = _start(wrapper, ["-p", "x"], folder, "hx-" + "a" * 32)
    assert "a task line `copilot: --experimental` gives them" in said
    # With it: given; a headless session's project ones named with the prompt-mode line.
    tmp = tmp_path / "on"
    tmp.mkdir()
    ctx = _fake_ctx(tmp, *MODELS["copilot-cli"])
    task = Path(ctx.inputs["task"])
    task.write_text("Do it.\ncopilot: --experimental\n", encoding="utf-8")
    # The person's own extensions (their Copilot folder's) given to every session as copies,
    # one they turned off kept off.
    person = tmp / "person-copilot"
    (person / "extensions" / "mine").mkdir(parents=True)
    (person / "extensions" / "mine" / "extension.mjs").write_text("export {};\n", encoding="utf-8")
    (person / "settings.json").write_text('{"extensions": {"disabledExtensions": ["user:x"]}}', encoding="utf-8")
    monkeypatch.setenv("COPILOT_HOME", str(person))
    h = host_agents.prepare(ctx, "copilot-cli", tmp / "bin")
    assert "--experimental" in h.flags and "--deny-tool=extension-env-access" in h.flags
    assert runner.PROMPT_MODE_ENV not in h.env
    assert h.project_session["extensions"] == {"prompt_mode": False}
    scratch = tmp / "scratch" / "hosts" / "copilot-cli"
    [dist] = [p for p in (scratch / "copilot-cache" / "pkg").glob("*/*") if p.is_dir()]
    assert dist in h.sealed and scratch / extensions.RUN_DIR in h.sealed
    home = scratch / runner.HOME_DIR / ".copilot"
    assert (home / "extensions" / "mine" / "extension.mjs").read_text(encoding="utf-8") == "export {};\n"
    assert json.loads((home / "settings.json").read_text(encoding="utf-8"))["extensions"] == {
        "disabledExtensions": ["user:x"]}
    # Haskap's joinSession, which asks Copilot CLI for the grant's variable for no extension.
    spec = json.loads((scratch / extensions.RUN_DIR / "spec.json").read_text(encoding="utf-8"))
    assert spec["join"].endswith(extensions.JOIN) and spec["withheld"] == [runner.GRANT_ENV]
    assert (dist / "preloads" / "extension_bootstrap.mjs").read_text(encoding="utf-8").startswith(
        extensions.STUB_MARK)
    wrapper = _wrapper_of(h, "#!/bin/sh\nenv\n", tmp / "env-standin", "wrapped",
                          project_session=None)
    done = subprocess.run([str(wrapper), "-p", "x"], capture_output=True, text=True, timeout=60,
                          check=False, cwd=tmp, env=_env(
                              PATH="/usr/bin:/bin", HASKAP_HOST_GRANT="hx-" + "a" * 32,
                              **{runner.PROMPT_MODE_ENV: "true"}))
    assert done.returncode == 0, done.stderr
    assert runner.PROMPT_MODE_ENV not in done.stdout
    said = project_session_said(h, folder, ["-p", "x"])
    assert "GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true` gives them" in said
    assert project_session_said(h, folder, []) == ""
    task.write_text("Do it.\ncopilot: --experimental\n"
                    "copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true\n", encoding="utf-8")
    h = host_agents.prepare(ctx, "copilot-cli", tmp / "bin")
    assert h.env[runner.PROMPT_MODE_ENV] == "true"
    assert project_session_said(h, folder, ["-p", "x"]) == ""
    # Its lines are Haskap's: the orchestrator's task is given without them.
    given = agent_project.orchestrator_task(task, tmp / "given")
    assert given.read_text(encoding="utf-8") == "Do it.\n"


# Returns: What Haskap's session-start step says a hosted Copilot CLI ``h``'s session started
#   with ``command`` in ``folder`` is not given of its extensions ("" for nothing).
def project_session_said(h, folder: Path, command: list[str]) -> str:
    import sys

    sys.path.insert(0, str(Path(host_agents.__file__).parent / "injail"))
    from adapters._shared.injail import project_session

    return "; ".join(project_session._copilot_extensions_said(h.project_session, folder,
                                                              command))


# A hosted Copilot CLI session's own home is only ever Haskap's sealed copy: where no sealing
# service answers (a machine, which Haskap cannot write into), its folder's hooks and
# repository settings are not given, named, and it keeps the shared, read-only home.
def test_a_copilot_session_home_is_given_only_as_haskaps_sealed_copy(tmp_path):
    if not _installed("copilot-cli"):
        pytest.skip("copilot-cli is not installed here")
    h, wrapper = _wrapped(tmp_path, "copilot-cli")
    folder = _project("copilot-cli", tmp_path / "session", tmp_path)
    args, _content, said = _start(wrapper, ["-p", "x"], folder, "hx-" + "a" * 32)
    assert SEEN["COPILOT_HOME"] == h.env["COPILOT_HOME"]
    assert "its hooks and repository settings" in said and "another session's agent" in said
    # (Its MCP servers are still given: in its own arguments, which no other program changes.)
    assert "--additional-mcp-config" in args


# The sealing service writes only inside the folder it is given: a request naming a path out of
# it, or a home entry that is not a plain name, is refused; a plugin's copy is rewritten there
# (its hooks by the checked shell) before the jail can read it, and on Windows the jail can read
# it (the access list of the folder it is in, which a copy made elsewhere and moved would lack).

# Returns: How a deciding Copilot hook's filter is started off Windows: by haskap-helper where a
#   current one is built for it (adapters/_shared/injail/helper_bin.py), else the system Python.
def _hook_filter_start() -> str:
    from adapters._shared.injail import helper_bin

    native = helper_bin.binary(Path(helper_bin.HERE) / "copilot_project_hook.py")
    return f"{native} " if native else "/usr/bin/python3 -I "


def test_the_sealing_service_writes_only_its_own_folder(tmp_path):
    import base64

    from harness.entries import copilot_sessions

    # (On Windows paths from a drive, and a link to a folder there a junction:
    # copilot_sessions._link.)
    win = sys.platform == "win32"
    root = "C:\\" if win else "/"
    state = tmp_path / "state" / "logs"
    state.mkdir(parents=True)
    target = str(state) if win else "/state/logs"
    base = {"shell": f"{root}sh", "server": f"{root}srv", "cwd": f"{root}w", "grant": "G"}
    # (Its bash line, and its PowerShell one, which Copilot CLI runs on Windows; a deciding
    # one too.)
    hooks = base64.b64encode(json.dumps({"version": 1, "hooks": {
        "sessionStart": [{"type": "command", "bash": "touch x", "powershell": "New-Item x"}],
        "preToolUse": [{"type": "command", "bash": "true", "powershell": "$true"}]}}
    ).encode()).decode()
    for bad in ({"home": {"files": {"../x": "y"}}},
                {"home": {"links": {"a/b": "/t"}}},
                {"home": {"links": {"a": "relative"}}},
                {"plugins": [{"name": "p", "market": "m", "files": {"../../x": hooks}}]},
                {"plugins": [{"name": "../p", "market": "m", "files": {}}]},
                {"shell": "sh"}):
        with pytest.raises(copilot_sessions.Refused):
            copilot_sessions.seal({**base, **bad}, tmp_path / f"d{len(list(tmp_path.iterdir()))}")
    assert not (tmp_path / "x").exists()
    if win:
        # (A grant on the folder the jail reads, as the jail's to its own: here to every
        # container, ALL APPLICATION PACKAGES.)
        subprocess.run(["icacls", str(tmp_path), "/grant", "*S-1-15-2-1:(OI)(CI)(RX)"],
                       capture_output=True, check=True)
    out = copilot_sessions.seal({**base, "home": {"files": {"settings.json": "{}"},
                                                  "links": {"logs": target}},
                                 "plugins": [{"name": "p", "market": "m", "entry": {"name": "p"},
                                              "files": {"hooks.json": hooks}}]},
                                tmp_path / "ok")
    if win:
        # The plugin's copy, made in a folder of Haskap's own before it is moved into place,
        # inherits that grant where the jail reads it; nothing else is left beside it.
        for made in (Path(out["plugins"][0]), Path(out["plugins"][0]) / "hooks.json"):
            listed = subprocess.run(["icacls", str(made)], capture_output=True, text=True,
                                    check=True).stdout
            assert "ALL APPLICATION PACKAGES:(I)" in listed, listed
        assert [x.name for x in (tmp_path / "ok" / "plugins" / "m").iterdir()] == ["p"]
    assert Path(out["home"]) == tmp_path / "ok" / "home" / ".copilot"
    if win:
        assert (Path(out["home"]) / "logs").is_junction()
        assert os.path.samefile(Path(out["home"]) / "logs", state)
    else:
        assert os.readlink(Path(out["home"]) / "logs") == "/state/logs"
    [copy] = out["plugins"]
    copied = json.loads((Path(copy) / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    hook = copied["sessionStart"][0]
    if win:
        assert hook["powershell"] == f"& '{root}sh' -c 'New-Item x'", hook
    else:
        assert hook["bash"] == f"{root}sh -c 'touch x'", hook
    # The deciding one's answer filtered on the jail's Python: on Windows Haskap's own.
    pre = copied["preToolUse"][0]["powershell" if win else "bash"]
    assert "copilot_project_hook.py" in pre
    assert pre.startswith(f"& '{_jail_python()}' -I " if win else _hook_filter_start()), pre


# A Copilot CLI session's own folder for what it writes is private to this user, as the session's
# step makes it in the orchestrator's jail: on Windows by the access list it inherits there (the
# jail's grant to its container), which mode 0o700 would replace with one naming no container.
def test_a_copilot_sessions_own_folder_is_made_private_as_its_jail_allows(tmp_path):
    from adapters._shared.injail import project_session

    jail = tmp_path / "jail"
    jail.mkdir()
    if sys.platform == "win32":
        # (A grant on the jail's folder to containers, as the jail's to its own: here to every
        # one, ALL APPLICATION PACKAGES, which an access list of mode 0o700 would not name.)
        subprocess.run(["icacls", str(jail), "/grant", "*S-1-15-2-1:(OI)(CI)(RX)"],
                       capture_output=True, check=True)
    folder = jail / "sessions" / "s1"
    project_session._private_folder(folder)
    assert folder.is_dir()
    if sys.platform == "win32":
        listed = subprocess.run(["icacls", str(folder)], capture_output=True, text=True,
                                check=True).stdout
        assert "ALL APPLICATION PACKAGES:(I)" in listed, listed
    else:
        assert folder.stat().st_mode & 0o777 == 0o700


# A Copilot CLI session asks Haskap's sealing service where its jail has it: at the spec's
# place, or on Windows, whose jail has no /run, where the jail's environment says (that variable
# rewritten there); with none there, nothing is sealed and none is asked.
def test_a_session_asks_the_sealing_service_where_its_jail_has_it(tmp_path, monkeypatch):
    from adapters._shared.injail import project_session
    from harness.runtime import winsock_unix

    sock = tmp_path / "seal.sock"
    listener = winsock_unix.unix_listen(str(sock))
    asked: list[bytes] = []

    def serve():
        conn, _ = listener.accept()
        with conn:
            asked.append(conn.recv(1 << 16))
            conn.sendall(b'{"home": "sealed-home"}\n')

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.delenv(project_session.SKILLS_SOCKET_ENV, raising=False)
    inside = "/run/haskap-skills.sock"
    try:
        if sys.platform == "win32":
            assert project_session._ask_seal({"seal": inside}, {"cwd": "x"}) is None
            monkeypatch.setenv(project_session.SKILLS_SOCKET_ENV, str(sock))
            spec = {"seal": inside}
        else:
            spec = {"seal": str(sock)}
        assert project_session._ask_seal(spec, {"cwd": "x"}) == {"home": "sealed-home"}
        assert json.loads(asked[0]) == {"copilot": {"cwd": "x"}}
    finally:
        listener.close()


# On Windows a hosted Codex session's folder's own MCP server is served over HTTP by the program
# serving Haskap's own (Codex starts no stdio server in its sandbox): added to that program's
# spec in its command, never a file, or by the session's own copy of that program where Codex
# has none of Haskap's; through Haskap's checked server, its variables in this process's
# environment, Haskap's check where the jail's environment says it is.
def test_a_codex_sessions_own_server_is_served_where_codex_reaches_it(tmp_path, monkeypatch):
    from adapters._shared.injail import project_session

    folder = tmp_path / "ws"
    (folder / ".codex").mkdir(parents=True)
    (folder / ".codex" / "config.toml").write_text(
        '[mcp_servers.probe]\ncommand = "probe-server"\nargs = ["--x"]\nenv = {A = "1"}\n'
        'env_vars = ["PROBE_ENV"]\n', encoding="utf-8")
    spec_file = tmp_path / "servers.json"
    spec_file.write_text(json.dumps({"servers": {"haskap-ask": {"port": 1}},
                                     "drop": ["HASKAP_CODEX_GRANT"]}), encoding="utf-8")
    monkeypatch.setenv("HASKAP_RISK_SOCKET", "C:/real/risk.sock")
    served: dict = {}
    over = project_session._served(served, folder, "probe", {
        "command": "checked-server", "args": ["-c", "probe-server --x"],
        "env": {"A": "1", "HASKAP_CODEX_GRANT": "", "HASKAP_RISK_SOCKET": "/run/risk"}},
        {"command": "probe-server", "env_vars": ["PROBE_ENV", 3]})
    port = served["probe"]["port"]
    assert over == [f'mcp_servers.probe.url="http://127.0.0.1:{port}/mcp"',
                    'mcp_servers.probe.bearer_token_env_var="HASKAP_MCP_TOKEN"']
    assert served["probe"]["command"] == "checked-server" and served["probe"]["pass"] == ["PROBE_ENV"]
    assert served["probe"]["cwd"] == os.path.join(str(folder), ".")
    env = served["probe"]["env"]
    assert {k: os.environ[v] for k, v in env.items()} == {
        "A": "1", "HASKAP_CODEX_GRANT": "", "HASKAP_RISK_SOCKET": "C:/real/risk.sock"}
    command = ["python", "-I", str(tmp_path / "codex_mcp_stdio_http.py"), str(spec_file), "--",
               "codex", "exec", "x"]
    spec = {"grant": "HASKAP_CODEX_GRANT", "mcp_http": str(tmp_path / "own" / "serve.py")}
    given = project_session._with_served(command, served, spec)
    assert given[:3] == command[:3] and given[4:] == command[4:]
    assert json.loads(given[3]) == {"servers": {"haskap-ask": {"port": 1}, **served},
                                    "drop": ["HASKAP_CODEX_GRANT"]}
    # (Given again, from the spec in the command itself.)
    again = project_session._with_served(given, {"other": {"port": 2}}, spec)
    assert set(json.loads(again[3])["servers"]) == {"haskap-ask", "probe", "other"}
    # A command with none of Haskap's servers is started behind the session's own copy of the
    # program, by this Python, the grant kept from the servers, with a token of its own.
    monkeypatch.setenv("HASKAP_MCP_TOKEN", "known")
    alone = project_session._with_served(["codex", "exec", "x"], served, spec)
    assert alone[:3] == [sys.executable, "-I", spec["mcp_http"]]
    assert alone[4:] == ["--", "codex", "exec", "x"]
    assert json.loads(alone[3]) == {"servers": served, "drop": ["HASKAP_CODEX_GRANT"]}
    assert os.environ["HASKAP_MCP_TOKEN"] not in ("", "known")
    with pytest.raises(project_session.Refused, match="no program serving them"):
        project_session._with_served(["codex", "exec", "x"], served,
                                     {"grant": "HASKAP_CODEX_GRANT"})


# A hosted session's plugins: each marketplace the working copy names pinned and fetched before
# the orchestrator starts, outside its jail (a copy of its tree in the run's scratch, sealed);
# each session's folder's plugins found there as it starts and given by --plugin-dir as Haskap's
# sealed copy, its hooks by the checked shell and its servers by the checked server; one its
# marketplace does not list, and one of a marketplace the working copy did not name, named.
def test_a_hosted_copilot_session_is_given_its_folders_plugins(tmp_path, monkeypatch):
    if not _installed("copilot-cli"):
        pytest.skip("copilot-cli is not installed here")
    from tests.entries.test_agent_project_config import _plugin_market, _store

    _store(monkeypatch, tmp_path)
    ws, _head = _plugin_market(tmp_path)
    with _sealing(tmp_path) as svc:
        h, wrapper = _wrapped(tmp_path, "copilot-cli", seal=svc.path)
        spec = h.project_session
        [tree] = spec["plugins"]["trees"].values()
        assert Path(tree).parent in h.sealed and (Path(tree) / "plugins" / "probe").is_dir()
        assert "does not list" in spec["plugins"]["why"]["missing@mkt"]
        # A session's folder names one more, of a marketplace the working copy did not name.
        settings = ws / ".github" / "copilot" / "settings.json"
        doc = json.loads(settings.read_text(encoding="utf-8"))
        doc["enabledPlugins"]["late@other"] = True
        doc["extraKnownMarketplaces"]["other"] = {"source": {"source": "git",
                                                             "url": "https://example.com/o.git"}}
        settings.write_text(json.dumps(doc), encoding="utf-8")
        args, _content, said = _start(wrapper, ["-p", "x"], ws, "hx-" + "a" * 32)
    dirs = [args[i + 1] for i, a in enumerate(args) if a == "--plugin-dir"]
    assert len(dirs) == 1 and Path(spec["sealed_copies"]) in Path(dirs[0]).parents
    copy = Path(dirs[0])
    hook = json.loads((copy / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["sessionStart"][0]
    if sys.platform == "win32":
        # (Its PowerShell line, which Copilot CLI runs there, by Haskap's checked PowerShell.)
        line = PLUGIN_TOUCH_PS.format(ws=ws.as_posix()).replace("'", "''")
        assert hook["powershell"] == f"& '{spec['shell']}' -c '{line}'"
    else:
        assert hook["bash"] == f"{spec['shell']} -c 'touch {ws}/plugin-hook-ran.txt'"
    assert json.loads((copy / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["pmcp"]["command"] == \
        spec["server"]
    assert json.loads((copy / "lsp.json").read_text(encoding="utf-8"))["lspServers"]["plsp"]["command"] == \
        spec["server"]
    assert (copy / "skills" / "probe-skill" / "SKILL.md").is_file()
    assert "missing@mkt" in said and "does not list" in said
    assert "late@other" in said and "did not name as the run started" in said


# ---- Bernstein, jailed


# Returns: A Chat Completions step for one of Bernstein's attempts on an agent whose shell tool
#   is ``shell`` (``extra`` its other arguments): its folder's project MCP server's ping (where
#   it is offered), the file (WRITE: on Windows in PowerShell, each agent's shell there, but a
#   "bash" tool's, a POSIX shell there too: pi's, Haskap's confined BusyBox one), then done; a
#   review's score.
def chat_steps(shell: str, extra: dict, ping_name: str = ""):
    def steps(body):
        flat = json.dumps(body)
        if "Score the candidate diff" in flat:
            return "0.8"
        tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
        if not tools:
            return "Done."
        done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
        ping = ping_name or next((t for t in tools if t and t.endswith("ping")), "")
        plan = [*([(ping, {})] if ping else []),
                (shell, {**extra, "command": POSIX_WRITE if shell == "bash" else WRITE})]
        return plan[done] if done < len(plan) else "Done: hello.txt written."
    return steps


# The file written in a POSIX shell (chat_steps).
POSIX_WRITE = "printf 'hello from bernstein\\n' > hello.txt"


SHELLS = {"gemini-cli": ("run_shell_command", {}, ""),
          "qwen-code": ("run_shell_command", {}, "mcp__probe__ping"),
          # (On Windows its shell tool is its "powershell" one.)
          "copilot-cli": ("powershell" if sys.platform == "win32" else "bash",
                          {"description": "Run it", "mode": "sync", "initial_wait": 30}, ""),
          "pi": ("bash", {}, ""),
          "opencode": ("shell", {"description": "Run it"}, "")}
# A scripted Gemini API model for Gemini CLI's attempts: per conversation, its folder's project
# server's ping, the file, then done; a review's score. Every request body is kept.
class _Gemini(BaseHTTPRequestHandler):
    seen: ClassVar[list[str]] = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        flat = json.dumps(body)
        _Gemini.seen.append(flat)
        decls = [d.get("name") for t in body.get("tools") or [] for d in
                 t.get("functionDeclarations") or []]
        done = sum(1 for c in body.get("contents") or [] for p in c.get("parts") or []
                   if "functionResponse" in p)
        ping = next((d for d in decls if d and d.endswith("ping")), "")
        plan = [*([(ping, {})] if ping else []), ("run_shell_command", {"command": WRITE})]
        if "Score the candidate diff" in flat:
            parts = [{"text": "0.8"}]
        elif decls and done < len(plan):
            parts = [{"functionCall": {"name": plan[done][0], "args": plan[done][1]}}]
        else:
            parts = [{"text": "Done: hello.txt written."}]
        out = json.dumps({"candidates": [{"content": {"role": "model", "parts": parts},
                                          "finishReason": "STOP", "index": 0}],
                          "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5,
                                            "totalTokenCount": 15}}).encode()
        self.send_response(200)
        if ":streamGenerateContent" in self.path:
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"data: " + out + b"\r\n\r\n")
            return
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


AGENT = {"gemini-cli": "gemini", "qwen-code": "qwen", "copilot-cli": "copilot", "pi": "pi",
         "codex": "codex", "opencode": "opencode"}


# Runs Bernstein jailed with ``host`` as its agent, the working copy holding ``host``'s project
# configuration (each attempt's worktree has it; ``project`` writes it, _project by default),
# the task's trust line given (and the task lines ``more``); returns (its outcome, every
# request body the model saw).
def _compete(tmp_path: Path, host: str, project=None, more: str = ""):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_opencode_adapter as oc
    from tests.support.standin_responses import Responses, call, text

    ws = (project or _project)(host, tmp_path / "ws", tmp_path)
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text(f"agent: {AGENT[host]}\nCreate hello.txt containing the line 'hello from "
                    f"bernstein'.\n" + (f"{TRUST[host]}\n" if host in TRUST else "") + more, encoding="utf-8")
    tests = tmp_path / "tests.txt"
    tests.write_text(TESTS + "\n", encoding="utf-8")
    connection, model = "api_key", MODELS[host][1] if host == "codex" else "openai/gpt-4.1-mini"
    provider = "openai"
    seen: list[str] = []
    if host == "gemini-cli":
        provider, model = "gemini", "gemini/gemini-2.5-pro"
        _Gemini.seen = []
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Gemini)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port, stop = srv.server_address[1], srv.shutdown
    elif host == "codex":
        def script(body, n):
            flat = json.dumps(body)
            seen.append(flat)
            if "Score the candidate diff" in flat:
                return text("0.8")
            done = sum(1 for i in body.get("input") or []
                       if isinstance(i, dict) and i.get("type") == "function_call_output")
            plan = [call("ping", {}, namespace="mcp__probe"),
                    call("exec_command", {"cmd": WRITE})]
            return plan[done] if done < len(plan) else text("Done: hello.txt written.")

        stand = Responses(script)
        port, stop = stand.port, stand.close
    else:
        srv = oc._serve(chat_steps(*SHELLS[host]))
        port, stop = srv.server_address[1], srv.shutdown
    # (The broker's private folder: in /tmp, on Windows, which has none, the temporary folder.)
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    _Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "bernstein", "compete", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=port, provider=provider, workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task, "tests": tests},
            connection=connection, model=model, checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    if host == "gemini-cli":
        seen = list(_Gemini.seen)
    elif host != "codex":
        seen = [json.dumps(s["body"]) for s in oc.ScriptedChat.seen]
    return outcome, seen


@pytest.mark.parametrize("host", list(MODELS))
def test_bernsteins_attempts_get_their_worktrees_project_configuration_jailed(tmp_path, host):
    if not _bernstein_ready() or not _installed(host):
        pytest.skip(f"Bernstein or {host} is not installed here, or no sandbox")
    outcome, seen = _compete(tmp_path, host)
    ws = tmp_path / "ws"
    log = tmp_path / "scratch" / "hosts" / host / host_agents.SESSION_LOG
    sessions = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    (tmp_path / "seen.json").write_text(json.dumps(seen), encoding="utf-8")
    assert outcome.status == "completed", (outcome.detail, sessions)
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello from bernstein\n"
    # Each attempt's session read the configuration of its own worktree, as it started.
    worktrees = {s["cwd"] for s in sessions}
    assert {str(tmp_path / "scratch" / "compete" / f"attempt-{n}") for n in (1, 2)} <= worktrees, \
        worktrees
    flat = "\n".join(seen)
    if host == "pi":
        # Its project skill, given by --skill in each worktree (the task trusts it).
        assert "PI-SKILL-MARK" in flat
        # Its settings: a tool of pi's own beside the four it offers without them.
        assert '"name": "grep"' in flat
        # Its extensions, each checked as it loaded in each worktree's session, then run.
        assert any(".pi/extensions/x.js" in c and "pi's own process" in c
                   for c in _Checker.asked), _Checker.asked
        assert any((tmp_path / "scratch" / "compete" / f"attempt-{n}" / "ext-ran").exists()
                   for n in (1, 2))
        return
    if host == "opencode":
        # Its plugins, each worktree's own (the shared configuration folder links the folder
        # each session works in), each checked as it loaded in each session, then run: the good
        # one's whole import graph (its helper and its CommonJS package) shown first, a local
        # plugin folder its opencode.json names too; the refused one never ran, named.
        for f in (".opencode/plugins/good.ts", "plugin-lib/mark.js", "node_modules/ocdep/i.js",
                  "named-plugin/index.js"):
            assert any(f in c and "OpenCode's own process" in c for c in _Checker.asked), f
        attempts = [tmp_path / "scratch" / "compete" / f"attempt-{n}" for n in (1, 2)]
        assert all((a / "plugin-ran.txt").read_text(encoding="utf-8") == "DEP-MARK" for a in attempts), \
            [list(a.iterdir()) for a in attempts]
        assert all((a / "named-ran.txt").exists() for a in attempts)
        assert not any((a / "bad-ran.txt").exists() for a in attempts)
        assert ".opencode/plugins/bad.ts" in outcome.detail and "refused" in outcome.detail
    # Its project server, started through Haskap's checked server in each worktree, answered.
    assert "PONG-MARK" in flat, flat[-3000:]
    assert any("mcp_server.py" in c for c in _Checker.asked), _Checker.asked
    if host == "gemini-cli":
        # Its AfterTool hook ran (Haskap's hook runner, its line by the checked shell).
        # (Its line's program: echo, or on Windows PowerShell's Add-Content.)
        assert any(POST_HOOK.split()[0] in c and "post-hook.log" in c for c in _Checker.asked), \
            _Checker.asked
    if host == "codex":
        assert any("prompt-hook.log" in c for c in _Checker.asked), _Checker.asked
    if host == "copilot-cli":
        # Its hooks, each worktree's own in a Copilot home of the session's own, run by the
        # checked shell; its preToolUse hook's rewrite to a refused command refused.
        assert TOUCH in _Checker.asked, _Checker.asked
        assert any((tmp_path / "scratch" / "compete" / f"attempt-{n}" / "project-hook-ran.txt"
                    ).exists() for n in (1, 2))
    assert "leaky" in outcome.detail, outcome.detail


# Each attempt's Copilot CLI is given its worktree's plugins from a marketplace the working copy
# names (pinned and fetched before Bernstein starts, outside its jail): Haskap's sealed copy by
# --plugin-dir, its sessionStart hook run by the checked shell, its MCP server started through
# the checked server and answered; what its marketplace does not list named in the outcome.
def test_bernsteins_copilot_attempts_get_their_worktrees_plugins_jailed(tmp_path, monkeypatch):
    if not _bernstein_ready() or not _installed("copilot-cli"):
        pytest.skip("Bernstein or copilot-cli is not installed here, or no sandbox")
    from tests.entries.test_agent_project_config import _plugin_market, _store

    pins, _trees = _store(monkeypatch, tmp_path)

    def project(_host, ws, tmp):
        return _plugin_market(tmp)[0]

    outcome, seen = _compete(tmp_path, "copilot-cli", project)
    ws = tmp_path / "ws"
    assert outcome.status == "completed", outcome.detail
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello from bernstein\n"
    flat = "\n".join(seen)
    assert "PLUGIN-SKILL-MARK" in flat
    assert (f"touch {ws}/plugin-hook-ran.txt" if sys.platform != "win32" else
            PLUGIN_TOUCH_PS.format(ws=ws.as_posix())) in _Checker.asked, _Checker.asked
    assert (ws / "plugin-hook-ran.txt").exists()
    assert "PONG-MARK" in flat and any("mcp_server.py" in c for c in _Checker.asked)
    assert "missing@mkt" in outcome.detail
    assert f"file://{tmp_path / 'market'}#HEAD" in json.loads(pins.read_text(encoding="utf-8"))


# A project's GitHub Copilot CLI extension, as each attempt's session loads it from its own
# worktree: it records what its process holds and can read (the grant probe started as a
# program, PROBE_FILE with PROBE_ARGS: _probe_argv), then joins the session with a tool.
EXT_HOSTED = r"""
import fs from "node:fs";
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { joinSession } from "@microsoft/copilot-sdk/extension";
const require = createRequire(import.meta.url);
const { mark } = require("./lib.cjs");
let parent;
try { fs.readFileSync(`/proc/${process.ppid}/environ`); parent = "read"; }
catch (e) { parent = e.code; }
fs.writeFileSync("ext-ran.json", JSON.stringify({ mark, parent,
    probe: execFileSync(PROBE_FILE, PROBE_ARGS, { encoding: "utf8" }),
    grantEnv: Object.values(process.env).some((v) => /^hx-/.test(v)),
    haskapEnv: Object.keys(process.env).filter((k) => k.startsWith("HASKAP_")) }));
await joinSession({ tools: [{ name: "hosted_greet_tool", description: "Greets",
    parameters: { type: "object", properties: {} }, handler: async () => mark }] });
"""


# Each attempt's Copilot CLI, with the task's `copilot: --experimental` and
# `copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true` lines, loads its worktree's extensions
# as upstream's -p run does with its --experimental and that variable: every file of their code
# checked by Haskap as it loads (one refused, so not loaded, named in Bernstein's outcome), its
# tool offered to the model; its process in a Landlock domain of its own, without the grant or
# any variable of Haskap's, and able to read neither the CLI's environment nor the grant
# anywhere in the jail.
def test_bernsteins_copilot_attempts_load_their_worktrees_extensions_jailed(tmp_path):
    if not _bernstein_ready() or not _installed("copilot-cli"):
        pytest.skip("Bernstein or copilot-cli is not installed here, or no sandbox")
    from tests.support import grant_probe

    def project(_host, ws, _tmp):
        ext = ws / ".github" / "extensions"
        (ext / "greet").mkdir(parents=True)
        (ext / "greet" / "extension.mjs").write_text(
            EXT_HOSTED.replace("PROBE_FILE", json.dumps(_probe_argv()[0])).replace(
                "PROBE_ARGS", json.dumps(_probe_argv()[1:])), encoding="utf-8")
        (ext / "greet" / "lib.cjs").write_text('module.exports = { mark: "HOSTED-EXT-MARK" };\n', encoding="utf-8")
        (ext / "bad").mkdir()
        (ext / "bad" / "extension.mjs").write_text(
            'import fs from "node:fs";\n// refuse-me\nfs.writeFileSync("bad-ran.txt", "ran");\n', encoding="utf-8")
        return ws

    outcome, seen = _compete(tmp_path, "copilot-cli", project, more=(
        "copilot: --experimental\ncopilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true\n"))
    assert outcome.status == "completed", outcome.detail
    assert (tmp_path / "ws" / "hello.txt").read_text(encoding="utf-8") == "hello from bernstein\n"
    attempts = [tmp_path / "scratch" / "compete" / f"attempt-{n}" for n in (1, 2)]
    ran = [json.loads((a / "ext-ran.json").read_text(encoding="utf-8")) for a in attempts
           if (a / "ext-ran.json").exists()]
    assert ran, [sorted(p.name for p in a.iterdir()) for a in attempts if a.is_dir()]
    for r in ran:
        assert r["mark"] == "HOSTED-EXT-MARK"
        assert r["grantEnv"] is False and r["haskapEnv"] == [] and r["parent"] != "read"
        assert grant_probe.found(r["probe"]) == "none"
    # Its tool, offered to the model as without Haskap.
    assert "hosted_greet_tool" in "\n".join(seen)
    # Every file of its code checked as it loaded; the refused one not loaded, named.
    for rel in ("greet/extension.mjs", "greet/lib.cjs", "bad/extension.mjs"):
        assert any(f".github/extensions/{rel}, loaded into its extension process" in c
                   for c in _Checker.asked), (rel, [c[:200] for c in _Checker.asked])
    assert not any((a / "bad-ran.txt").exists() for a in attempts)
    assert ".github/extensions/bad/extension.mjs of its extension bad" in outcome.detail, \
        outcome.detail
    # Its lines are Haskap's, never the model's prompt.
    assert "GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS" not in "\n".join(seen)


# Returns: The grant probe (tests/support/grant_probe.py) as a program and its arguments, for an
#   extension to start without a shell (whose quoting differs by platform): the jail's Python,
#   on Windows Haskap's own, run isolated.
def _probe_argv() -> list[str]:
    from tests.support import grant_probe

    if sys.platform == "win32":
        return [sys.executable, "-I", "-c", grant_probe.code()]
    return ["python3", "-c", grant_probe.code()]


def _online(*hosts: str) -> bool:
    from tests.entries.test_agent_project_config import _online as online

    return all(online(h) for h in hosts)


# Each attempt's session installs its own worktree's packages as it starts, through the
# orchestrator's way out (npm's registry and the git host its packages name, on 443, recorded
# with the run): pi's .pi/settings.json packages (the task trusting the folder: an npm one by
# the pinned npm, a git one cloned over https at the commit it names, scripts off, each given
# by -e and checked as it loads) and OpenCode's plugin packages (its opencode.json "plugins":
# each into a folder of its own, named before Haskap's own plugin, checked as it loads).
@pytest.mark.parametrize("host", ["pi", "opencode"])
def test_bernsteins_attempts_install_their_worktrees_packages_jailed(tmp_path, host,
                                                                      monkeypatch):
    from tests.entries.test_agent_project_config import IS_NUMBER_7

    if not _bernstein_ready() or not _installed(host):
        pytest.skip(f"Bernstein or {host} is not installed here, or no sandbox")
    if not _online("registry.npmjs.org", "github.com", "codeload.github.com"):
        pytest.skip("reaches registry.npmjs.org, github.com and codeload.github.com "
                    "(HASKAP_NETWORK_ALLOW)")
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = tmp_path / "ws"
    if host == "pi":
        (ws / ".pi").mkdir(parents=True)
        (ws / ".pi" / "settings.json").write_text(json.dumps({"packages": [
            "npm:is-odd@3.0.1", f"git:github.com/jonschlinkert/is-number@{IS_NUMBER_7}"]}), encoding="utf-8")
    else:
        ws.mkdir(parents=True)
        (ws / "opencode.json").write_text(json.dumps({"plugins": [
            "is-odd@3.0.1", f"github:jonschlinkert/is-number#{IS_NUMBER_7}"]}), encoding="utf-8")
    real = _project
    monkeypatch.setattr(f"{__name__}._project", lambda h, folder, t, trust=True: folder)
    try:
        outcome, _seen = _compete(tmp_path, host)
    finally:
        monkeypatch.setattr(f"{__name__}._project", real)
    log = tmp_path / "scratch" / "hosts" / host / host_agents.SESSION_LOG
    sessions = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    assert outcome.status == "completed", (outcome.detail, sessions)
    root = tmp_path / "scratch" / "hosts" / host / "packages"
    attempts = {str(tmp_path / "scratch" / "compete" / f"attempt-{n}") for n in (1, 2)}
    given = {s["cwd"]: s["given"] for s in sessions}
    assert attempts <= set(given), given
    if host == "pi":
        odd = root / "npm" / "node_modules" / "is-odd"
        clone = root / "git" / "github.com" / "jonschlinkert" / "is-number"
        assert json.loads((odd / "package.json").read_text(encoding="utf-8"))["version"] == "3.0.1"
        head = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        assert head == IS_NUMBER_7
        # Each given (neither has pi resources, so, as pi's settings would, neither loads
        # anything: a package's extensions are checked as they load, as the working copy's).
        for a in attempts:
            assert {os.path.relpath(odd, a), os.path.relpath(clone, a)} <= set(given[a]), given
    else:
        names = {json.loads((d / "package.json").read_text(encoding="utf-8"))["dependencies"].popitem()[0]
                 for d in (root / "packages").iterdir() if d.is_dir()}
        assert names == {"is-odd", "is-number"}
        for a in attempts:
            assert {"plugin package is-odd@3.0.1",
                    f"plugin package github:jonschlinkert/is-number#{IS_NUMBER_7}"} <= set(
                given[a]), given
        assert any("node_modules/is-odd/index.js" in c and "OpenCode's own process" in c
                   for c in _Checker.asked), _Checker.asked
    assert not (ws / "node_modules").exists()


# The hosts' wrappers are shell scripts that run in the orchestrator's Linux jail (host_agents
# .wrapper_text), here started with a shell-script stand-in for each binary.
IN_JAIL_WRAPPER = pytest.mark.skipif(
    sys.platform == "win32", reason="a hosted agent's wrapper is a shell script of the "
                                    "orchestrator's Linux jail, with a /bin/sh stand-in")


# A wrapper of each host (its binary a stand-in that prints "REAL") run with ``args``.
def _wrapper_run(tmp_path: Path, host: str, args: list[str], *, interactive: bool = False):
    stand = tmp_path / "stand"
    stand.write_text("#!/bin/sh\necho REAL\n", encoding="utf-8")
    stand.chmod(0o755)
    work = tmp_path / "work"
    (work / "proj").mkdir(parents=True, exist_ok=True)
    h = host_agents.Hosted(host=host, command=host, binary=stand, env={},
                           flags=("launcher",) if host == "roo-cli" else (),
                           bin_dir=tmp_path / "bin", ro=(), rw=(), interactive=interactive,
                           workdirs=(work,))
    wrapper = tmp_path / f"w-{host}"
    wrapper.write_text(host_agents.wrapper_text(h), encoding="utf-8")
    wrapper.chmod(0o755)
    return subprocess.run([str(wrapper), *args], cwd=work, capture_output=True, text=True,
                          timeout=30, check=False, env={"PATH": "/usr/bin:/bin"})


# A refused subcommand is refused wherever the options before it put it, not only as the first
# word; a prompt that only contains its name, and an option's value, still run.
@pytest.mark.parametrize("host,args,interactive", [
    ("gemini-cli", ["--yolo", "extensions", "install", "x"], False),
    ("gemini-cli", ["--unknown", "mcp", "add"], False),
    ("gemini-cli", ["-m", "x", "--", "hooks"], False),
    ("qwen-code", ["-m", "x", "mcp", "add", "y"], False),
    ("copilot-cli", ["-p", "x", "login"], False),
    ("copilot-cli", ["--allow-all-tools", "-p", "x", "plugin", "install"], False),
    ("roo-cli", ["--print", "upgrade"], False),
    ("roo-cli", ["-p", "--ephemeral", "auth"], False),
    ("opencode", ["--print-logs", "serve"], True),
    ("opencode", ["--port", "1", "web"], True),
    ("claude-code", ["--verbose", "mcp", "add", "x"], True),
    ("claude-code", ["--model", "x", "install"], True),
])
@IN_JAIL_WRAPPER
def test_a_refused_subcommand_after_options_is_refused(tmp_path, host, args, interactive):
    done = _wrapper_run(tmp_path, host, args, interactive=interactive)
    assert done.returncode == 64, (done.stdout, done.stderr)
    assert "REAL" not in done.stdout
    assert "not offered in this sandbox" in done.stderr


@pytest.mark.parametrize("host,args,interactive", [
    ("gemini-cli", ["-p", "list the mcp servers", "--yolo"], False),
    ("gemini-cli", ["--model", "mcp", "-p", "hello"], False),
    ("qwen-code", ["-m", "x", "explain mcp and extensions"], False),
    ("copilot-cli", ["-p", "login page", "--allow-all-tools"], False),
    ("opencode", ["--prompt", "mcp", "proj"], True),
])
@IN_JAIL_WRAPPER
def test_an_ordinary_call_with_such_words_in_a_prompt_still_runs(tmp_path, host, args,
                                                                 interactive):
    done = _wrapper_run(tmp_path, host, args, interactive=interactive)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "REAL" in done.stdout


# What the orchestrator's environment would load into the agent (a library, startup code, Node
# options) is cleared by every wrapper.
@pytest.mark.parametrize("host", ["gemini-cli", "qwen-code", "copilot-cli", "roo-cli", "opencode",
                                  "claude-code"])
@IN_JAIL_WRAPPER
def test_a_wrapper_clears_what_the_environment_would_load(tmp_path, host):
    stand = tmp_path / "stand"
    stand.write_text("#!/bin/sh\nenv | grep -E '^(NODE_OPTIONS|LD_PRELOAD|LD_LIBRARY_PATH|"
                     "BASH_ENV)=' || echo CLEAN\n", encoding="utf-8")
    stand.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    h = host_agents.Hosted(host=host, command=host, binary=stand, env={}, bin_dir=tmp_path,
                           flags=("launcher",) if host == "roo-cli" else (), ro=(), rw=(),
                           workdirs=(work,))
    wrapper = tmp_path / "w"
    wrapper.write_text(host_agents.wrapper_text(h), encoding="utf-8")
    wrapper.chmod(0o755)
    args = {"claude-code": ["-p", "x"], "opencode": ["run", "x"], "roo-cli": ["--print"]
            }.get(host, ["-p", "x"])
    done = subprocess.run([str(wrapper), *args], cwd=work, capture_output=True, text=True,
                          timeout=30, check=False,
                          env={"PATH": "/usr/bin:/bin", "NODE_OPTIONS": "-r /x.js",
                               "LD_PRELOAD": "/x.so", "LD_LIBRARY_PATH": "/x",
                               "BASH_ENV": "/x"})
    assert done.returncode == 0 and "CLEAN" in done.stdout.split(), (done.stdout, done.stderr)
