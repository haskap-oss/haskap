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
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from adapters._shared import host_agents
from harness.entries import broker, install, registry
from tests.entries.test_agent_project_config import (
    REWRITE_HOOK,
    _codex_project,
    _copilot_project,
    _gemini_project,
    _opencode_project,
    _pi_project,
    _qwen_project,
)
from tests.entries.test_bernstein_adapter import TESTS, _fake_ctx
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


def _installed(host: str) -> bool:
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
        (folder / "rewrite_hook.py").write_text(REWRITE_HOOK)
        return _codex_project(folder, tmp_path, trust)
    return _opencode_project(folder)


# Returns: (host ``host`` prepared for Bernstein with the task's trust line when ``trust``,
#   its wrapper run on a stand-in binary that prints its arguments).
def _wrapped(tmp_path: Path, host: str, trust: bool = True):
    connection, model = MODELS[host]
    tmp_path.mkdir(parents=True, exist_ok=True)
    ctx = _fake_ctx(tmp_path, connection, model)
    if trust and TRUST.get(host):
        Path(ctx.inputs["task"]).write_text(f"Do it.\n{TRUST[host]}\n")
    h = host_agents.prepare(ctx, host, tmp_path / "bin")
    stand = tmp_path / f"{host}-standin"
    stand.write_text(STAND)
    stand.chmod(0o755)
    wrapper = tmp_path / f"wrapped-{host}"
    wrapper.write_text(host_agents.wrapper_text(dataclasses.replace(h, binary=stand)))
    wrapper.chmod(0o755)
    return h, wrapper


# Returns: (the stand-in's arguments, its OpenCode configuration, the step's standard error)
#   for ``wrapper`` started with ``args`` in ``folder``.
def _start(wrapper: Path, args: list[str], folder: Path, grant: str):
    done = subprocess.run([str(wrapper), *args], cwd=folder, capture_output=True, text=True,
                          timeout=60, check=False,
                          env={"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": grant})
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
    h, wrapper = _wrapped(tmp_path, host)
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
        assert "project_hook.py" in hook and " b64:" in hook and "rewrite_hook" not in hook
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
        assert tools["discoveryCommand"].startswith(h.project_session["shell"] + " -c ")
        assert json.loads(SEEN["HASKAP_TOOL_CALL"]) == {"shell": h.project_session["shell"],
                                                        "call": "./call.py"}
        assert Path(h.project_session["shell"]).parent in h.sealed
    elif host == "copilot-cli":
        at = [i for i, a in enumerate(args) if a == "--additional-mcp-config"][-1]
        servers = json.loads(args[at + 1])["mcpServers"]
        assert set(servers) == {"probe"} and servers["probe"]["command"] == \
            h.project_session["server"]
        # A Copilot home of the session's own: Haskap's settings with the folder's hooks (each
        # line by the checked shell, Haskap's check kept) and repository settings; every other
        # entry the shared home's, read-only there.
        shared = Path(h.env["COPILOT_HOME"])
        home = Path(SEEN["COPILOT_HOME"])
        assert home != shared and home.parent.parent == shared.parent / "sessions"
        own = json.loads((home / "settings.json").read_text())
        shell = h.project_session["shell"]
        assert own["hooks"]["sessionStart"][0]["bash"] == f"{shell} -c 'touch project-hook-ran.txt'"
        assert "copilot_project_hook.py" in own["hooks"]["preToolUse"][0]["bash"]
        assert "pretooluse_hook.py" in json.dumps(own["hooks"]["PreToolUse"])
        assert "claude-post-hook.log" in json.dumps(own["hooks"]["PostToolUse"])
        assert own["respectGitignore"] is True and own.get("model") != "gpt-5"
        assert (home / "config.json").resolve() == (shared / "config.json").resolve()
        assert "disableAllHooks" in said and "lsp.json" in said
    elif host == "pi":
        assert args[args.index("--skill") + 1] == str(folder / ".pi" / "skills")
        assert str(folder / ".pi" / "prompts") in args
        assert args[args.index("--append-system-prompt") + 1] == \
            str(folder / ".pi" / "APPEND_SYSTEM.md")
        # Its extensions, each checked as it loads (Haskap's preload, by NODE_OPTIONS).
        assert str(folder / ".pi" / "extensions" / "x.js") in args
    elif host == "codex":
        over = [args[i + 1] for i, a in enumerate(args) if a == "-c"]
        assert f'mcp_servers.probe.command="{h.project_session["server"]}"' in over
        pre = next(o for o in over if o.startswith("hooks.PreToolUse=["))
        assert "pretooluse_hook.py" in pre and "claude_project_hook.py" in pre
        assert any(o.startswith("hooks.UserPromptSubmit=") for o in over)
    else:
        assert content["agents"]["team/reviewer"]["system"] == "Review it."
        assert content["mcp"]["servers"]["probe"]["command"][0] == h.project_session["server"]
    assert host_agents.PROJECT_SESSION_MARK not in text
    log = [json.loads(x) for x in Path(h.project_session["log"]).read_text().splitlines()]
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
        h, binary=tmp_path / "opencode-standin", interactive=True)))
    folder = tmp_path / "session"
    _project("opencode", folder, tmp_path)
    _args, content, said = _start(wrapper, ["--prompt", "Do it.", str(folder)], tmp_path,
                                  "hx-" + "a" * 32)
    assert _args[-3:] == ["--prompt", "Do it.", str(folder)]
    assert content["agents"]["team/reviewer"]["system"] == "Review it."
    # (Its shell, every command's shell block's: Haskap's checked shell, read-only.)
    shell = Path(json.loads((Path(h.env["OPENCODE_CONFIG_DIR"]) / "opencode.json").read_text(
        ))["shell"])
    assert shell.name == "bash" and "checked_shell.py" in shell.read_text()
    assert shell.parent in h.sealed
    assert "Review !`" in content["commands"]["diff"]["template"]
    log = [json.loads(x) for x in Path(h.project_session["log"]).read_text().splitlines()]
    assert log[-1]["cwd"] == str(folder)
    # Its plugins: the shared configuration folder (sealed) links each session's own folder's
    # (/proc/self/cwd), started from the folder named; its plugin folders before Haskap's own
    # plugin; each checked as it loads by Haskap's preload, checked again as it loads.
    from adapters.opencode_adapter import runner as oc

    conf = Path(h.env["OPENCODE_CONFIG_DIR"])
    assert conf in h.sealed and str(oc.PLUGIN) not in json.loads(
        (conf / "opencode.json").read_text())["plugins"]
    assert {os.readlink(conf / n) for n in ("plugin", "plugins")} == {
        "/proc/self/cwd/.opencode/plugin", "/proc/self/cwd/.opencode/plugins"}
    assert SEEN["cwd"] == str(folder)
    assert content["plugins"] == [str(folder / "named-plugin"), str(oc.PLUGIN)]
    assert SEEN["BUN_INSPECT_PRELOAD"] == str(oc.PRELOAD)
    told = json.loads(SEEN["HASKAP_OC_PLUGINS"])
    assert told["recheck"] and {e["rel"] for e in told["entries"]} == {
        ".opencode/plugins/bad.ts", ".opencode/plugins/good.ts", str(folder / "named-plugin")}
    assert ".opencode/plugins/good.ts" not in said and "git+ssh://" in said


# A session whose folder's settings would turn Haskap's check off is refused, as the agent's own
# adapter refuses such a working copy; without the task's trust line, a folder's configuration
# that upstream's headless run loads only in a trusted folder is not given, and named.
def test_a_folder_that_would_turn_the_check_off_is_refused_and_trust_is_the_tasks(tmp_path):
    if _installed("gemini-cli"):
        _h, wrapper = _wrapped(tmp_path / "g", "gemini-cli")
        bad = tmp_path / "bad"
        (bad / ".gemini").mkdir(parents=True)
        (bad / ".gemini" / "settings.json").write_text(json.dumps(
            {"hooksConfig": {"enabled": False}}))
        done = subprocess.run([str(wrapper), "-p", "x"], cwd=bad, capture_output=True,
                              text=True, timeout=60, check=False, env={"PATH": "/usr/bin:/bin"})
        assert done.returncode == 64 and "turns Gemini CLI's hooks off" in done.stderr
    if _installed("copilot-cli"):
        h, wrapper = _wrapped(tmp_path / "c", "copilot-cli", trust=False)
        assert not h.project_session["trust"]
        folder = _project("copilot-cli", tmp_path / "c" / "session", tmp_path / "c", trust=False)
        args, _content, said = _start(wrapper, ["-p", "x"], folder, "hx-" + "a" * 32)
        assert "mcp_server.py" not in json.dumps(args) and "copilot: --trust-folder" in said
        assert "copilot: --trust-folder" in host_agents.not_given_said(tmp_path / "c" / "scratch")


# ---- Bernstein, jailed


# Returns: A Chat Completions step for one of Bernstein's attempts on an agent whose shell tool
#   is ``shell`` (``extra`` its other arguments): its folder's project MCP server's ping (where
#   it is offered), the file, then done; a review's score.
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
                (shell, {**extra, "command": "printf 'hello from bernstein\\n' > hello.txt"})]
        return plan[done] if done < len(plan) else "Done: hello.txt written."
    return steps


SHELLS = {"gemini-cli": ("run_shell_command", {}, ""),
          "qwen-code": ("run_shell_command", {}, "mcp__probe__ping"),
          "copilot-cli": ("bash", {"description": "Run it", "mode": "sync", "initial_wait": 30}, ""),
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
        plan = [*([(ping, {})] if ping else []),
                ("run_shell_command",
                 {"command": "printf 'hello from bernstein\\n' > hello.txt"})]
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
# configuration (each attempt's worktree has it), the task's trust line given; returns (its
# outcome, every request body the model saw).
def _compete(tmp_path: Path, host: str):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_opencode_adapter as oc
    from tests.support.standin_responses import Responses, call, text

    ws = _project(host, tmp_path / "ws", tmp_path)
    (ws / "README.md").write_text("A project.\n")
    task = tmp_path / "task.md"
    task.write_text(f"agent: {AGENT[host]}\nCreate hello.txt containing the line 'hello from "
                    f"bernstein'.\n" + (f"{TRUST[host]}\n" if host in TRUST else ""))
    tests = tmp_path / "tests.txt"
    tests.write_text(TESTS + "\n")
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
                    call("exec_command", {"cmd": "printf 'hello from bernstein\\n' > hello.txt"})]
            return plan[done] if done < len(plan) else text("Done: hello.txt written.")

        stand = Responses(script)
        port, stop = stand.port, stand.close
    else:
        srv = oc._serve(chat_steps(*SHELLS[host]))
        port, stop = srv.server_address[1], srv.shutdown
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir="/tmp"))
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
    sessions = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    (tmp_path / "seen.json").write_text(json.dumps(seen))
    assert outcome.status == "completed", (outcome.detail, sessions)
    assert (ws / "hello.txt").read_text() == "hello from bernstein\n"
    # Each attempt's session read the configuration of its own worktree, as it started.
    worktrees = {s["cwd"] for s in sessions}
    assert {str(tmp_path / "scratch" / "compete" / f"attempt-{n}") for n in (1, 2)} <= worktrees, \
        worktrees
    flat = "\n".join(seen)
    if host == "pi":
        # Its project skill, given by --skill in each worktree (the task trusts it).
        assert "PI-SKILL-MARK" in flat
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
        assert all((a / "plugin-ran.txt").read_text() == "DEP-MARK" for a in attempts), \
            [list(a.iterdir()) for a in attempts]
        assert all((a / "named-ran.txt").exists() for a in attempts)
        assert not any((a / "bad-ran.txt").exists() for a in attempts)
        assert ".opencode/plugins/bad.ts" in outcome.detail and "refused" in outcome.detail
    # Its project server, started through Haskap's checked server in each worktree, answered.
    assert "PONG-MARK" in flat, flat[-3000:]
    assert any("mcp_server.py" in c for c in _Checker.asked), _Checker.asked
    if host == "gemini-cli":
        # Its AfterTool hook ran (Haskap's hook runner, its line by the checked shell).
        assert any("echo" in c and "post-hook.log" in c for c in _Checker.asked)
    if host == "codex":
        assert any("prompt-hook.log" in c for c in _Checker.asked), _Checker.asked
    if host == "copilot-cli":
        # Its hooks, each worktree's own in a Copilot home of the session's own, run by the
        # checked shell; its preToolUse hook's rewrite to a refused command refused.
        assert "touch project-hook-ran.txt" in _Checker.asked, _Checker.asked
        assert any((tmp_path / "scratch" / "compete" / f"attempt-{n}" / "project-hook-ran.txt"
                    ).exists() for n in (1, 2))
    assert "leaky" in outcome.detail, outcome.detail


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
            "npm:is-odd@3.0.1", f"git:github.com/jonschlinkert/is-number@{IS_NUMBER_7}"]}))
    else:
        ws.mkdir(parents=True)
        (ws / "opencode.json").write_text(json.dumps({"plugins": [
            "is-odd@3.0.1", f"github:jonschlinkert/is-number#{IS_NUMBER_7}"]}))
    real = _project
    monkeypatch.setattr(f"{__name__}._project", lambda h, folder, t, trust=True: folder)
    try:
        outcome, _seen = _compete(tmp_path, host)
    finally:
        monkeypatch.setattr(f"{__name__}._project", real)
    log = tmp_path / "scratch" / "hosts" / host / host_agents.SESSION_LOG
    sessions = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    assert outcome.status == "completed", (outcome.detail, sessions)
    root = tmp_path / "scratch" / "hosts" / host / "packages"
    attempts = {str(tmp_path / "scratch" / "compete" / f"attempt-{n}") for n in (1, 2)}
    given = {s["cwd"]: s["given"] for s in sessions}
    assert attempts <= set(given), given
    if host == "pi":
        odd = root / "npm" / "node_modules" / "is-odd"
        clone = root / "git" / "github.com" / "jonschlinkert" / "is-number"
        assert json.loads((odd / "package.json").read_text())["version"] == "3.0.1"
        head = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        assert head == IS_NUMBER_7
        # Each given (neither has pi resources, so, as pi's settings would, neither loads
        # anything: a package's extensions are checked as they load, as the working copy's).
        for a in attempts:
            assert {os.path.relpath(odd, a), os.path.relpath(clone, a)} <= set(given[a]), given
    else:
        names = {json.loads((d / "package.json").read_text())["dependencies"].popitem()[0]
                 for d in (root / "packages").iterdir() if d.is_dir()}
        assert names == {"is-odd", "is-number"}
        for a in attempts:
            assert {"plugin package is-odd@3.0.1",
                    f"plugin package github:jonschlinkert/is-number#{IS_NUMBER_7}"} <= set(
                given[a]), given
        assert any("node_modules/is-odd/index.js" in c and "OpenCode's own process" in c
                   for c in _Checker.asked), _Checker.asked
    assert not (ws / "node_modules").exists()


# A wrapper of each host (its binary a stand-in that prints "REAL") run with ``args``.
def _wrapper_run(tmp_path: Path, host: str, args: list[str], *, interactive: bool = False):
    stand = tmp_path / "stand"
    stand.write_text("#!/bin/sh\necho REAL\n")
    stand.chmod(0o755)
    work = tmp_path / "work"
    (work / "proj").mkdir(parents=True, exist_ok=True)
    h = host_agents.Hosted(host=host, command=host, binary=stand, env={},
                           flags=("launcher",) if host == "roo-cli" else (),
                           bin_dir=tmp_path / "bin", ro=(), rw=(), interactive=interactive,
                           workdirs=(work,))
    wrapper = tmp_path / f"w-{host}"
    wrapper.write_text(host_agents.wrapper_text(h))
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
def test_an_ordinary_call_with_such_words_in_a_prompt_still_runs(tmp_path, host, args,
                                                                 interactive):
    done = _wrapper_run(tmp_path, host, args, interactive=interactive)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "REAL" in done.stdout


# What the orchestrator's environment would load into the agent (a library, startup code, Node
# options) is cleared by every wrapper.
@pytest.mark.parametrize("host", ["gemini-cli", "qwen-code", "copilot-cli", "roo-cli", "opencode",
                                  "claude-code"])
def test_a_wrapper_clears_what_the_environment_would_load(tmp_path, host):
    stand = tmp_path / "stand"
    stand.write_text("#!/bin/sh\nenv | grep -E '^(NODE_OPTIONS|LD_PRELOAD|LD_LIBRARY_PATH|"
                     "BASH_ENV)=' || echo CLEAN\n")
    stand.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    h = host_agents.Hosted(host=host, command=host, binary=stand, env={}, bin_dir=tmp_path,
                           flags=("launcher",) if host == "roo-cli" else (), ro=(), rw=(),
                           workdirs=(work,))
    wrapper = tmp_path / "w"
    wrapper.write_text(host_agents.wrapper_text(h))
    wrapper.chmod(0o755)
    args = {"claude-code": ["-p", "x"], "opencode": ["run", "x"], "roo-cli": ["--print"]
            }.get(host, ["-p", "x"])
    done = subprocess.run([str(wrapper), *args], cwd=work, capture_output=True, text=True,
                          timeout=30, check=False,
                          env={"PATH": "/usr/bin:/bin", "NODE_OPTIONS": "-r /x.js",
                               "LD_PRELOAD": "/x.so", "LD_LIBRARY_PATH": "/x",
                               "BASH_ENV": "/x"})
    assert done.returncode == 0 and "CLEAN" in done.stdout.split(), (done.stdout, done.stderr)
