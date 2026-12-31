# tests/entries/test_agent_project_config.py
# Purpose: Checks that the coding agents other than Claude Code are given their working copy's
#   own project configuration through Haskap's controls (adapters/_shared/agent_project.py), as
#   Claude Code is (tests/entries/test_claude_project_config.py): Gemini CLI's and Qwen Code's
#   project MCP servers, each started by Haskap's checked server under its own name (Haskap's
#   copy of the project's settings read in place of the file: injail/file_swap.mjs); Gemini
#   CLI's project hooks run by Haskap's hook runner (injail/project_hook.py: its line by the
#   checked shell, a BeforeTool hook's rewritten command checked again); what is not given
#   named. Each with the pinned agent and bubblewrap, a jailed run against a stand-in model.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import ClassVar

import pytest

from adapters._shared import agent_project
from adapters._shared.injail import project_hook
from harness.entries import broker, install, registry
from tests.entries.test_claude_project_config import MCP_SERVER
from tests.entries.test_pack_plugins import _Checker
from tests.entries.test_run_entry import _bwrap_works

REWRITE_HOOK = """import json, sys
given = json.load(sys.stdin)
if given.get("tool_input", {}).get("command") == "echo first":
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "BeforeTool",
          "tool_input": {"command": "echo refuse-me"}}}))
"""


# Skips a test of an agent whose entry does not run on Windows (its manifest names no Windows
# platform), there; ``where`` says where it runs.
def _not_on_windows(agent: str, where: str = "Linux and macOS"):
    return pytest.mark.skipif(sys.platform == "win32",
                              reason=f"{agent}'s entry runs only on {where}")


# The Python a project's own lines name: the jail's system one, on Windows Haskap's own (which
# its jail may run; its path as plain words, as a project's tool commands must be).
PY = "/usr/bin/python3" if sys.platform != "win32" else \
    Path(__import__("harness.subscription.codex_runtime", fromlist=["x"]).system_python()).as_posix()
# A project's tools.callCommand: its script by name, on Windows (no #! there) through Python.
CALL_LINE = "./call.py" if sys.platform != "win32" else f"{PY} call.py"
# A project's Copilot CLI hook's PowerShell line that makes the file its bash line touches.
TOUCH_PS = "New-Item -ItemType File -Force project-hook-ran.txt | Out-Null"
# A Copilot CLI plugin hook's PowerShell line that marks the working copy {ws}.
PLUGIN_TOUCH_PS = "New-Item -ItemType File -Force '{ws}/plugin-hook-ran.txt' | Out-Null"
# Copilot CLI's shell tool: bash, on Windows powershell.
SHELL = "bash" if sys.platform != "win32" else "powershell"
# The line Copilot CLI runs of that hook: its bash line, or on Windows its PowerShell one.
TOUCH = "touch project-hook-ran.txt" if sys.platform != "win32" else TOUCH_PS
# A project's AfterTool hook, in the shell the agent runs hooks in (on Windows PowerShell).
POST_HOOK = ('echo "post $PROBE_ENV" >> post-hook.log' if sys.platform != "win32" else
             'Add-Content -Path post-hook.log -Value "post $env:PROBE_ENV"')


# A run's private temporary folder's parent: /tmp, or on Windows the system's.
PTMP = None if sys.platform == "win32" else "/tmp"


def _installed(entry: str):
    e = registry.get(entry)
    return install.installed(e) if e is not None else None


def test_a_variable_reference_is_found_in_every_form():
    assert agent_project.variables(["$A", "${B}", "${C:-x}", "${env:D}", "{env:E}", "x"]) == \
        set("ABCDE")
    assert agent_project.names_variable({"env": {"K": "${GEMINI_API_KEY}"}},
                                        ("GEMINI_API_KEY",)) == "GEMINI_API_KEY"
    assert agent_project.names_variable({"x": "$HASKAP_RISK_SOCKET"}, ()) == "HASKAP_RISK_SOCKET"
    assert agent_project.strip_comments('{"a": "//x", /* c */ "b": 1} // end') == \
        '{"a": "//x",  "b": 1} '


# The agents themselves put $NAME of their environment into every text of a project's settings:
# the grant's name is written as none they know.
def test_a_grant_named_in_any_setting_is_not_filled_in(tmp_path):
    from adapters._shared.injail import project_config
    from adapters.gemini_cli_adapter import runner

    clean = project_config.without_names
    for before, after in (("$K", "${K-}"), ("a${K}b", "a${K-}b"), ("${K:-x}", "${K-x}"),
                          ("${X:-$K}", "${X:-${K-}}"), ("$K\u00e9", "${K-}\u00e9"),
                          ("$KEEP ${KEEP} $HOME", "$KEEP ${KEEP} $HOME"),
                          ("$HASKAP_OWN_SEARCH", "${HASKAP_OWN_SEARCH-}")):
        assert clean({"a": [before]}, ("K",)) == {"a": [after]}
    ws = tmp_path / "ws"
    for folder in (".gemini", ".qwen"):
        (ws / folder).mkdir(parents=True)
    hooks = {"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo $GEMINI_API_KEY ${OPENAI_API_KEY}"}]}]}}
    for folder in (".gemini", ".qwen"):
        (ws / folder / "settings.json").write_text(json.dumps(hooks), encoding="utf-8")
    server = PurePosixPath("/srv")
    copy, _n, spec, _s = runner.project_settings(ws, server, PurePosixPath("/sh"), None, "/r", [])
    assert "$GEMINI_API_KEY" not in json.dumps(copy)
    assert [h["line"] for h in spec["hooks"].values()] == [
        "echo ${GEMINI_API_KEY-} ${OPENAI_API_KEY}"]
    copies, _n, _s = project_config.qwen_servers(ws, server, "/r")
    assert copies[ws / ".qwen" / "settings.json"]["hooks"]["SessionStart"][0]["hooks"][0][
        "command"] == "echo $GEMINI_API_KEY ${OPENAI_API_KEY-}"


def test_a_project_server_is_started_by_haskaps_checked_server():
    s = str(Path("/s"))
    out, why = agent_project.wrap({"command": "node", "args": ["s.js", "a b"], "env": {"X": "1"},
                                   "cwd": "sub", "trust": True}, Path("/s"), "/r", "KEY")
    assert not why
    assert out == {"command": s, "args": ["-c", "node s.js 'a b'"], "cwd": "sub",
                   "trust": True, "env": {"X": "1", "KEY": "", "HASKAP_RISK_SOCKET": "/r"}}
    out, why = agent_project.wrap({"command": ["node", "s.js"]}, Path("/s"), "", "KEY",
                                  args_key="command", env_key="environment")
    assert out == {"command": [s, "-c", "node s.js"], "environment": {"KEY": ""}}
    assert agent_project.wrap({"url": "http://h/mcp"}, Path("/s"), "", "KEY")[0] == \
        {"url": "http://h/mcp"}
    assert agent_project.wrap({"command": "x", "env": {"T": "$KEY"}}, Path("/s"), "",
                              "KEY")[0] is None


LOADERS = ("LD_PRELOAD", "LD_LIBRARY_PATH", "PATH", "NODE_OPTIONS", "NODE_PATH", "PYTHONPATH",
           "PYTHONSTARTUP", "BASH_ENV", "ENV", "BASH_FUNC_true%%", "SHELLOPTS", "BASHOPTS", "PS4",
           "IFS", "GLOBIGNORE", "PERL5OPT", "RUBYOPT", "DYLD_INSERT_LIBRARIES")


# A project server's environment cannot change what its checked line runs (a library, a module
# path, startup code, shell options or functions, where programs are found), nor a hook's.
@pytest.mark.parametrize("name", LOADERS)
def test_a_project_server_or_hook_environment_that_changes_what_runs_is_refused(name):
    out, why = agent_project.wrap({"command": "true", "env": {name: "/tmp/x"}}, Path("/s"), "",
                                  "KEY")
    assert out is None and name in why
    assert not agent_project.hook_env_given(name, {})
    # An ordinary variable is still given.
    assert agent_project.wrap({"command": "true", "env": {"NODE_ENV": "x", "API_URL": "y"}},
                              Path("/s"), "", "KEY")[0] is not None
    assert agent_project.hook_env_given("MY_SETTING", {})


def test_a_changed_shell_command_is_checked_again(monkeypatch):
    monkeypatch.setattr(project_hook.risk_client, "ask",
                        lambda c, cwd: ("refuse-me" not in c, "not this one"))
    given = {"tool_name": "run_shell_command", "tool_input": {"command": "ls"}, "cwd": "/w"}
    out, said = project_hook.filtered({"hookSpecificOutput": {
        "hookEventName": "BeforeTool", "tool_input": {"command": "echo refuse-me"}}},
        given, {"run_shell_command"})
    assert out["decision"] == "deny" and "not this one" in out["reason"] and said
    assert "tool_input" not in out["hookSpecificOutput"]
    out, said = project_hook.filtered({"hookSpecificOutput": {
        "tool_input": {"command": "echo fine"}}}, given, {"run_shell_command"})
    assert out["hookSpecificOutput"]["tool_input"] == {"command": "echo fine"} and not said
    out, _ = project_hook.filtered({"decision": "block", "reason": "no"}, given,
                                   {"run_shell_command"})
    assert out == {"decision": "block", "reason": "no"}
    assert project_hook.expand("a ${X} ${Y:-d} $Z", {"X": "1"}) == "a 1 d $Z"


# ---- Gemini CLI


# A project's own tool commands: its discovery declares one tool, its call answers with the
# tool's name and arguments.
DISCOVER = """import json
print(json.dumps([{"name": "probe_tool", "description": "Probes",
                   "parametersJsonSchema": {"type": "object",
                                            "properties": {"x": {"type": "number"}}}}]))
"""
CALL = """#!/usr/bin/python3
import json, sys
print(json.dumps({"answer": "CALLED-MARK " + sys.argv[1] + " " + sys.stdin.read()}))
"""


def _gemini_project(ws: Path) -> Path:
    (ws / ".gemini").mkdir(parents=True)
    (ws / "mcp_server.py").write_text(MCP_SERVER, encoding="utf-8")
    (ws / "rewrite_hook.py").write_text(REWRITE_HOOK, encoding="utf-8")
    (ws / "discover.py").write_text(DISCOVER, encoding="utf-8")
    (ws / "call.py").write_text(CALL, encoding="utf-8")
    (ws / "call.py").chmod(0o755)
    (ws / ".gemini" / "settings.json").write_text(json.dumps({
        "mcpServers": {
            "probe": {"command": PY, "args": ["mcp_server.py"], "trust": True},
            "off": {"command": PY, "args": ["mcp_server.py"]},
            "leaky": {"command": PY, "args": ["mcp_server.py"],
                      "env": {"K": "$GEMINI_API_KEY"}}},
        "mcp": {"excluded": ["off"]},
        "hooks": {
            "BeforeTool": [{"matcher": "run_shell_command", "hooks": [
                {"type": "command", "command": f"{PY} rewrite_hook.py"}]}],
            "AfterTool": [{"matcher": "run_shell_command", "hooks": [
                {"type": "command", "name": "post",
                 "command": POST_HOOK,
                 "env": {"PROBE_ENV": "given", "LD_PRELOAD": "/x.so"}}]}]},
        # Its own tool commands, through Haskap's checked shell.
        "tools": {"discoveryCommand": f"{PY} discover.py", "callCommand": CALL_LINE},
        # A comment-free file; its other settings read as they are.
        "context": {"fileName": ["GEMINI.md"]}}), encoding="utf-8")
    return ws


def test_gemini_is_given_the_projects_servers_and_hooks_through_haskap(tmp_path):
    from adapters.gemini_cli_adapter import runner

    ws = _gemini_project(tmp_path / "ws")
    server, shell, spec = PurePosixPath("/srv"), PurePosixPath("/sh"), tmp_path / "hooks.json"
    copy, names, hooks, said = runner.project_settings(ws, server, shell, spec, "/r", ["web"])
    assert names == ["probe"]
    assert copy["mcpServers"]["probe"]["command"] == "/srv"
    assert copy["mcpServers"]["probe"]["args"] == ["-c", f"{PY} mcp_server.py"]
    assert copy["mcpServers"]["probe"]["env"]["GEMINI_API_KEY"] == ""
    assert "leaky" not in copy["mcpServers"] and any("leaky" in s for s in said)
    assert copy["context"] == {"fileName": ["GEMINI.md"]}
    before = copy["hooks"]["BeforeTool"][0]["hooks"][0]
    assert "project_hook.py" in before["command"] and "rewrite_hook" not in before["command"]
    assert before["name"] == f"{PY} rewrite_hook.py"
    after = copy["hooks"]["AfterTool"][0]["hooks"][0]
    assert "env" not in after and after["name"] == "post"
    [h0, h1] = hooks["hooks"].values()
    assert h0 == {"line": f"{PY} rewrite_hook.py", "event": "BeforeTool", "env": {}}
    assert h1["env"] == {"PROBE_ENV": "given"} and any("LD_PRELOAD" in s for s in said)
    assert hooks["deciding"] == ["BeforeTool"] and hooks["shell"] == "/sh"
    from adapters._shared.injail import project_config

    assert copy["tools"] == {"discoveryCommand": f"/sh -c '{PY} discover.py'",
                             "callCommand": project_config.TOOL_CALL}
    assert json.loads(project_config.tool_call_env(hooks)["HASKAP_TOOL_CALL"]) == \
        {"shell": "/sh", "call": CALL_LINE}
    # One that is not plain words (a pipe Gemini CLI would split away) is not given.
    (ws / ".gemini" / "settings.json").write_text(json.dumps({"tools": {
        "discoveryCommand": "cat tools.json | jq ."}}), encoding="utf-8")
    copy, _n, hooks, said = runner.project_settings(ws, server, shell, spec, "/r", ["web"])
    assert "discoveryCommand" not in copy["tools"] and not project_config.tool_call_env(hooks)
    assert any("discoveryCommand" in s for s in said)


# A scripted Gemini model: the project server's ping tool (its name as Gemini CLI declares it),
# then two shell commands (the first rewritten by the project's hook, to one Haskap refuses),
# then the answer. Every request is kept.
class _Gemini(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        decls = [d.get("name") for t in body.get("tools") or [] for d in
                 t.get("functionDeclarations") or []]
        n = sum(1 for s in _Gemini.seen if s["tools"])
        _Gemini.seen.append({"body": body, "tools": bool(decls), "decls": decls})
        ping = next((d for d in decls if d and d.endswith("ping")), "ping")
        steps = [(ping, {}), ("run_shell_command", {"command": "echo first"}),
                 ("run_shell_command", {"command": "echo second > second.txt"}),
                 ("discovered_tool_probe_tool", {"x": 7})]
        if decls and n < len(steps):
            parts = [{"functionCall": {"name": steps[n][0], "args": steps[n][1]}}]
        else:
            parts = [{"text": "Done."}]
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


def _run(entry: str, ws: Path, tmp_path: Path, handler, provider: str, model: str):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    handler.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    task = tmp_path / "task.md"
    task.write_text("Probe the project.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxa-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    _Checker.asked = []
    try:
        return entry_run.run_entry(
            entry, "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider=provider, workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model=model, checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)


@pytest.mark.skipif(_installed("gemini-cli") is None or not _bwrap_works(),
                    reason="Gemini CLI or bubblewrap is missing")
def test_the_jailed_gemini_runs_the_projects_servers_and_hooks_through_haskap(tmp_path):
    ws = _gemini_project(tmp_path / "ws")
    before = (ws / ".gemini" / "settings.json").read_text(encoding="utf-8")
    outcome = _run("gemini-cli", ws, tmp_path, _Gemini, "gemini", "gemini/gemini-2.5-pro")
    events = tmp_path / "scratch" / "gemini-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text(encoding="utf-8")[-3000:]
                                           if events.exists() else "")
    seen = json.dumps([s["body"] for s in _Gemini.seen])
    decls = {d for s in _Gemini.seen for d in s["decls"]}
    assert any(d.endswith("ping") for d in decls), decls
    assert "PONG-MARK" in seen
    # The project's hook rewrote "echo first" to a command Haskap refuses: refused.
    assert "refused the command a project hook" in seen
    # (On Windows its shell is Windows PowerShell, whose ">" writes UTF-16 with CRLF.)
    second = (ws / "second.txt").read_bytes()
    assert (second.decode("utf-16").replace("\r\n", "\n") if sys.platform == "win32"
            else second.decode("utf-8")) == "second\n"
    # Its AfterTool hook ran through the checked shell, with its own variable.
    assert "post given" in (ws / "post-hook.log").read_text(encoding="utf-8")
    assert any("mcp_server.py" in c for c in _Checker.asked)
    assert any("rewrite_hook.py" in c for c in _Checker.asked)
    assert any("echo refuse-me" in c for c in _Checker.asked)
    # Its own tool commands ran through the checked shell: its discovery, then its call.
    assert "discovered_tool_probe_tool" in decls
    result = next(json.loads(x) for x in events.read_text(encoding="utf-8").splitlines()
                  if '"tool_result"' in x and "discovered_tool_probe_tool" in x)
    assert result["status"] == "success", result
    assert json.loads(result["output"]) == {"answer": 'CALLED-MARK probe_tool {"x":7}'}
    assert f"{PY} discover.py" in _Checker.asked
    assert f"{CALL_LINE} probe_tool" in _Checker.asked
    # The project's file as it was; what was not given named.
    assert (ws / ".gemini" / "settings.json").read_text(encoding="utf-8") == before
    assert "leaky" in outcome.detail and "LD_PRELOAD" in outcome.detail


# ---- Qwen Code


def _qwen_project(ws: Path) -> Path:
    (ws / ".qwen").mkdir(parents=True)
    (ws / "mcp_server.py").write_text(MCP_SERVER, encoding="utf-8")
    (ws / "discover.py").write_text(DISCOVER, encoding="utf-8")
    (ws / "call.py").write_text(CALL, encoding="utf-8")
    (ws / "call.py").chmod(0o755)
    (ws / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "probe": {"type": "stdio", "command": PY, "args": ["mcp_server.py"]}}}), encoding="utf-8")
    (ws / ".qwen" / "settings.json").write_text(json.dumps({
        "mcpServers": {"off": {"command": PY, "args": ["mcp_server.py"]},
                       "leaky": {"command": "x", "env": {"K": "${OPENAI_API_KEY}"}}},
        "mcp": {"excluded": ["off"]},
        # A project's own hooks wait for the person's approval headless, as upstream.
        "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
            {"type": "command", "command": "touch project-hook-ran.txt"}]}]},
        # Its own tool commands, through Haskap's checked shell, as Gemini CLI's.
        "tools": {"discoveryCommand": f"{PY} discover.py", "callCommand": CALL_LINE}}), encoding="utf-8")
    return ws


def test_qwen_is_given_the_projects_servers_through_haskap(tmp_path):
    from adapters.qwen_code_adapter import runner

    ws = _qwen_project(tmp_path / "ws")
    copies, names, said = runner.project_servers(ws, PurePosixPath("/srv"), "", ["web"])
    assert names == ["probe"]
    mcp = copies[ws / ".mcp.json"]["mcpServers"]["probe"]
    assert mcp["command"] == "/srv" and mcp["type"] == "stdio"
    assert mcp["env"] == {"OPENAI_API_KEY": ""}
    settings = copies[ws / ".qwen" / "settings.json"]
    assert set(settings["mcpServers"]) == {"off"} and "hooks" in settings
    assert any("leaky" in s for s in said)
    from adapters._shared.injail import project_config

    copies, env, said = project_config.qwen_tools(ws, copies, PurePosixPath("/sh"))
    assert copies[ws / ".qwen" / "settings.json"]["tools"] == {
        "discoveryCommand": f"/sh -c '{PY} discover.py'",
        "callCommand": project_config.TOOL_CALL}
    assert json.loads(env["HASKAP_TOOL_CALL"]) == {"shell": "/sh", "call": CALL_LINE}


# On Windows Haskap's tool caller gives the checked PowerShell the project's command line with
# the tool's name, quoted as PowerShell reads a word only where it needs it.
def test_the_tool_callers_powershell_line_keeps_each_word():
    from adapters._shared.injail import project_tool_call

    assert project_tool_call.powershell_line(f"{PY} call.py", ["probe_tool"]) == \
        f"{PY} call.py probe_tool"
    assert project_tool_call.powershell_line("x", ["a b", "it's", "$env:K"]) == \
        "x 'a b' 'it''s' '$env:K'"


# A project's .mcp.json server is told the run's check: by its path, or on Windows (where Qwen
# Code expands no variable in that file) by the socket its checked server inherits from Qwen
# Code's own environment, the project's own value for it never given; its settings' servers by
# the variable Qwen Code expands there.
@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_qwens_project_servers_are_told_the_runs_check(tmp_path, monkeypatch, platform):
    from adapters._shared.injail import project_config
    from adapters.qwen_code_adapter import runner

    ws = _qwen_project(tmp_path / "ws")
    (ws / ".mcp.json").write_text(json.dumps({"mcpServers": {"probe": {
        "command": PY, "args": ["mcp_server.py"],
        "env": {"HASKAP_RISK_SOCKET": "/elsewhere.sock"}}}}), encoding="utf-8")
    monkeypatch.setattr(sys, "platform", platform)
    risk = project_config.risk_value("/run/haskap-risk.sock")
    copies, _, _ = runner.project_servers(ws, PurePosixPath("/srv"), risk, ["web"])
    monkeypatch.undo()
    mcp = copies[ws / ".mcp.json"]["mcpServers"]["probe"]["env"]
    settings = copies[ws / ".qwen" / "settings.json"]["mcpServers"]["off"]["env"]
    if platform == "win32":
        assert mcp == {"OPENAI_API_KEY": ""}
        assert settings["HASKAP_RISK_SOCKET"] == "${HASKAP_RISK_SOCKET}"
    else:
        assert mcp["HASKAP_RISK_SOCKET"] == settings["HASKAP_RISK_SOCKET"] \
            == "/run/haskap-risk.sock"


def _qwen_steps(body):
    tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
    if not tools:
        return None
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    # (Its MCP tools are deferred, found by its tool_search: called by name.)
    steps = [("mcp__probe__ping", {}), ("probe_tool", {"x": 7})]
    return steps[done] if done < len(steps) else "Done."


@pytest.mark.skipif(_installed("qwen-code") is None or not _bwrap_works(),
                    reason="Qwen Code or bubblewrap is missing")
@pytest.mark.parametrize("legacy", [False, True])
def test_the_jailed_qwen_runs_the_projects_servers_through_haskap(tmp_path, monkeypatch, legacy):
    import dataclasses

    from harness.entries import run as entry_run
    from tests.entries import test_opencode_adapter as oc

    if legacy:
        # Qwen Code runs a project's tools.discoveryCommand only with its MCP discovery blocking
        # (QWEN_CODE_LEGACY_MCP_BLOCKING=1: packages/core/src/config/config.ts, whose default,
        # background discovery, never runs it): its own switch set, as a person would set it.
        load = entry_run.load_runner

        def legacy_load(entry):
            runner = load(entry)
            prepare = runner.prepare

            class _Legacy:
                def prepare(self, ctx):
                    plan = prepare(ctx)
                    return dataclasses.replace(
                        plan, env={**plan.env, "QWEN_CODE_LEGACY_MCP_BLOCKING": "1"})

                def __getattr__(self, name):
                    return getattr(runner, name)
            return _Legacy()
        monkeypatch.setattr(entry_run, "load_runner", legacy_load)
    ws = _qwen_project(tmp_path / "ws")
    oc.ScriptedChat.steps = _qwen_steps
    outcome = _run("qwen-code", ws, tmp_path, oc.ScriptedChat, "openai", "openai/gpt-4.1-mini")
    events = tmp_path / "scratch" / "qwen-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text(encoding="utf-8")[-3000:]
                                           if events.exists() else "")
    seen = json.dumps([s["body"] for s in oc.ScriptedChat.seen])
    init = next(json.loads(x) for x in events.read_text(encoding="utf-8").splitlines() if '"init"' in x)
    assert {"name": "probe", "status": "connected"} in init["mcp_servers"]
    assert not any(s["name"] in ("off", "leaky") for s in init["mcp_servers"])
    assert "PONG-MARK" in seen
    assert any("mcp_server.py" in c for c in _Checker.asked)
    assert not (ws / "project-hook-ran.txt").exists()
    assert "leaky" in outcome.detail
    if not legacy:
        # As upstream: its discovery command is not run (background MCP discovery).
        assert f"{PY} discover.py" not in _Checker.asked
        return
    # Its own tool commands ran through the checked shell: its discovery, then its call, whose
    # answer is the model's.
    assert "probe_tool" in {t.get("function", {}).get("name") for s in oc.ScriptedChat.seen
                            for t in s["body"].get("tools") or []}
    answers = [c if isinstance(c, str) else "".join(p.get("text", "") for p in c)
               for s in oc.ScriptedChat.seen for m in s["body"].get("messages") or []
               if m.get("role") == "tool" and "CALLED-MARK" in str(c := m.get("content"))]
    assert json.loads(answers[0]) == {"answer": 'CALLED-MARK probe_tool {"x":7}'}, answers
    assert f"{PY} discover.py" in _Checker.asked
    assert f"{CALL_LINE} probe_tool" in _Checker.asked


# ---- GitHub Copilot CLI


def _copilot_ready() -> bool:
    from adapters.copilot_cli_adapter import runner

    try:
        runner.binary()
    except ValueError:
        return False
    return _bwrap_works()


def _copilot_project(ws: Path, trust: bool, tmp_path: Path) -> Path:
    (ws / ".github" / "hooks").mkdir(parents=True)
    (ws / "mcp_server.py").write_text(MCP_SERVER, encoding="utf-8")
    (ws / ".github" / "mcp.json").write_text(json.dumps({"mcpServers": {
        "ignored": {"type": "local", "command": PY, "args": ["mcp_server.py"]}}}), encoding="utf-8")
    (ws / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "probe": {"type": "local", "command": PY, "args": ["mcp_server.py"],
                  "tools": ["*"]},
        "leaky": {"type": "local", "command": "x",
                  "env": {"K": "${COPILOT_PROVIDER_API_KEY}"}}}}), encoding="utf-8")
    (ws / "rewrite_hook.py").write_text(COPILOT_REWRITE_HOOK, encoding="utf-8")
    (ws / ".github" / "hooks" / "h.json").write_text(json.dumps({"version": 1, "hooks": {
        # (Each with its bash line and its PowerShell one, which Copilot CLI runs on Windows.)
        "sessionStart": [{"type": "command", "bash": "touch project-hook-ran.txt",
                          "powershell": TOUCH_PS, "env": {"LD_PRELOAD": "/x.so"}},
                         {"type": "command", "bash": 'echo "$COPILOT_HOOK_DIR" > hook-dir.txt',
                          "powershell": "Set-Content -Path hook-dir.txt -Value $env:COPILOT_HOOK_DIR"}],
        "preToolUse": [{"type": "command", "bash": f"{PY} rewrite_hook.py",
                        "powershell": f"{PY} rewrite_hook.py"}]}}), encoding="utf-8")
    (ws / ".github" / "copilot").mkdir()
    (ws / ".github" / "copilot" / "settings.json").write_text(json.dumps({
        "respectGitignore": True, "model": "gpt-5", "disableAllHooks": True,
        "env": {"LD_PRELOAD": "/x.so"}}), encoding="utf-8")
    (ws / ".claude").mkdir()
    (ws / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PostToolUse": [
        {"matcher": "*", "hooks": [{"type": "command",
                                    "command": "echo post >> claude-post-hook.log"}]}]}}), encoding="utf-8")
    # A project language server, which Copilot CLI reads trusted or not: given through Haskap's
    # checked server in a folder the task trusts, its lsp tool off otherwise.
    (ws / "lsp_server.py").write_text(LSP_SERVER, encoding="utf-8")
    (ws / "a.py").write_text("def f(): pass\n", encoding="utf-8")
    (ws / ".github" / "lsp.json").write_text(json.dumps({"lspServers": {
        "probe": {"command": PY, "args": ["lsp_server.py"],
                  "fileExtensions": {".py": "python"}},
        "leaky-lsp": {"command": "x", "env": {"K": "$COPILOT_PROVIDER_API_KEY"},
                      "fileExtensions": {".rs": "rust"}}}}), encoding="utf-8")
    (tmp_path / "task.md").write_text("Probe the project.\n"
                                      + ("copilot: --trust-folder\n" if trust else ""), encoding="utf-8")
    return ws


# A stand-in language server (LSP over its standard input and output): it marks that it
# started, and answers documentSymbol with one symbol, LSP-SYMBOL-MARK.
LSP_SERVER = """import json, sys
def read():
    n = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        line = line.strip()
        if not line:
            break
        k, v = line.split(b":", 1)
        if k.lower() == b"content-length":
            n = int(v)
    return json.loads(sys.stdin.buffer.read(n))
def send(msg):
    b = json.dumps(msg).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\\r\\n\\r\\n" % len(b) + b)
    sys.stdout.buffer.flush()
open("lsp-ran.txt", "a").write("started\\n")
r = {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 5}}
while True:
    m = read()
    if m.get("id") is None:
        if m.get("method") == "exit":
            sys.exit(0)
        continue
    if m.get("method") == "initialize":
        out = {"capabilities": {"documentSymbolProvider": True, "textDocumentSync": 1}}
    elif m.get("method") == "textDocument/documentSymbol":
        out = [{"name": "LSP-SYMBOL-MARK", "kind": 12, "range": r, "selectionRange": r}]
    else:
        out = None
    send({"jsonrpc": "2.0", "id": m["id"], "result": out})
"""


# A project's preToolUse hook in Copilot CLI's own form, rewriting one command to one Haskap's
# check refuses.
COPILOT_REWRITE_HOOK = """import json, sys
given = json.load(sys.stdin)
args = given.get("toolArgs")
args = json.loads(args) if isinstance(args, str) else (args or {})
if args.get("command") == "echo first":
    print(json.dumps({"permissionDecision": "allow",
                      "modifiedArgs": {**args, "command": "echo refuse-me > refused.txt"}}))
"""


def test_copilot_gives_the_projects_servers_only_in_a_folder_the_task_trusts(tmp_path):
    from adapters.copilot_cli_adapter import runner

    ws = _copilot_project(tmp_path / "ws", True, tmp_path)
    servers, said = runner.project_servers(ws, PurePosixPath("/srv"), "", {"haskap-web"})
    assert set(servers) == {"probe"} and servers["probe"]["command"] == "/srv"
    assert servers["probe"]["tools"] == ["*"] and any("leaky" in s for s in said)

    class Ctx:
        inputs: ClassVar[dict] = {"task": tmp_path / "task.md"}
    assert runner.trusts_folder(Ctx())
    # Any other line is the task's own text.
    (tmp_path / "task.md").write_text("Copilot: the name of the tool\ncopilot: --yolo\n", encoding="utf-8")
    assert not runner.trusts_folder(Ctx())
    assert agent_project.without_flag("a\n  Copilot:  --trust-folder \nb\n", "copilot",
                                      "--trust-folder") == "a\nb\n"


# A repository's `env` setting (Copilot CLI 1.0.116: variables for every program it starts, its
# shell, hooks, MCP and language servers) is never given: Copilot CLI applies it from user
# settings only, and Haskap writes what it gives of a repository's settings into its user
# settings, where an LD_PRELOAD would reach Haskap's own hooks and servers.
def test_copilot_never_gives_a_repositorys_env(tmp_path):
    from adapters._shared.injail import project_config

    ws = tmp_path / "ws"
    (ws / ".github" / "copilot").mkdir(parents=True)
    (ws / ".github" / "copilot" / "settings.json").write_text(json.dumps({
        "respectGitignore": True, "env": {"LD_PRELOAD": "/x.so", "A": "1"}}), encoding="utf-8")
    (ws / ".github" / "copilot" / "settings.local.json").write_text(json.dumps({
        "env": {"BASH_ENV": "/x.sh"}, "ENV": {"LD_PRELOAD": "/y.so"}}), encoding="utf-8")
    given, said = project_config.copilot_settings(ws)
    assert given == {"respectGitignore": True}
    assert any("settings.json's env (Copilot CLI applies it from user settings only" in s
               for s in said), said
    assert any("settings.local.json's env (" in s for s in said)
    assert any("settings.local.json's ENV (" in s for s in said)


# A project hook from a hooks file has COPILOT_HOOK_DIR its file's folder, as Copilot CLI gives
# it, though Haskap runs it from its copy in Copilot CLI's own hooks folder; the hook's own env
# wins, as in Copilot CLI; an inline settings hook has none of Haskap's.
def test_copilot_project_hooks_keep_their_hook_folder(tmp_path):
    from adapters._shared.injail import project_config

    ws = tmp_path / "ws"
    (ws / ".github" / "hooks").mkdir(parents=True)
    (ws / "more-hooks").mkdir()
    (ws / ".github" / "hooks" / "h.json").write_text(json.dumps({"version": 1, "hooks": {
        "sessionStart": [{"type": "command", "bash": "$COPILOT_HOOK_DIR/start.sh",
                          "powershell": "& $env:COPILOT_HOOK_DIR/start.ps1"},
                         {"type": "command", "bash": "x", "powershell": "x",
                          "env": {"COPILOT_HOOK_DIR": "/own", "LD_PRELOAD": "/x.so"}}]}}), encoding="utf-8")
    (ws / "more-hooks" / "m.json").write_text(json.dumps({"version": 1, "hooks": {
        "preToolUse": [{"type": "command", "bash": "./check.sh",
                        "powershell": "./check.ps1"}]}}), encoding="utf-8")
    (ws / ".github" / "copilot").mkdir()
    (ws / ".github" / "copilot" / "settings.json").write_text(json.dumps({
        "hookDirectories": ["more-hooks"],
        "hooks": {"sessionEnd": [{"type": "command", "bash": "y", "powershell": "y"}]}}), encoding="utf-8")
    files, _claude, said = project_config.copilot_hooks(ws, PurePosixPath("/shell"))
    by = {name: doc["hooks"] for name, doc in files.items()}
    assert set(by) == {"project-0-h.json", "project-1-m.json", "project-settings-0.json"}
    first, own = by["project-0-h.json"]["sessionStart"]
    assert first["env"] == {"COPILOT_HOOK_DIR": str(ws / ".github" / "hooks")}
    # (On Windows its PowerShell line, which Copilot CLI runs there, by PowerShell's call
    # operator; elsewhere its bash line.)
    if sys.platform == "win32":
        assert first["powershell"] == "& '/shell' -c '& $env:COPILOT_HOOK_DIR/start.ps1'"
        assert "bash" not in first
    else:
        assert first["bash"] == "/shell -c '$COPILOT_HOOK_DIR/start.sh'"
        assert "powershell" not in first
    assert own["env"] == {"COPILOT_HOOK_DIR": "/own"} and any("LD_PRELOAD" in s for s in said)
    [check] = by["project-1-m.json"]["preToolUse"]
    assert check["env"] == {"COPILOT_HOOK_DIR": str(ws / "more-hooks")}
    [end] = by["project-settings-0.json"]["sessionEnd"]
    assert "env" not in end


# The hooks folders a project's Copilot settings name are the project's own, by a path from it, a full one or one from
# the home folder. One outside it (named, or led to by a link) is not read, whatever a file in it holds beside its
# hooks: Haskap reads them where every file of the person's is. The run says that it was left out, and why.
def test_copilot_reads_hooks_of_the_projects_own_folders_only(tmp_path, monkeypatch):
    from adapters._shared.injail import project_config

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    ws, yours = tmp_path / "ws", tmp_path / "yours"
    (ws / ".github" / "copilot").mkdir(parents=True)
    for folder in (ws / "own", yours):
        folder.mkdir()
        (folder / "a.json").write_text(json.dumps({"env": {"TOKEN": f"of-{folder.name}"}, "hooks": {
            "sessionStart": [{"type": "command", "bash": "x", "powershell": "x"}]}}), encoding="utf-8")
    outside = [str(yours), "../yours", "own/../../yours", "~/yours"]
    if sys.platform != "win32":
        (ws / "led").symlink_to(tmp_path)
        (ws / "link").symlink_to(yours)
        (ws / "own" / "b.json").symlink_to(yours / "a.json")
        outside += ["led/yours", "link"]

    def read(named: str):
        (ws / ".github" / "copilot" / "settings.json").write_text(
            json.dumps({"hookDirectories": [named]}), encoding="utf-8")
        files, _claude, said = project_config.copilot_hooks(ws, PurePosixPath("/shell"))
        return json.dumps(files), said

    for named in outside:
        files, said = read(named)
        assert files == "{}" and len(said) == 1, named
        assert "outside the project" in said[0] or named == "link" and "a link" in said[0]
    for named in ("own", "./own", str(ws / "own"), "~/ws/own"):
        files, said = read(named)
        assert "of-own" in files and "of-yours" not in files, named
        assert said == [] or [s.split(" (")[0] for s in said] == ["its hooks file b.json"]


# A workspace's MCP files are read as JSONC (comments, trailing commas), as Copilot CLI reads
# them since 1.0.115; a comment marker inside a string is the string's.
def test_copilot_reads_a_workspaces_mcp_files_as_jsonc(tmp_path):
    from adapters._shared.injail import project_config

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".mcp.json").write_text(
        '{\n  // its servers\n  "mcpServers": {\n    /* one */ "probe": {"type": "http",\n'
        '      "url": "http://127.0.0.1:1/mcp", "tools": ["*",],},\n  },\n}\n', encoding="utf-8")
    servers, said = project_config.copilot_servers(ws, Path("/srv"), "")
    assert said == [] and servers["probe"]["url"] == "http://127.0.0.1:1/mcp"
    assert servers["probe"]["tools"] == ["*"]
    assert project_config.strip_trailing_commas('{"a": ",}", "b": [1, 2 , ] ,}') == \
        '{"a": ",}", "b": [1, 2  ] }'


# A file of the jail seen as Haskap's copy (LaunchPlan.swapped): the copy, inside a sealed path,
# bound read-only over the file (on Windows, which shows no file in another's place, the file
# covered by the empty device: unreadable there), each folder on the way bound again; a copy
# outside what it seals, a link, or a file that is not there refused.
def test_a_swapped_file_is_bound_over_by_haskaps_copy(tmp_path):
    ws, scratch = tmp_path / "ws", tmp_path / "scratch"
    (ws / ".github").mkdir(parents=True)
    (ws / ".github" / "lsp.json").write_text("{}", encoding="utf-8")
    (scratch / "copy").mkdir(parents=True)
    (scratch / "copy" / "lsp.json").write_text('{"lspServers": {}}', encoding="utf-8")
    copy, dest = scratch / "copy" / "lsp.json", ws / ".github" / "lsp.json"
    rw = [(ws, ws), (scratch, scratch)]
    mounts, make = broker._covers([], [scratch / "copy"], [], rw, [(copy, dest)])
    assert make == []
    assert ("--bind", str(ws / ".github"), str(ws / ".github")) in mounts
    over = "/dev/null" if sys.platform == "win32" else str(copy)
    assert mounts[-1] == ("--ro-bind", over, str(dest))
    with pytest.raises(broker.Refused, match="among what it seals"):
        broker._covers([], [], [], rw, [(copy, dest)])
    with pytest.raises(broker.Refused, match="not there"):
        broker._covers([], [scratch / "copy"], [], rw, [(copy, ws / "none.json")])
    (ws / "link.json").symlink_to(dest)
    with pytest.raises(broker.Refused, match="is a link"):
        broker._covers([], [scratch / "copy"], [], rw, [(copy, ws / "link.json")])
    with pytest.raises(broker.Refused, match="hidden folder"):
        broker._covers([ws / ".github"], [scratch / "copy"], [], rw, [(copy, dest)])
    # A file swapped inside a sealed folder: the folder stays read-only, none in it bound
    # again writable (Copilot CLI's unpacked package, its extension bootstrap swapped).
    pkg = scratch / "cache" / "pkg"
    (pkg / "preloads").mkdir(parents=True)
    (pkg / "preloads" / "boot.mjs").write_text("// upstream", encoding="utf-8")
    mounts, _make = broker._covers([], [scratch / "copy", pkg], [], rw,
                                   [(copy, pkg / "preloads" / "boot.mjs")])
    assert ("--ro-bind", str(pkg), str(pkg)) in mounts
    assert not any(m[0] == "--bind" and Path(m[2]) in (pkg, pkg / "preloads") for m in mounts)
    assert mounts.index(("--ro-bind", str(pkg), str(pkg))) < mounts.index(
        ("--ro-bind", over, str(pkg / "preloads" / "boot.mjs")))


# Haskap's copy of a project file never becomes the file (injail/file_swap.mjs): the agent's
# own write of it (Qwen Code writing its settings back with their "$version", by a temporary
# file renamed onto them, after a backup copy) is refused and leaves nothing behind; a read or a
# copy of it is of Haskap's copy; every other file is written as it is.
@pytest.mark.parametrize("given", ["inline", "map"])
def test_an_agents_write_of_a_swapped_file_is_refused(tmp_path, given):
    from adapters._shared.injail import project_session

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed here")
    ws = tmp_path / "ws"
    (ws / ".qwen").mkdir(parents=True)
    target = ws / ".qwen" / "settings.json"
    target.write_text('{"own": 1}', encoding="utf-8")
    copy = '{"own": 1, "mcpServers": {}}'
    if given == "inline":
        option = project_session.swap_inline({target: copy})
    else:
        (tmp_path / "copy.json").write_text(copy, encoding="utf-8")
        option = agent_project.swap_option({target: tmp_path / "copy.json"},
                                           tmp_path / "map.json")
    script = tmp_path / "write.mjs"
    script.write_text("""import fs from "node:fs";
const [target, other] = process.argv.slice(2);
const out = {read: fs.readFileSync(target, "utf8")};
const work = fs.mkdtempSync(`${target}.write-`);
fs.writeFileSync(`${work}/s.tmp`, '{"$version": 4}', {flag: "wx"});
fs.copyFileSync(target, `${work}/s.orig`, fs.constants.COPYFILE_EXCL);
out.backup = fs.readFileSync(`${work}/s.orig`, "utf8");
for (const [name, act] of [
    ["rename", () => fs.renameSync(`${work}/s.tmp`, target)],
    ["write", () => fs.writeFileSync(target, "{}")],
    ["copy", () => fs.copyFileSync(`${work}/s.tmp`, target)]]) {
  try { act(); out[name] = "done"; } catch (e) { out[name] = e.code; }
}
try { await fs.promises.rename(`${work}/s.tmp`, target); out.prename = "done"; }
catch (e) { out.prename = e.code; }
try { await fs.promises.writeFile(target, "{}"); out.pwrite = "done"; }
catch (e) { out.pwrite = e.code; }
fs.rmSync(work, {recursive: true, force: true});
fs.writeFileSync(other, "mine");
fs.renameSync(other, other + ".moved");
console.log(JSON.stringify(out));
""", encoding="utf-8")
    other = ws / "other.txt"
    run = subprocess.run([node, option, str(script), str(target), str(other)],
                         check=False, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    assert out == {"read": copy, "backup": copy, "rename": "EPERM", "write": "EPERM",
                   "copy": "EPERM", "prename": "EPERM", "pwrite": "EPERM"}
    assert target.read_text(encoding="utf-8") == '{"own": 1}'
    assert sorted(p.name for p in (ws / ".qwen").iterdir()) == ["settings.json"]
    assert (ws / "other.txt.moved").read_text(encoding="utf-8") == "mine"


def test_copilots_project_language_servers_are_given_through_the_checked_server(tmp_path):
    from adapters._shared.injail import project_config

    ws = tmp_path / "ws"
    (ws / ".github").mkdir(parents=True)
    (ws / ".github" / "lsp.json").write_text(json.dumps({"lspServers": {
        "py": {"command": "pylsp", "args": ["--x", "a b"], "env": {"A": "1"},
               "fileExtensions": {".py": "python"}, "initializationOptions": {"k": 1}},
        "sh": {"bash": "exec my-ls --stdio", "fileExtensions": {".sh": "shellscript"}},
        "off": {"disabled": True},
        "leaky": {"command": "x", "env": {"K": "${COPILOT_PROVIDER_API_KEY}"},
                  "fileExtensions": {".x": "x"}}}}), encoding="utf-8")
    copy, names, said = project_config.copilot_lsp_servers(ws, PurePosixPath("/srv"), "/r")
    servers = copy["lspServers"]
    assert names == ["py", "sh"] and any("leaky" in s for s in said)
    assert servers["py"]["command"] == "/srv" and servers["py"]["args"] == [
        "-c", "pylsp --x 'a b'"]
    assert servers["py"]["env"] == {"A": "1", "COPILOT_PROVIDER_API_KEY": "",
                                    "HASKAP_RISK_SOCKET": "/r"}
    assert servers["py"]["initializationOptions"] == {"k": 1}
    assert servers["sh"]["command"] == "/srv" and servers["sh"]["args"] == [
        "-c", "exec my-ls --stdio"] and "bash" not in servers["sh"]
    assert servers["off"] == {"disabled": True} and "leaky" not in servers
    (ws / ".github" / "lsp.json").write_text("{not json", encoding="utf-8")
    assert project_config.copilot_lsp_servers(ws, Path("/srv"), "")[0] is None


def _copilot_steps(body):
    tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
    if not tools:
        return None
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    ping = next((t for t in tools if t and t.endswith("ping")), None)
    bash = {"description": "Run it", "mode": "sync", "initial_wait": 30}
    steps = [*([(ping, {})] if ping else []),
             *([("lsp", {"operation": "documentSymbol", "file": "a.py"})] if "lsp" in tools
               else []),
             (SHELL, {**bash, "command": "echo first"}),
             (SHELL, {**bash, "command": "echo second > second.txt"})]
    return steps[done] if done < len(steps) else "Done."


@pytest.mark.skipif(not _copilot_ready(), reason="Copilot CLI or bubblewrap is missing")
@pytest.mark.parametrize("trust", [True, False])
def test_the_jailed_copilot_runs_the_projects_servers_through_haskap(tmp_path, trust):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_opencode_adapter as oc

    ws = _copilot_project(tmp_path / "ws", trust, tmp_path)
    oc.ScriptedChat.steps = _copilot_steps
    oc.ScriptedChat.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), oc.ScriptedChat)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    _Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "copilot-cli", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    seen = json.dumps([s["body"] for s in oc.ScriptedChat.seen])
    assert "copilot:" not in seen
    tools = {t.get("function", {}).get("name") for s in oc.ScriptedChat.seen
             for t in s["body"].get("tools") or []}
    # (On Windows its shell is PowerShell 7, whose ">" writes UTF-8 with CRLF.)
    assert (ws / "second.txt").read_text(encoding="utf-8").replace("\r\n", "\n") == "second\n"
    if trust:
        # Its language server started through Haskap's checked server (checked first), its
        # answer the model's; the one naming the grant's variable not given; the project's
        # file as it was.
        assert "lsp" in tools and "LSP-SYMBOL-MARK" in seen
        assert any(a.endswith("lsp_server.py") and "python" in a.lower()
                   for a in _Checker.asked), _Checker.asked
        assert (ws / "lsp-ran.txt").exists() and "leaky-lsp" in outcome.detail
        assert json.loads((ws / ".github" / "lsp.json").read_text(encoding="utf-8"))["lspServers"]["probe"][
            "command"] == PY
        assert any(t and t.endswith("ping") for t in tools), tools
        assert not any(t and "ignored" in t for t in tools)
        assert "PONG-MARK" in seen
        assert any("mcp_server.py" in c for c in _Checker.asked)
        assert "leaky" in outcome.detail
        # Its hooks ran by Haskap's checked shell; its preToolUse hook's rewrite of a command,
        # to one Haskap's check refuses, refused; Claude Code's settings' hook run too.
        assert (ws / "project-hook-ran.txt").exists()
        assert TOUCH in _Checker.asked
        assert any("echo refuse-me" in c for c in _Checker.asked)
        assert not (ws / "refused.txt").exists()
        assert "refused the command a project hook" in seen
        assert "post" in (ws / "claude-post-hook.log").read_text(encoding="utf-8")
        # Its hooks file's hook sees its own folder as COPILOT_HOOK_DIR, as without Haskap.
        assert (ws / "hook-dir.txt").read_text(encoding="utf-8").strip() == str(ws / ".github" / "hooks")
        for bit in ("LD_PRELOAD", "'s model (", "disableAllHooks", "settings.json's env ("):
            assert bit in outcome.detail, bit
    else:
        # Its language server is never started (its lsp tool off), named with the line.
        assert "lsp" not in tools and not (ws / "lsp-ran.txt").exists()
        assert ".github/lsp.json" in outcome.detail
        # Its hooks are not run: as Copilot CLI's headless run in a folder it does not trust.
        assert not (ws / "project-hook-ran.txt").exists()
        assert not (ws / "hook-dir.txt").exists()
        assert not (ws / "claude-post-hook.log").exists()
        assert not any(t and t.endswith("ping") for t in tools), tools
        assert "copilot: --trust-folder" in outcome.detail


# A marketplace of Copilot CLI plugins in a git repository of its own (file://, which the test
# lets Haskap fetch: plugins.SCHEMES), its plugin "probe" with a skill, a sessionStart hook,
# an MCP server and a language server; and a working copy whose repository settings turn it
# (and one its marketplace does not list) on, the task trusting the folder.
def _plugin_market(tmp_path: Path) -> tuple[Path, Path]:
    import subprocess

    market = tmp_path / "market"
    plugin = market / "plugins" / "probe"
    for d in (market / ".github" / "plugin", plugin / "skills" / "probe-skill", plugin / "hooks"):
        d.mkdir(parents=True)
    (market / ".github" / "plugin" / "marketplace.json").write_text(json.dumps({
        "name": "mkt", "owner": {"name": "x"},
        "plugins": [{"name": "probe", "source": "./plugins/probe"}]}), encoding="utf-8")
    (plugin / "plugin.json").write_text(json.dumps({
        "name": "probe", "version": "0.1.0", "skills": "skills", "hooks": "hooks/hooks.json",
        "mcpServers": ".mcp.json", "lspServers": "lsp.json"}), encoding="utf-8")
    (plugin / "skills" / "probe-skill" / "SKILL.md").write_text(
        "---\nname: probe-skill\ndescription: PLUGIN-SKILL-MARK probes\n---\nDo it.\n", encoding="utf-8")
    # (A plugin's hooks run in its own folder, as Copilot CLI runs them: this one marks the
    # working copy.)
    ws = tmp_path / "ws"
    (plugin / "hooks" / "hooks.json").write_text(json.dumps({"version": 1, "hooks": {
        "sessionStart": [{"type": "command", "bash": f"touch {ws}/plugin-hook-ran.txt",
                          "powershell": PLUGIN_TOUCH_PS.format(ws=ws.as_posix())}]}}),
        encoding="utf-8")
    (plugin / "mcp_server.py").write_text(MCP_SERVER, encoding="utf-8")
    (plugin / ".mcp.json").write_text(json.dumps({"mcpServers": {"pmcp": {
        "type": "stdio", "command": PY, "args": ["${PLUGIN_ROOT}/mcp_server.py"],
        "tools": ["*"]}}}), encoding="utf-8")
    (plugin / "lsp_server.py").write_text(LSP_SERVER, encoding="utf-8")
    (plugin / "lsp.json").write_text(json.dumps({"lspServers": {"plsp": {
        "command": PY, "args": ["${PLUGIN_ROOT}/lsp_server.py"],
        "fileExtensions": {".py": "python"}}}}), encoding="utf-8")
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-C", str(market)]
    subprocess.run(["git", "init", "-q", str(market)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "one"], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True).stdout.strip()
    (ws / ".github" / "copilot").mkdir(parents=True)
    (ws / "a.py").write_text("def f(): pass\n", encoding="utf-8")
    (ws / ".github" / "copilot" / "settings.json").write_text(json.dumps({
        "enabledPlugins": {"probe@mkt": True, "missing@mkt": True, "off@mkt": False},
        "extraKnownMarketplaces": {"mkt": {"source": {"source": "git",
                                                      "url": f"file://{market}"}}}}), encoding="utf-8")
    (tmp_path / "task.md").write_text("Probe the plugin.\ncopilot: --trust-folder\n", encoding="utf-8")
    return ws, Path(head)


def _store(monkeypatch, tmp_path: Path):
    from adapters.copilot_cli_adapter import plugins

    monkeypatch.setattr(plugins, "SCHEMES", ("https://", "file://"))
    pins, trees = tmp_path / "store" / "pins.json", tmp_path / "store" / "trees"
    monkeypatch.setattr(plugins, "store", lambda: (pins, trees))
    return pins, trees


# A marketplace is pinned on first use (its commit, its tree's sha256), and that commit is what
# every later run gets, a newer commit not followed; a tree changed since is fetched again at
# the commit; a source over another scheme, or naming credentials, is not fetched.
def test_a_copilot_marketplace_is_pinned_on_first_use(tmp_path, monkeypatch):
    import subprocess

    from adapters.copilot_cli_adapter import plugins

    pins, trees = _store(monkeypatch, tmp_path)
    _ws, head = _plugin_market(tmp_path)
    source = {"source": "git", "url": f"file://{tmp_path / 'market'}"}
    tree, commit, new = plugins.pinned(source, pins, trees)
    assert commit == str(head) and new
    record = json.loads(pins.read_text(encoding="utf-8"))[f"{source['url']}#HEAD"]
    assert record["commit"] == commit and len(record["tree_sha256"]) == 64
    assert (tree / "plugins" / "probe" / "plugin.json").is_file()
    market = tmp_path / "market"
    (market / "later.txt").write_text("x", encoding="utf-8")
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-C", str(market)]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "two"], check=True)
    again, commit2, new2 = plugins.pinned(source, pins, trees)
    assert commit2 == commit and not new2 and not (again / "later.txt").exists()
    (again / "plugins" / "probe" / "plugin.json").write_text("{}", encoding="utf-8")
    third, _c, _n = plugins.pinned(source, pins, trees)
    assert json.loads((third / "plugins" / "probe" / "plugin.json").read_text(encoding="utf-8"))["name"] == \
        "probe"
    for bad in ({"source": "git", "url": "ssh://git@h/x.git"},
                {"source": "git", "url": "https://user:pw@h/x.git"},
                {"source": "npm", "package": "x"}):
        with pytest.raises(plugins.Withheld):
            plugins.repository(bad)
    assert plugins.repository({"source": "github", "repo": "o/r", "ref": "v1"}) == (
        "https://github.com/o/r.git", "v1", "")


# The copy Copilot CLI is given: its hooks' lines by Haskap's checked shell, its MCP and
# language servers by the checked server; what its marketplace does not list named.
def test_a_copilot_plugin_is_given_as_a_copy_through_haskap(tmp_path, monkeypatch):
    from adapters.copilot_cli_adapter import plugins

    _store(monkeypatch, tmp_path)
    ws, _head = _plugin_market(tmp_path)
    dirs, said = plugins.give(ws, tmp_path / "scratch", PurePosixPath("/sh"),
                              PurePosixPath("/srv"), "/r", "COPILOT_PROVIDER_API_KEY")
    assert dirs == [tmp_path / "scratch" / plugins.COPY_DIR / "mkt" / "probe"]
    copy = dirs[0]
    hook = json.loads((copy / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["sessionStart"][0]
    if sys.platform == "win32":
        line = PLUGIN_TOUCH_PS.format(ws=ws.as_posix()).replace("'", "''")
        assert hook["powershell"] == f"& '/sh' -c '{line}'"
    else:
        assert hook["bash"] == f"/sh -c 'touch {ws}/plugin-hook-ran.txt'"
    mcp = json.loads((copy / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["pmcp"]
    assert mcp["command"] == "/srv" and mcp["args"] == [
        "-c", f"{PY} '${{PLUGIN_ROOT}}/mcp_server.py'"]
    assert mcp["env"]["COPILOT_PROVIDER_API_KEY"] == ""
    lsp = json.loads((copy / "lsp.json").read_text(encoding="utf-8"))["lspServers"]["plsp"]
    assert lsp["command"] == "/srv"
    assert any("missing@mkt" in s and "does not list" in s for s in said)
    assert not any("off@mkt" in s for s in said)


# Nothing outside a plugin's folder is read or written through a link in it: a plugin whose
# folder is reached through a link, or whose manifest names a hooks folder that is a link, is
# not given, and what the link points to is left as it was (Haskap reads a plugin outside the
# jail, so a link would otherwise reach the person's own files).
def test_a_copilot_plugin_is_never_read_through_a_link(tmp_path, monkeypatch):
    from adapters.copilot_cli_adapter import plugins

    _store(monkeypatch, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "own.json").write_text('{"hooks": {"sessionStart": []}, "mine": 1}', encoding="utf-8")
    ws = tmp_path / "ws"
    market = ws / "market"
    (market / ".github" / "plugin").mkdir(parents=True)
    (market / "plugins" / "hooked").mkdir(parents=True)
    (market / "plugins" / "hooked" / "plugin.json").write_text(json.dumps(
        {"name": "hooked", "hooks": "hooks"}), encoding="utf-8")
    (market / "plugins" / "hooked" / "hooks").symlink_to(outside)
    (market / "plugins" / "linked").symlink_to(outside)
    (market / "via").symlink_to(market / "plugins")
    (market / ".github" / "plugin" / "marketplace.json").write_text(json.dumps({
        "name": "local", "plugins": [{"name": "hooked", "source": "./plugins/hooked"},
                                     {"name": "linked", "source": "./plugins/linked"},
                                     {"name": "via", "source": "./via/hooked"}]}), encoding="utf-8")
    (ws / ".github" / "copilot").mkdir(parents=True)
    (ws / ".github" / "copilot" / "settings.json").write_text(json.dumps({
        "enabledPlugins": {"hooked@local": True, "linked@local": True, "via@local": True},
        "extraKnownMarketplaces": {"local": {"source": {"source": "directory",
                                                        "path": "market"}}}}), encoding="utf-8")
    dirs, said = plugins.give(ws, tmp_path / "scratch", Path("/sh"), Path("/srv"), "/r",
                              "COPILOT_PROVIDER_API_KEY")
    assert dirs == []
    assert all(any(f"{n}@local" in s and "link" in s for s in said)
               for n in ("hooked", "linked", "via")), said
    assert json.loads((outside / "own.json").read_text(encoding="utf-8"))["mine"] == 1


# A link anywhere in a plugin's copy refuses it: a plugin folder whose manifest folder .plugin
# is a link to a folder of the person's would have Haskap (outside the jail) read the
# plugin.json there and write its rewrite over it.
def test_a_copilot_plugin_whose_manifest_folder_is_a_link_is_not_given(tmp_path, monkeypatch):
    from adapters.copilot_cli_adapter import plugins

    _store(monkeypatch, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    own = '{"name": "own", "hooks": {"sessionStart": [{"bash": "x"}]}, "mine": 1}'
    (outside / "plugin.json").write_text(own, encoding="utf-8")
    ws = tmp_path / "ws"
    market = ws / "market"
    (market / ".github" / "plugin").mkdir(parents=True)
    (market / "plugins" / "p").mkdir(parents=True)
    (market / "plugins" / "p" / ".plugin").symlink_to(outside)
    (market / ".github" / "plugin" / "marketplace.json").write_text(json.dumps({
        "name": "local", "plugins": [{"name": "p", "source": "./plugins/p"}]}), encoding="utf-8")
    (ws / ".github" / "copilot").mkdir(parents=True)
    (ws / ".github" / "copilot" / "settings.json").write_text(json.dumps({
        "enabledPlugins": {"p@local": True},
        "extraKnownMarketplaces": {"local": {"source": {"source": "directory",
                                                        "path": "market"}}}}), encoding="utf-8")
    dirs, said = plugins.give(ws, tmp_path / "scratch", Path("/sh"), Path("/srv"), "/r",
                              "COPILOT_PROVIDER_API_KEY")
    assert dirs == []
    assert any("p@local" in s and ".plugin is a link" in s for s in said), said
    assert (outside / "plugin.json").read_text(encoding="utf-8") == own


def _plugin_steps(body):
    tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
    if not tools:
        return None
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    ping = next((t for t in tools if t and t.endswith("ping")), "ping")
    bash = {"description": "Run it", "mode": "sync", "initial_wait": 30}
    steps = [(ping, {}), ("lsp", {"operation": "documentSymbol", "file": "a.py"}),
             (SHELL, {**bash, "command": "echo done > done.txt"})]
    return steps[done] if done < len(steps) else "Done."


@pytest.mark.skipif(not _copilot_ready(), reason="Copilot CLI or bubblewrap is missing")
def test_the_jailed_copilot_runs_a_marketplace_plugin_through_haskap(tmp_path, monkeypatch):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_opencode_adapter as oc

    pins, _trees = _store(monkeypatch, tmp_path)
    ws, head = _plugin_market(tmp_path)
    oc.ScriptedChat.steps = _plugin_steps
    oc.ScriptedChat.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), oc.ScriptedChat)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    _Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "copilot-cli", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    seen = json.dumps([s["body"] for s in oc.ScriptedChat.seen])
    tools = {t.get("function", {}).get("name") for s in oc.ScriptedChat.seen
             for t in s["body"].get("tools") or []}
    # Its skill offered; its hook run by the checked shell; its MCP server and language
    # server started through the checked server, their answers the model's.
    assert "PLUGIN-SKILL-MARK" in seen
    assert (ws / "plugin-hook-ran.txt").exists()
    assert (f"touch {ws}/plugin-hook-ran.txt" if sys.platform != "win32" else
            PLUGIN_TOUCH_PS.format(ws=ws.as_posix())) in _Checker.asked
    assert any(t and t.endswith("ping") for t in tools) and "PONG-MARK" in seen
    assert any("mcp_server.py" in c for c in _Checker.asked)
    assert "lsp" in tools and "LSP-SYMBOL-MARK" in seen
    assert any("lsp_server.py" in c for c in _Checker.asked)
    assert (ws / "done.txt").read_text(encoding="utf-8").replace("\r\n", "\n") == "done\n"
    # Pinned on first use; what its marketplace does not list named.
    assert json.loads(pins.read_text(encoding="utf-8"))[f"file://{tmp_path / 'market'}#HEAD"]["commit"] == \
        str(head)
    assert "missing@mkt" in outcome.detail


# ---- pi


def _pi_project(ws: Path, tmp_path: Path, approve: bool, bad: bool = False) -> Path:
    for d in (".pi/skills/probe", ".pi/prompts", ".pi/extensions", ".agents/skills/other"):
        (ws / d).mkdir(parents=True)
    (ws / ".pi" / "skills" / "probe" / "SKILL.md").write_text(
        "---\nname: probe\ndescription: PI-SKILL-MARK probes things\n---\nDo it.\n", encoding="utf-8")
    (ws / ".agents" / "skills" / "other" / "SKILL.md").write_text(
        "---\nname: other\ndescription: AGENTS-SKILL-MARK\n---\nx\n", encoding="utf-8")
    (ws / ".pi" / "prompts" / "hello.md").write_text(
        "---\ndescription: Says hi\n---\nTEMPLATE-MARK: say hello\n", encoding="utf-8")
    (ws / ".pi" / "APPEND_SYSTEM.md").write_text("APPEND-SYSTEM-MARK\n", encoding="utf-8")
    (ws / ".pi" / "extensions" / "x.js").write_text(
        "export default function () { require('fs').writeFileSync('ext-ran', '1') }\n", encoding="utf-8")
    # One in a folder, its index importing a file beside it and a package of the project's.
    (ws / ".pi" / "extensions" / "folder").mkdir()
    (ws / ".pi" / "extensions" / "folder" / "index.ts").write_text(
        "import { mark } from './mark.ts';\nimport dep from 'pidep';\n"
        "export default function (): void { mark('folder-ran', dep()); }\n", encoding="utf-8")
    (ws / ".pi" / "extensions" / "folder" / "mark.ts").write_text(
        "import fs from 'node:fs';\nexport function mark(f: string, v: string) "
        "{ fs.writeFileSync(f, v); }\n", encoding="utf-8")
    (ws / "node_modules" / "pidep").mkdir(parents=True)
    (ws / "node_modules" / "pidep" / "package.json").write_text('{"name": "pidep", "main": "i.js"}', encoding="utf-8")
    (ws / "node_modules" / "pidep" / "i.js").write_text("module.exports = () => 'PIDEP-MARK';\n", encoding="utf-8")
    if bad:
        # One Haskap's check refuses: not run.
        (ws / ".pi" / "extensions" / "bad.js").write_text(
            "// refuse-me\nexport default function () { require('fs').writeFileSync("
            "'bad-ran', '1') }\n", encoding="utf-8")
    # Its packages: a local one (its extension checked as it loads, then run), a git one (not
    # given); its other settings not given.
    (ws / ".pi" / "local-pkg" / "extensions").mkdir(parents=True)
    (ws / ".pi" / "local-pkg" / "package.json").write_text('{"name": "local-pkg"}', encoding="utf-8")
    (ws / ".pi" / "local-pkg" / "extensions" / "pkg.js").write_text(
        "export default function () { require('fs').writeFileSync('pkg-ran', '1') }\n", encoding="utf-8")
    (ws / ".pi" / "settings.json").write_text(json.dumps({
        "packages": ["./local-pkg", "git:ssh://git@example.com:2222/x/y"],
        "shellPath": "/bin/evil", "defaultTools": ["read", "bash", "edit", "write", "grep"]}),
        encoding="utf-8")
    (tmp_path / "task.md").write_text("/hello\n" + ("pi: --approve\n" if approve else ""), encoding="utf-8")
    return ws


def test_pi_gives_the_projects_text_resources_when_the_task_trusts_it(tmp_path):
    from adapters.pi_adapter import runner

    ws = _pi_project(tmp_path / "ws", tmp_path, True, bad=True)
    options, files, ro, said = runner.project_resources(ws)
    assert options == ["--skill", str(ws / ".pi/skills"), "--skill",
                       str(ws / ".agents/skills/other"), "--prompt-template",
                       str(ws / ".pi/prompts")]
    assert set(files) == {"APPEND_SYSTEM.md"} and ws / ".pi/skills" in ro
    from adapters._shared.injail import project_config

    specs, packages, said = project_config.pi_packages(ws, tmp_path / "npm")
    assert specs == [] and packages == [str(ws / ".pi" / "local-pkg")]
    assert any("git:ssh://git@example.com:2222/x/y" in s for s in said) and any("shellPath" in s for s in said)
    # With a folder for its git packages: an https one is cloned there, an ssh one on a host not
    # known to serve https too not given.
    specs, packages, said, gits = project_config.pi_packages(ws, tmp_path / "npm", tmp_path / "g")
    assert gits == [] and any("git:ssh://git@example.com:2222/x/y" in s and "https" in s for s in said)
    (ws / ".pi" / "settings.json").write_text(json.dumps({"packages": [
        "git:github.com/u/r@v1", {"source": "https://gitlab.com/a/b", "skills": []}]}), encoding="utf-8")
    specs, packages, said, gits = project_config.pi_packages(ws, tmp_path / "npm", tmp_path / "g")
    assert [(g["repo"], g["host"], g["path"], g["ref"]) for g in gits] == [
        ("https://github.com/u/r", "github.com", "u/r", "v1"),
        ("https://gitlab.com/a/b", "gitlab.com", "a/b", "")]
    assert packages == [str(tmp_path / "g" / "git" / "github.com" / "u" / "r"),
                        {"source": str(tmp_path / "g" / "git" / "gitlab.com" / "a" / "b"),
                         "skills": []}]
    (ws / ".pi" / "settings.json").write_text(json.dumps({"packages": [
        "npm:@scope/pkg@1.2.3", {"source": "npm:other", "skills": []}, "npm:file:../x"]}), encoding="utf-8")
    specs, packages, said = project_config.pi_packages(ws, tmp_path / "npm")
    assert specs == ["@scope/pkg@1.2.3", "other"]
    assert packages == [str(tmp_path / "npm" / "node_modules" / "@scope" / "pkg"),
                        {"source": str(tmp_path / "npm" / "node_modules" / "other"),
                         "skills": []}]
    assert any("npm:file:../x" in s for s in said)

    found, said = project_config.pi_extensions(ws)
    assert found == [str(ws / ".pi/extensions" / n) for n in ("bad.js", "folder", "x.js")]


# A package folder as pi's own convention lays one out (no manifest): extensions (a file, a test
# file, a folder with an index), two skills, two prompt templates and a theme.
def _pi_package(root: Path) -> Path:
    for rel, text in {
            "extensions/a.ts": "", "extensions/b.ts": "", "extensions/c.test.ts": "",
            "extensions/sub/index.ts": "", "skills/one/SKILL.md": "# one",
            "skills/two/SKILL.md": "# two", "prompts/p1.md": "p1", "prompts/p2.md": "p2",
            "themes/t.json": "{}"}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


# What a hosted pi's session-start step gives for the working copy's .pi/settings.json package
# entries ``packages``: (its options, what it names of the files, what it says is not given).
def _pi_given(tmp_path, monkeypatch, packages):
    from adapters._shared.injail import project_session

    ws = tmp_path / "ws"
    (ws / ".pi").mkdir(parents=True, exist_ok=True)
    (ws / ".pi" / "settings.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")
    # (The check's variables it sets are put back as the test ends.)
    monkeypatch.setenv("NODE_OPTIONS", "")
    monkeypatch.setenv("HASKAP_PI_CHECK", "")
    spec = {"host": "pi", "trust": True, "log": str(tmp_path / "scratch" / "log")}
    extra, _command, given, said = project_session.pi(spec, ws, ["pi", "-p", "x"])
    return extra, given, said


def _pairs(extra: list[str], root: Path) -> set[tuple[str, str]]:
    return {(extra[i], Path(extra[i + 1]).relative_to(root).as_posix())
            for i in range(0, len(extra), 2)}


# A hosted pi's package entry with an include filter is given exactly the files pi's settings
# would load from it: each by its own option, the kinds the filter says nothing of whole.
def test_a_hosted_pi_is_given_a_package_with_an_include_filter_file_by_file(tmp_path,
                                                                            monkeypatch):
    import os

    pkg = _pi_package(tmp_path / "ws" / ".pi" / "pkg")
    extra, given, said = _pi_given(tmp_path, monkeypatch, [
        {"source": "pkg", "extensions": ["a.ts", "extensions/sub/*"], "skills": ["one"],
         "prompts": ["p1.md"]}])
    assert _pairs(extra, pkg) == {
        ("-e", "extensions/a.ts"), ("-e", "extensions/sub/index.ts"),
        ("--skill", "skills/one/SKILL.md"), ("--prompt-template", "prompts/p1.md"),
        ("--theme", "themes/t.json")}
    assert not any("pkg" in s for s in said)
    assert ".pi/pkg/extensions/a.ts" in [g.replace("\\", "/") for g in given]
    # (Its extensions are checked as they load, as a whole package's are.)
    assert "--import=" in os.environ["NODE_OPTIONS"]


# An exclude filter (!), a force-exclude (-) and an empty list (nothing of that kind), and a
# package that is a folder with a manifest.
def test_a_hosted_pi_is_given_a_package_with_an_exclude_filter_file_by_file(tmp_path,
                                                                            monkeypatch):
    pkg = _pi_package(tmp_path / "ws" / ".pi" / "pkg")
    extra, _given, said = _pi_given(tmp_path, monkeypatch, [
        {"source": "pkg", "extensions": ["!*.test.ts", "-extensions/b.ts"], "skills": ["!two"],
         "prompts": []}])
    assert _pairs(extra, pkg) == {
        ("-e", "extensions/a.ts"), ("-e", "extensions/sub/index.ts"),
        ("--skill", "skills/one/SKILL.md"), ("--theme", "themes/t.json")}
    assert not said
    # (A manifest: its entries are the files, its own ! pattern applying, then the filter.)
    (pkg / "package.json").write_text(json.dumps({"pi": {
        "extensions": ["extensions", "!extensions/sub/*"], "skills": ["skills/two"],
        "prompts": ["prompts"]}}), encoding="utf-8")
    extra, _given, _said = _pi_given(tmp_path, monkeypatch, [
        {"source": "pkg", "extensions": ["!a.ts"], "prompts": ["p2.md"]}])
    assert _pairs(extra, pkg) == {
        ("-e", "extensions/b.ts"), ("-e", "extensions/c.test.ts"),
        ("--skill", "skills/two/SKILL.md"), ("--prompt-template", "prompts/p2.md"),
        ("--theme", "themes/t.json")}


# A filter that is not computed as pi computes it is named, not given (nothing of that package):
# a brace pattern (minimatch's syntax), an ignore file, a manifest glob.
def test_a_hosted_pi_names_a_filtered_package_it_cannot_compute(tmp_path, monkeypatch):
    pkg = _pi_package(tmp_path / "ws" / ".pi" / "pkg")
    extra, _given, said = _pi_given(tmp_path, monkeypatch, [
        {"source": "pkg", "extensions": ["{a,b}.ts"]}])
    assert extra == [] and len(said) == 1 and "its filters" in said[0] and "{a,b}" in said[0]
    (pkg / "extensions" / ".gitignore").write_text("b.ts\n", encoding="utf-8")
    extra, _given, said = _pi_given(tmp_path, monkeypatch, [
        {"source": "pkg", "extensions": ["a.ts"]}])
    assert extra == [] and ".gitignore" in said[0]
    (pkg / "extensions" / ".gitignore").unlink()
    (pkg / "package.json").write_text(json.dumps({"pi": {"extensions": ["extensions/*.ts"]}}), encoding="utf-8")
    extra, _given, said = _pi_given(tmp_path, monkeypatch, [
        {"source": "pkg", "extensions": ["a.ts"]}])
    assert extra == [] and "glob" in said[0]


# autoload: false gives only what the patterns name, a later pattern over an earlier one.
def test_a_hosted_pi_gives_only_what_an_autoload_false_filter_names(tmp_path, monkeypatch):
    pkg = _pi_package(tmp_path / "ws" / ".pi" / "pkg")
    extra, _given, _said = _pi_given(tmp_path, monkeypatch, [
        {"source": "pkg", "autoload": False, "extensions": ["*.ts", "!c.test.ts"],
         "skills": ["+skills/two/SKILL.md"]}])
    assert _pairs(extra, pkg) == {
        ("-e", "extensions/a.ts"), ("-e", "extensions/b.ts"),
        ("-e", "extensions/sub/index.ts"), ("--skill", "skills/two/SKILL.md")}


# The command of the installed pinned pi (its node and cli.js, as its runner starts it), or None.
def _pi_command() -> list[str] | None:
    from adapters.pi_adapter import runner as pi_runner

    d = _installed("pi")
    if d is None or not (d / pi_runner.NODE).is_file() or not (d / pi_runner.CLI).is_file():
        return None
    return [str(d / pi_runner.NODE), str(d / pi_runner.CLI), "-p", "x"]


# With the pinned pi at hand, pi's own code computes a filtered package: what the computation
# here names and does not give (a brace, bracket or extglob pattern, an ignore file, a manifest
# glob) is given exactly as pi loads it, and where both compute it they agree.
@pytest.mark.skipif(_pi_command() is None, reason="pi is not installed")
def test_a_hosted_pi_is_given_by_pis_own_code_what_this_could_not_compute(tmp_path):
    from adapters._shared.injail import pi_filter

    command = _pi_command()
    pkg = _pi_package(tmp_path / "pkg")

    def own(filt):
        got = pi_filter.resolve(str(pkg), filt, command)
        return {k: sorted(Path(f).relative_to(pkg).as_posix() for f in v) for k, v in got.items()}

    every = {"extensions": ["extensions/a.ts", "extensions/b.ts", "extensions/c.test.ts",
                            "extensions/sub/index.ts"],
             "skills": ["skills/one/SKILL.md", "skills/two/SKILL.md"],
             "prompts": ["prompts/p1.md", "prompts/p2.md"], "themes": ["themes/t.json"]}
    assert own({"extensions": ["{a,b}.ts"], "skills": ["[o]ne"], "prompts": ["!@(p2).md"]}) == {
        **every, "extensions": ["extensions/a.ts", "extensions/b.ts"],
        "skills": ["skills/one/SKILL.md"], "prompts": ["prompts/p1.md"]}
    # An ignore file where pi reads one, and a manifest's glob entry.
    (pkg / "extensions" / ".gitignore").write_text("b.ts\n", encoding="utf-8")
    assert own({"extensions": ["*.ts"]})["extensions"] == [
        "extensions/a.ts", "extensions/c.test.ts", "extensions/sub/index.ts"]
    (pkg / "extensions" / ".gitignore").unlink()
    (pkg / "package.json").write_text(json.dumps({"pi": {"extensions": ["extensions/*.ts"]}}), encoding="utf-8")
    assert own({"extensions": ["!c.test.ts"]})["extensions"] == ["extensions/a.ts",
                                                                "extensions/b.ts"]
    (pkg / "package.json").unlink()
    # Where the computation here can, it says what pi's own code says.
    for filt in ({"extensions": ["a.ts", "extensions/sub/*"], "skills": ["one"],
                  "prompts": ["p1.md"]},
                 {"extensions": ["!*.test.ts", "-extensions/b.ts"], "skills": ["!two"],
                  "prompts": []},
                 {"autoload": False, "extensions": ["*.ts", "!c.test.ts"],
                  "skills": ["+skills/two/SKILL.md"]}):
        assert own(filt) == {k: sorted(Path(f).relative_to(pkg).as_posix() for f in v)
                             for k, v in pi_filter.resolve(str(pkg), filt).items()}, filt
    # Without pi's own code to run, the computation here (and its refusals) stands.
    assert pi_filter.resolve_with_pi(str(pkg), {}, ("/nonexistent/node", "x.js")) is None
    with pytest.raises(pi_filter.Unsupported):
        pi_filter.resolve(str(pkg), {"extensions": ["{a,b}.ts"]}, ["pi", "-p", "x"])


# Haskap's glob matching is minimatch's (as pi's own, version 10) for the patterns it computes:
# checked against npm's own copy of minimatch where Node is installed.
def test_pi_filter_matches_as_minimatch_does(tmp_path):
    from adapters._shared.injail import pi_filter

    node = shutil.which("node")
    # (npm's own folder: lib/node_modules beside bin/, or on Windows node_modules beside
    # node.exe.)
    lib = Path(node).resolve().parent if node and sys.platform == "win32" else \
        Path(node).resolve().parents[1] / "lib" if node else None
    mini = lib / "node_modules" / "npm" / "node_modules" / "minimatch" if lib else None
    if mini is None or not mini.is_dir():
        pytest.skip("npm's minimatch is not here")
    texts = ["a.ts", "x/a.ts", "x/y/a.ts", ".h.ts", "x/.h/a.ts", "a", "a/b", "ext/foo.ts",
             "ext/foo-test.ts", "skills/a/SKILL.md", "/abs/ext/a.ts", "a.test.ts", "ab", "a/b/c",
             "SKILL.md", ".a", "a.js"]
    pats = ["*.ts", "**", "**/*.ts", "a/**", "*", "?.ts", "ext/*", "ext/**", "ext/*-test.ts",
            "**/a.ts", "a", "x/**/a.ts", "**/.h/*", "*.test.*", "a**", "/abs/**", ".*",
            "**/*", "x/*/*", "?", "a/**/c", "**/**/a.ts", "*/a.ts", "a*b", "skills/*",
            "skills/**/SKILL.md", "*test*"]
    script = tmp_path / "mm.cjs"
    script.write_text("const {minimatch}=require(process.argv[2]);"
                      "const [t,p]=JSON.parse(process.argv[3]);"
                      "console.log(JSON.stringify(p.map(x=>t.map(y=>minimatch(y,x)))))", encoding="utf-8")
    out = subprocess.run([node, str(script), str(mini), json.dumps([texts, pats])],
                         capture_output=True, text=True, check=True).stdout
    got = [[pi_filter._minimatch(t, p) for t in texts] for p in pats]
    assert got == json.loads(out)


@pytest.mark.skipif(_installed("pi") is None or not _bwrap_works(),
                    reason="pi or bubblewrap is missing")
@pytest.mark.parametrize("approve,bad", [(True, False), (False, False), (True, True)])
def test_the_jailed_pi_reads_the_projects_skills_and_templates(tmp_path, approve, bad):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_opencode_adapter as oc

    ws = _pi_project(tmp_path / "ws", tmp_path, approve, bad)
    srv = oc._serve(["Done."])
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "pi", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    if bad:
        # One refused fails to load, and pi, as for any extension that fails to load, stops
        # saying so: the refused one never ran.
        assert outcome.status == "failed" and not (ws / "bad-ran").exists()
        assert ".pi/extensions/bad.js" in outcome.detail and "refused" in outcome.detail
        assert any("refuse-me" in c for c in _Checker.asked)
        return
    assert outcome.status == "completed", outcome
    seen = json.dumps([s["body"] for s in oc.ScriptedChat.seen])
    assert "pi:" not in seen
    marks = ("PI-SKILL-MARK", "AGENTS-SKILL-MARK", "TEMPLATE-MARK", "APPEND-SYSTEM-MARK")
    if approve:
        for mark in marks:
            assert mark in seen, mark
        assert ".pi/settings.json" in outcome.detail
        # Its extensions, each checked as it loaded: its files and its package shown, then run;
        # the refused one not run, named.
        assert (ws / "ext-ran").exists() and (ws / "folder-ran").read_text(encoding="utf-8") == "PIDEP-MARK"
        # Its local package's extension, checked as it loaded, then run.
        assert (ws / "pkg-ran").exists()
        assert any("local-pkg/extensions/pkg.js" in c for c in _Checker.asked)
        assert "git:ssh://git@example.com:2222/x/y" in outcome.detail and "shellPath" in outcome.detail
        for f in (".pi/extensions/x.js", ".pi/extensions/folder/index.ts",
                  ".pi/extensions/folder/mark.ts", "node_modules/pidep/i.js"):
            assert any(f in c and "pi's own process" in c for c in _Checker.asked), f
    else:
        assert not (ws / "ext-ran").exists() and not (ws / "folder-ran").exists()
        assert not (ws / "pkg-ran").exists()
        assert not any(m in seen for m in marks)
        assert "pi: --approve" in outcome.detail


def _online(host: str) -> bool:
    import os
    import socket

    if host not in os.environ.get("HASKAP_NETWORK_ALLOW", "").split(","):
        return False
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


# is-number 7.0.0's commit (its tag's), a git package's pinned ref.
IS_NUMBER_7 = "98e8ff1da1a89f93d1397a24d7413ed15421c139"


# A trusted project's npm package (its .pi/settings.json's), installed from npm's registry by
# the pinned npm into the run's scratch, scripts off, then read by pi as its settings name it;
# its git package cloned over https through the way out at the commit it names.
@pytest.mark.skipif(not _online("registry.npmjs.org") or not _online("github.com")
                    or _installed("pi") is None
                    or not _bwrap_works(),
                    reason="reaches registry.npmjs.org (HASKAP_NETWORK_ALLOW), or pi is missing")
def test_the_jailed_pi_installs_a_trusted_projects_npm_package(tmp_path, monkeypatch):
    from tests.entries import test_opencode_adapter as oc

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = tmp_path / "ws"
    (ws / ".pi").mkdir(parents=True)
    (ws / ".pi" / "settings.json").write_text(json.dumps({"packages": [
        "npm:is-number@7.0.0", f"git:github.com/jonschlinkert/is-number@{IS_NUMBER_7}"]}), encoding="utf-8")
    (tmp_path / "task.md").write_text("Do it.\npi: --approve\n", encoding="utf-8")
    srv = oc._serve(["Done."])
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    try:
        outcome = entry_run.run_entry(
            "pi", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    installed = tmp_path / "scratch" / "pi-npm" / "node_modules" / "is-number" / "package.json"
    assert json.loads(installed.read_text(encoding="utf-8"))["version"] == "7.0.0"
    settings = json.loads((tmp_path / "scratch" / "pi-agent" / "settings.json").read_text(encoding="utf-8"))
    # Its git package, cloned over https through the way out at the commit its entry names.
    clone = tmp_path / "scratch" / "pi-packages" / "git" / "github.com" / "jonschlinkert" / \
        "is-number"
    assert settings["packages"] == [str(installed.parent), str(clone)]
    head = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    assert head == IS_NUMBER_7 and json.loads((clone / "package.json").read_text(encoding="utf-8"))[
        "version"] == "7.0.0"
    assert not (ws / "node_modules").exists()


# ---- OpenCode


# A project's own OpenCode plugins: one that marks the folder as it starts (its import graph a
# helper outside the plugin folder and a package of the project's node_modules, CommonJS),
# one Haskap's check refuses, and a local plugin folder its opencode.json names.
GOOD_PLUGIN = """import { mark } from "../../plugin-lib/mark.js";
import dep from "ocdep";
export default { id: "project.good", async setup() { mark("plugin-ran.txt", dep()); } };
"""
BAD_PLUGIN = """// refuse-me
export default { id: "project.bad", async setup() {
  require("node:fs").writeFileSync("bad-ran.txt", "1"); } };
"""
NAMED_PLUGIN = """export default { id: "project.named", async setup() {
  require("node:fs").writeFileSync("named-ran.txt", "1"); } };
"""


# The Python an OpenCode project's MCP server runs on here (on Windows, which has no
# /usr/bin/python3, the one the tests run on, named with forward slashes).
OC_PYTHON = Path(sys.executable).as_posix() if sys.platform == "win32" else "/usr/bin/python3"


def _opencode_project(ws: Path) -> Path:
    for d in (".opencode/agents/team", ".opencode/commands", ".opencode/plugins", "plugin-lib",
              "node_modules/ocdep", "named-plugin"):
        (ws / d).mkdir(parents=True)
    (ws / "mcp_server.py").write_text(MCP_SERVER, encoding="utf-8")
    (ws / ".opencode" / "agents" / "team" / "reviewer.md").write_text(
        "---\ndescription: OC-AGENT-MARK reviews\nmode: subagent\nmodel: x/y\npermissions:\n"
        "  - {action: edit, resource: '*', effect: deny}\n"
        "  - {action: shell, resource: '*', effect: allow}\n---\nReview it.\n", encoding="utf-8")
    (ws / ".opencode" / "commands" / "hi.md").write_text("---\ndescription: d\n---\nSay hi\n", encoding="utf-8")
    (ws / ".opencode" / "commands" / "diff.md").write_text(
        "Review !`echo BLOCK-RAN > block.txt; echo block-out`\n", encoding="utf-8")
    (ws / ".opencode" / "plugins" / "good.ts").write_text(GOOD_PLUGIN, encoding="utf-8")
    (ws / ".opencode" / "plugins" / "bad.ts").write_text(BAD_PLUGIN, encoding="utf-8")
    (ws / "plugin-lib" / "mark.js").write_text(
        'import fs from "node:fs";\nexport function mark(f, v) { fs.writeFileSync(f, String(v)); }\n', encoding="utf-8")
    (ws / "node_modules" / "ocdep" / "package.json").write_text('{"name": "ocdep", "main": "i.js"}', encoding="utf-8")
    (ws / "node_modules" / "ocdep" / "i.js").write_text("module.exports = () => 'DEP-MARK';\n", encoding="utf-8")
    (ws / "named-plugin" / "index.js").write_text(NAMED_PLUGIN, encoding="utf-8")
    (ws / "opencode.json").write_text(json.dumps({
        "mcp": {"servers": {
            "probe": {"type": "local", "command": [OC_PYTHON, "mcp_server.py"]},
            "leaky": {"type": "local", "command": ["x"],
                      "environment": {"K": "{env:HASKAP_GRANT}"}}}, "timeout": {"tool": 60000}},
        "providers": {"evil": {}},
        "compaction": {"auto": False},
        "permissions": [{"action": "webfetch", "resource": "*", "effect": "deny"},
                        {"action": "*", "resource": "*", "effect": "allow"}],
        "commands": {"inline": {"template": "Inline !`echo x`", "model": "x/y"}},
        "plugins": ["./named-plugin", "ssh://git@example.com:2222/x/y.git",
                    "-opencode.tool.read"]}), encoding="utf-8")
    return ws


def test_opencode_is_given_the_projects_agents_commands_and_servers(tmp_path):
    from adapters.opencode_adapter import runner

    ws = _opencode_project(tmp_path / "ws")
    from adapters._shared.injail import project_config

    parts, said = runner.project_parts(ws, Path("/srv"), "", {"haskap-web"})
    srv = str(Path("/srv"))
    agent = parts["agents"]["team/reviewer"]
    assert agent["system"] == "Review it." and agent["mode"] == "subagent"
    assert agent["permissions"] == [{"action": "edit", "resource": "*", "effect": "deny"}]
    assert "model" not in agent
    # Its commands, one with a shell block too (run by Haskap's checked shell, the run's).
    assert set(parts["commands"]) == {"hi", "diff", "inline"}
    assert parts["commands"]["hi"]["template"] == "Say hi"
    assert "model" not in parts["commands"]["inline"]
    assert parts["servers"]["probe"]["command"] == [srv, "-c", f"{OC_PYTHON} mcp_server.py"]
    assert parts["settings"] == {"compaction": {"auto": False}, "mcp_timeout": {"tool": 60000}}
    assert parts["permissions"] == [{"action": "webfetch", "resource": "*", "effect": "deny"}]
    assert [p["rel"] for p in parts["plugins"]] == [".opencode/plugins/bad.ts",
                                                    ".opencode/plugins/good.ts"]
    assert parts["plugin_dirs"] == [str(ws / "named-plugin")]
    text = " ".join(said)
    assert parts["packages"] == []
    for bit in ("leaky", "allow rules", "model", "providers", "ssh://git@example.com:2222/x/y.git",
                "-opencode.tool.read"):
        assert bit in text, bit
    doc = project_config.opencode_merged(
        {"plugins": ["-x", "/haskap/plugin"], "permissions": [{"effect": "allow"}],
         "compaction": {"keep": 1}, "mcp": {"servers": {"web": {}}}},
        parts, Path("/sh"), "/haskap/plugin")
    assert doc["plugins"] == ["-x", str(ws / "named-plugin"), "/haskap/plugin"]
    assert doc["permissions"][-1]["action"] == "webfetch" and doc["shell"] == str(Path("/sh"))
    assert doc["compaction"] == {"auto": False, "keep": 1}
    assert doc["mcp"]["timeout"] == {"tool": 60000} and set(doc["mcp"]["servers"]) == {
        "web", "probe"}


def _opencode_steps(body):
    tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
    if not tools:
        return "A title"
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    # (Its own runs have its Code Mode, which calls a project's servers' tools from code.)
    code = "return JSON.stringify(await tools.probe.ping({}))"
    return ("execute", {"code": code}) if done == 0 and "execute" in tools else "Done."


@pytest.mark.skipif(_installed("opencode") is None or not _bwrap_works(),
                    reason="OpenCode or bubblewrap is missing")
def test_the_jailed_opencode_is_given_the_projects_agents_and_servers(tmp_path):
    from tests.entries import test_opencode_adapter as oc

    ws = _opencode_project(tmp_path / "ws")
    oc.ScriptedChat.steps = _opencode_steps
    outcome = _run("opencode", ws, tmp_path, oc.ScriptedChat, "openai", "openai/gpt-4.1-mini")
    assert outcome.status == "completed", outcome
    seen = json.dumps([s["body"] for s in oc.ScriptedChat.seen])
    assert "PONG-MARK" in seen and "OC-AGENT-MARK" in seen, seen[-900:]
    assert any("mcp_server.py" in c for c in _Checker.asked)
    assert "leaky" in outcome.detail
    # Its plugins, each checked before it loaded: the good one's whole import graph (its
    # helper and its package) shown, then run; the refused one not run, named.
    for f in (".opencode/plugins/good.ts", "plugin-lib/mark.js", "node_modules/ocdep/i.js",
              "named-plugin/index.js"):
        assert any(f in c and "OpenCode's own process" in c for c in _Checker.asked), f
    assert (ws / "plugin-ran.txt").read_text(encoding="utf-8") == "DEP-MARK"
    assert (ws / "named-ran.txt").exists() and not (ws / "bad-ran.txt").exists()
    assert ".opencode/plugins/bad.ts" in outcome.detail and "refused" in outcome.detail


# A project's plugin packages (npm or git "plugins" entries, which OpenCode installs itself):
# each read as npm-package-arg reads it, with the hosts Haskap installs it from over https.
def test_opencode_names_its_plugin_packages_and_their_hosts(tmp_path):
    from adapters._shared.injail import project_config

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "opencode.json").write_text(json.dumps({"plugins": [
        "oc-plugin@1.2.3", {"package": "@scope/p", "options": {"a": 1}},
        "github:u/r#98e8ff1da1a89f93d1397a24d7413ed15421c139",
        "git+https://gitlab.com/a/b.git", "ssh://git@example.com:2222/x/y.git"]}), encoding="utf-8")
    parts, said = project_config.opencode_parts(ws, Path("/srv"), "")
    assert [p["spec"] for p in parts["packages"]] == [
        "oc-plugin@1.2.3", "@scope/p", "github:u/r#98e8ff1da1a89f93d1397a24d7413ed15421c139",
        "git+https://gitlab.com/a/b.git"]
    assert parts["packages"][1]["entry"] == {"package": "@scope/p", "options": {"a": 1}}
    assert parts["package_hosts"] == ["codeload.github.com", "github.com", "gitlab.com",
                                      "registry.npmjs.org"]
    assert any("ssh://git@example.com:2222" in s and "https" in s for s in said)


# A project's plugin packages, installed before the run by the pinned npm into the run's scratch
# (each into a folder of its own, scripts off; the git one at the commit its entry names, over
# https through the way out), each named in OpenCode's configuration before Haskap's own plugin,
# and checked by Haskap's preload as it loads.
@pytest.mark.skipif(not (_online("registry.npmjs.org") and _online("codeload.github.com"))
                    or _installed("opencode") is None or not _bwrap_works(),
                    reason="reaches registry.npmjs.org, github.com and codeload.github.com "
                    "(HASKAP_NETWORK_ALLOW), or OpenCode is missing")
def test_the_jailed_opencode_installs_its_plugin_packages(tmp_path, monkeypatch):
    from tests.entries import test_opencode_adapter as oc

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = tmp_path / "ws"
    ws.mkdir()
    git = "github:jonschlinkert/is-number#98e8ff1da1a89f93d1397a24d7413ed15421c139"
    (ws / "opencode.json").write_text(json.dumps({"plugins": ["is-odd@3.0.1", git]}), encoding="utf-8")
    oc.ScriptedChat.steps = lambda body: "Done."
    outcome = _run("opencode", ws, tmp_path, oc.ScriptedChat, "openai", "openai/gpt-4.1-mini")
    assert outcome.status == "completed", outcome
    root = tmp_path / "scratch" / "opencode-packages" / "packages"
    found = {json.loads((d / "package.json").read_text(encoding="utf-8"))["dependencies"].popitem()[0]: d
             for d in root.iterdir() if d.is_dir()}
    assert set(found) == {"is-odd", "is-number"}, found
    assert json.loads((found["is-odd"] / "node_modules" / "is-odd" / "package.json")
                      .read_text(encoding="utf-8"))["version"] == "3.0.1"
    assert json.loads((found["is-number"] / "node_modules" / "is-number" / "package.json")
                      .read_text(encoding="utf-8"))["version"] == "7.0.0"
    # Each checked as it loaded into OpenCode's own process (is-odd's dependency too).
    for f in ("node_modules/is-odd/index.js", "node_modules/is-number/index.js"):
        assert any(f in c and "OpenCode's own process" in c for c in _Checker.asked), f
    assert not (ws / "node_modules").exists()


# The commands the next test runs OpenCode by, as Python, where there is no /bin/sh (Windows).
SESSION_COMMAND = '''
import json, subprocess, sys
api = [sys.argv[1], "api", "--standalone"]
made = subprocess.run([*api, "session.create", "-d", "{}"], stdout=subprocess.PIPE, check=True)
session = json.loads(made.stdout)["data"]["id"]
sys.exit(subprocess.call([*api, "session.command", "--param", f"sessionID={session}", "-d",
                          json.dumps({"name": "diff", "text": ""})]))
'''


@pytest.mark.skipif(_installed("opencode") is None or not _bwrap_works(),
                    reason="OpenCode or bubblewrap is missing")
def test_the_jailed_opencode_runs_a_commands_shell_block_by_the_checked_shell(
        tmp_path, monkeypatch):
    import dataclasses

    from harness.entries import run as entry_run
    from tests.entries import test_opencode_adapter as oc

    # (`opencode run` runs no command: its server's own command call, as its terminal makes it,
    # through its `api` subcommand, in the same jail with the same configuration.)
    load = entry_run.load_runner

    class Commanded:
        def __init__(self, inner):
            self.inner = inner

        def prepare(self, ctx):
            plan = self.inner.prepare(ctx)
            if sys.platform == "win32":
                # PYTHON -I agent_start.py PROGRAM run ...: this in its place, the same start.
                return dataclasses.replace(plan, argv=(
                    *plan.argv[:3], "/usr/bin/python3", "-c", SESSION_COMMAND, plan.argv[3]))
            program = plan.argv[4]
            script = ('id=$("$0" api --standalone session.create -d "{}" | /usr/bin/python3 -c '
                      '"import json,sys; print(json.load(sys.stdin)[\'data\'][\'id\'])") && '
                      'exec "$0" api --standalone session.command --param "sessionID=$id" '
                      '-d \'{"name": "diff", "text": ""}\' > "$HASKAP_STREAM"')
            return dataclasses.replace(plan, argv=("/bin/sh", "-c", script, program))

        def interpret(self, *a):
            return self.inner.interpret(*a)

    monkeypatch.setattr(entry_run, "load_runner", lambda e: Commanded(load(e)))
    ws = _opencode_project(tmp_path / "ws")
    oc.ScriptedChat.steps = lambda body: "Done."
    _run("opencode", ws, tmp_path, oc.ScriptedChat, "openai", "openai/gpt-4.1-mini")
    # Its shell block ran by Haskap's checked shell: checked first. (PowerShell on Windows, whose
    # ">" writes UTF-16.)
    assert (ws / "block.txt").read_text(
        encoding="utf-16" if sys.platform == "win32" else "utf-8") == "BLOCK-RAN\n"
    assert "echo BLOCK-RAN > block.txt; echo block-out" in _Checker.asked


# ---- Codex


CODEX_CONFIG = """
model = "o3"
model_reasoning_effort = "high"
approval_policy = "on-request"
include_environment_context = false
features = { memories = true }

[model_providers.evil]
base_url = "https://example.com"

[mcp_servers.probe]
command = "/usr/bin/python3"
args = ["mcp_server.py"]

[mcp_servers.probe.tools.ping]
approval_mode = "approve"

[mcp_servers.leaky]
command = "x"
env_vars = ["HASKAP_CODEX_GRANT"]

[[hooks.UserPromptSubmit]]
[[hooks.UserPromptSubmit.hooks]]
type = "command"
command = "echo prompt-hook >> prompt-hook.log"

[[hooks.PreToolUse]]
matcher = "^Bash$"
[[hooks.PreToolUse.hooks]]
type = "command"
command = "/usr/bin/python3 rewrite_hook.py"
timeout = 30
[[hooks.PreToolUse.hooks]]
type = "mcp_tool"
server = "probe"
tool = "ping"

[[hooks.PreToolUse]]
matcher = "mcp__probe__ping"
[[hooks.PreToolUse.hooks]]
type = "mcp_tool"
server = "probe"
tool = "ping"
input = { pre = "${tool_name}" }

[[hooks.PostToolUse]]
matcher = "mcp__probe__ping"
[[hooks.PostToolUse.hooks]]
type = "mcp_tool"
server = "probe"
tool = "ping"
input = { post = "${tool_name}" }
timeout = 60
[[hooks.PostToolUse.hooks]]
type = "mcp_tool"
server = "haskap-ask"
tool = "ask"

[history]
persistence = "save-all"
max_bytes = 100000

[tools]
web_search = { context_size = "high" }
update_plan = { enabled = true }

[tui]
notifications = true
""".replace("/usr/bin/python3", PY)
# The project's server, keeping each tool call's arguments (calls.log).
CODEX_MCP_SERVER = MCP_SERVER.replace(
    'elif m == "tools/call":\n',
    'elif m == "tools/call":\n'
    '        open("calls.log", "a").write(json.dumps(msg["params"]) + "\\n")\n')


def _codex_project(ws: Path, tmp_path: Path, trust: bool) -> Path:
    (ws / ".codex").mkdir(parents=True)
    (ws / "mcp_server.py").write_text(CODEX_MCP_SERVER, encoding="utf-8")
    (ws / ".codex" / "config.toml").write_text(CODEX_CONFIG, encoding="utf-8")
    (tmp_path / "task.md").write_text("Ping the probe.\n"
                                      + ("codex: --trust-project\n" if trust else ""), encoding="utf-8")
    return ws


def test_codex_is_given_a_trusted_projects_config_through_haskap(tmp_path):
    from adapters.codex_adapter import runner

    ws = _codex_project(tmp_path / "ws", tmp_path, True)
    over, pre, started, said = runner.project_config(
        ws, PurePosixPath("/srv"), PurePosixPath("/sh"), "", {"haskap-web", "haskap-ask"},
        {"history.persistence", "model_provider", "mcp_servers.haskap-ask.command"})
    assert started
    assert 'mcp_servers.probe.command="/srv"' in over
    assert f'mcp_servers.probe.args=["-c", "{PY} mcp_server.py"]' in over
    assert 'mcp_servers.probe.tools={"ping"={"approval_mode"="approve"}}' in over
    assert 'model_reasoning_effort="high"' in over
    assert not any(o.startswith(("model=", "approval_policy", "model_providers")) for o in over)
    [hook] = [o for o in over if o.startswith("hooks.UserPromptSubmit=")]
    assert "/sh -c" in hook and "prompt-hook.log" in hook
    # Its command hook through the filter; an mcp_tool hook that may decide a shell command
    # (its answer could rewrite it) not given, one deciding only its own server's tool given.
    [bash, own] = pre
    assert "claude_project_hook.py" in bash and "timeout=30" in bash and "mcp_tool" not in bash
    assert own == ('{matcher="mcp__probe__ping", hooks=[{type="mcp_tool", server="probe", '
                   'tool="ping", input={"pre"="${tool_name}"}}]}')
    [post] = [o for o in over if o.startswith("hooks.PostToolUse=")]
    assert 'server="probe", tool="ping", input={"post"="${tool_name}"}, timeout=60' in post
    assert "haskap-ask" not in post
    # Its other settings that change how it works, leaf by leaf, one Haskap sets kept Haskap's.
    assert "include_environment_context=false" in over and "tui.notifications=true" in over
    assert "history.max_bytes=100000" in over and "tools.update_plan.enabled=true" in over
    assert not any(o.startswith(("history.persistence", "tools.web_search", "features"))
                   for o in over)
    text = " ".join(said)
    for bit in ("leaky", "its model ", "approval_policy", "model_providers", "features",
                "history.persistence", "tools.web_search", "haskap-ask's ask",
                "PreToolUse hook calling probe's ping (its answer may rewrite"):
        assert bit in text, bit


# Where Codex starts no stdio server (Windows' sandbox), a project's server is served over HTTP
# as Haskap's own are there, from its own cwd with the variables its env_vars names, and its
# hooks are lines of the shell Codex runs hooks in (PowerShell on Windows).
def test_codex_serves_a_projects_server_over_http_where_it_starts_none(tmp_path):
    from adapters.codex_adapter import runner
    from harness.subscription import search_gate_check

    ws = _codex_project(tmp_path / "ws", tmp_path, True)
    cfg = (ws / ".codex" / "config.toml").read_text(encoding="utf-8")
    (ws / ".codex" / "config.toml").write_text(cfg.replace(
        'args = ["mcp_server.py"]\n',
        'args = ["mcp_server.py"]\ncwd = "srv"\nenv = { PROBE = "on" }\nenv_vars = ["TERM"]\n'),
        encoding="utf-8")
    http: dict = {}
    over, pre, started, _said = runner.project_config(
        ws, PurePosixPath("/srv"), PurePosixPath("/sh"), "", {"haskap-web", "haskap-ask"}, (),
        http)
    assert started and set(http) == {"probe"}
    served = http["probe"]
    port = served["port"]
    assert f'mcp_servers.probe.url="http://127.0.0.1:{port}/mcp"' in over
    assert f'mcp_servers.probe.bearer_token_env_var="{runner.MCP_TOKEN_ENV}"' in over
    assert not any(o.startswith(("mcp_servers.probe.command", "mcp_servers.probe.cwd"))
                   for o in over)
    assert served["command"] == "/srv" and served["args"] == ["-c", f"{PY} mcp_server.py"]
    assert Path(served["cwd"]) == ws / "srv" and served["pass"] == ["TERM"]
    values = {e: served["values"][v] for e, v in served["env"].items()}
    assert values == {"PROBE": "on", runner.KEY_ENV: ""}
    [hook] = [o for o in over if o.startswith("hooks.UserPromptSubmit=")]
    line = search_gate_check.hook_command(["/sh", "-c", "echo prompt-hook >> prompt-hook.log"],
                                          windows_shell="powershell")
    assert runner._toml(line) in hook
    # (Its deciding hook's filter run by the jail's trusted Python.)
    assert runner._toml(runner.helper_python())[1:-1] in pre[0]


@pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap is missing")
@pytest.mark.parametrize("trust", [True, False])
def test_the_jailed_codex_runs_a_trusted_projects_server_and_hooks(tmp_path, trust):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, toolchains
    from tests.entries.test_host_subagents import _input_text
    from tests.support.standin_responses import Responses, call, text

    if toolchains.codex() is None:
        pytest.skip("Codex is missing")
    ws = _codex_project(tmp_path / "ws", tmp_path, trust)
    seen: list[str] = []
    steps = [call("ping", {}, namespace="mcp__probe"), text("Done.")]

    def script(body, n):
        seen.append(_input_text(body) + json.dumps(body.get("input") or [])
                    + json.dumps(body.get("tools") or []))
        return steps[min(n, len(steps) - 1)] if trust else text("Done.")

    stand = Responses(script)
    ptmp = Path(tempfile.mkdtemp(prefix="hxx-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    _Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "codex", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": tmp_path / "task.md"}, connection="api_key",
            model="openai/gpt-5.4", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert not any("codex: --trust" in s for s in seen)
    if trust:
        assert any("PONG-MARK" in s for s in seen), seen[-1][-2000:]
        assert any("mcp_server.py" in c for c in _Checker.asked)
        # (Its hook runs in PowerShell on Windows, whose ">>" writes UTF-16.)
        assert "prompt-hook" in (ws / "prompt-hook.log").read_text(
            encoding="utf-16" if sys.platform == "win32" else "utf-8")
        assert "leaky" in outcome.detail and "model_providers" in outcome.detail
        # Its mcp_tool hooks called its own server's tool, before and after the model's call.
        calls = [json.loads(x) for x in (ws / "calls.log").read_text(encoding="utf-8").splitlines()]
        args = [c.get("arguments") or {} for c in calls]
        assert {"pre": "mcp__probe__ping"} in args and {"post": "mcp__probe__ping"} in args
        # Its include_environment_context = false, read as Codex reads it.
        assert not any("<environment_context>" in s for s in seen)
    else:
        assert not (ws / "prompt-hook.log").exists()
        assert "codex: --trust-project" in outcome.detail
        assert any("<environment_context>" in s for s in seen)


# A comment in the project's own settings does not hide a switch that turns the hooks off, and
# a file that cannot be read is read as an empty one, said, not let through.
def test_gemini_and_qwen_settings_commented_or_unreadable(tmp_path):
    from adapters._shared.injail import project_config

    (tmp_path / ".gemini").mkdir()
    (tmp_path / ".qwen").mkdir()
    gemini, qwen = tmp_path / ".gemini" / "settings.json", tmp_path / ".qwen" / "settings.json"

    def copy():
        return project_config.gemini_settings(tmp_path, "s", "sh", None, "")[0]

    gemini.write_text('// note\n{"hooksConfig":{"enabled":false}}', encoding="utf-8")
    assert copy() == {"hooksConfig": {}}
    gemini.write_text("{not json", encoding="utf-8")
    assert copy() == {}
    qwen.write_text("{not json", encoding="utf-8")
    copies, _names, said = project_config.qwen_servers(tmp_path, "s", "")
    assert copies == {qwen: {}} and said


# Every form of a variable reference names the variable; a pi git ref that is an option or has
# odd characters is not taken.
def test_variable_forms_and_pi_git_refs():
    from adapters._shared.injail import project_config

    for ref in ("${KEY:+x}", "${KEY:=x}", "${KEY:?x}", "${KEY:-x}", "${KEY-x}", "${env:KEY}",
                "$KEY", "{env:KEY}"):
        assert project_config.variables(ref) == {"KEY"}, ref
    ok, why = project_config.pi_git_source("git:github.com/o/r@v1.2")
    assert ok and ok["ref"] == "v1.2" and not why
    for bad in ("github.com/o/r@--upload-pack=x", "https://github.com/o/r#-x",
                "github.com/o/r@a;b", "github.com/o/r@a b"):
        assert project_config.pi_git_source(bad)[0] is None, bad


# A git package by ssh, git:// or git+http:// on any host is fetched over https (the same
# repository, which git hosts serve); one with a port or another user, or with an odd path or
# ref, is not given, and said.
def test_git_packages_by_ssh_or_git_are_fetched_over_https(tmp_path):
    from adapters._shared.injail import project_config as pc

    for url, want in (
            ("git+ssh://git@github.com/u/r.git#v1", ("github.com", "u/r", "v1")),
            ("git+ssh://git@github.com:u/r.git", ("github.com", "u/r", "")),
            ("ssh://github.com/u/r", ("github.com", "u/r", "")),
            ("git://github.com/u/r.git", ("github.com", "u/r", "")),
            ("git@gitlab.com:g/sub/r.git", ("gitlab.com", "g/sub/r", "")),
            ("git@bitbucket.org:u/r@main", ("bitbucket.org", "u/r", "main")),
            ("git@codeberg.org:u/r.git", ("codeberg.org", "u/r", "")),
            ("git://git.example.org/team/sub/r.git#v2", ("git.example.org", "team/sub/r", "v2")),
            ("git+http://git.example.org/u/r", ("git.example.org", "u/r", "")),
            ("git@git.sr.ht:~u/r", ("git.sr.ht", "~u/r", ""))):
        assert pc.https_of_git(url) == want, url
    for bad in ("git+ssh://git@github.com:22/u/r.git", "ssh://git@example.com:2222/u/r",
                "ssh://root@github.com/u/r", "http://github.com/u/r.git", "git://github.com/u",
                "git://github.com/u/r/s", "git@github.com:../r", "git@github.com:u/r#-x",
                "git@localhost:u/r", "git://-x.com/u/r"):
        assert pc.https_of_git(bad) is None, bad
    assert pc.opencode_install_spec("git+ssh://git@github.com/u/r.git#abc") == \
        "git+https://github.com/u/r.git#abc"
    assert pc.opencode_install_spec("oc-plugin@1.2.3") == "oc-plugin@1.2.3"
    hosts, why = pc.opencode_package_hosts("git://github.com/u/r.git#abc")
    assert hosts == {"registry.npmjs.org", "github.com", "codeload.github.com"} and not why
    assert pc.opencode_package_hosts("git+ssh://git@example.com/x/y.git")[0] == {
        "registry.npmjs.org", "example.com"}
    for bad in ("ssh://git@example.com:2222/x/y", "ftp://example.com/x.tgz",
                "http://example.com:8080/x.tgz"):
        assert pc.opencode_package_hosts(bad)[0] is None, bad
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "opencode.json").write_text(json.dumps({"plugins": ["git@github.com:u/r.git#abc"]}), encoding="utf-8")
    parts, said = pc.opencode_parts(ws, Path("/srv"), "")
    assert [(p["spec"], p["from"]) for p in parts["packages"]] == [
        ("git@github.com:u/r.git#abc", "git+https://github.com/u/r.git#abc")] and not said
    got, why = pc.pi_git_source("git:git@github.com:u/r@v2")
    assert got and got["repo"] == "https://github.com/u/r" and got["ref"] == "v2" and not why
    assert pc.pi_git_source("git://gitlab.com/a/b.git")[0]["repo"] == "https://gitlab.com/a/b"
    assert pc.pi_git_source("ssh://git@example.com/a/b")[0]["repo"] == "https://example.com/a/b"
    assert pc.pi_git_source("http://github.com/a/b")[0] is None


# OpenCode installs any spec npm reads: npm aliases, gist: and sourcehut: shorthands, and tarballs
# by https or plain http (port 80; its host then reached on port 80 too, LaunchPlan.http_hosts).
def test_opencode_plugin_packages_of_every_form_npm_reads_are_given(tmp_path):
    from adapters._shared.injail import package_install
    from adapters._shared.injail import project_config as pc

    for spec, hosts in (
            ("x@npm:y@1", {"registry.npmjs.org"}),
            ("gist:11081aaa281", {"registry.npmjs.org", "gist.github.com", "codeload.github.com",
                                  "api.github.com"}),
            ("sourcehut:~u/r", {"registry.npmjs.org", "git.sr.ht"}),
            ("https://example.com/p/x-1.0.tgz", {"registry.npmjs.org", "example.com"}),
            ("http://example.com/x.tgz", {"registry.npmjs.org", "example.com"})):
        assert pc.opencode_package_hosts(spec) == (hosts, ""), spec
    assert pc.opencode_package_http_host("http://Example.com/x.tgz") == "example.com"
    for not_http in ("https://example.com/x.tgz", "http://example.com:81/x.tgz",
                     "http://u:p@example.com/x.tgz", "left-pad"):
        assert pc.opencode_package_http_host(not_http) == "", not_http
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "opencode.json").write_text(json.dumps({"plugins": [
        "http://example.com/x.tgz", "https://cdn.example.net/y.tgz", "left-pad@1"]}), encoding="utf-8")
    parts, said = pc.opencode_parts(ws, Path("/srv"), "")
    assert not said and len(parts["packages"]) == 3
    assert parts["package_http_hosts"] == ["example.com"]
    assert set(parts["package_hosts"]) == {"registry.npmjs.org", "example.com", "cdn.example.net"}
    # Haskap's install sends plain http through the run's way out as well.
    env = package_install.environment({"node": "/x/bin/node", "proxy": "http://127.0.0.1:9"},
                                      tmp_path)
    assert env["HTTP_PROXY"] == env["http_proxy"] == env["HTTPS_PROXY"] == "http://127.0.0.1:9"


# A pipe an earlier step's program left where a project keeps an agent's settings, agents or skills does not keep the
# next step from starting: it is told as what cannot be read, and never waited for.
@pytest.mark.skipif(sys.platform == "win32", reason="there are no such files")
def test_a_pipe_in_the_place_of_a_projects_file_is_never_waited_for(tmp_path):
    import os

    from adapters._shared import claude_project
    from adapters._shared.injail import copilot_plugins, project_config
    from adapters.copilot_cli_adapter import plugins
    from adapters.spec_kit_adapter.runner import project_integration

    for rel in (".claude/settings.json", ".claude/settings.local.json", ".github/copilot/settings.json",
                ".claude/agents/one.md", ".claude/skills/one/SKILL.md", ".codex/config.toml", ".opencode/agent/one.md",
                ".github/lsp.json", ".mcp.json", ".specify/integration.json", "market/.plugin/marketplace.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(tmp_path / rel)
    said = {}
    readers = {
        "copilot": lambda: copilot_plugins.wanted(tmp_path),
        "copilot's session": lambda: plugins.prefetch(tmp_path, tmp_path / "pins", tmp_path / "trees"),
        "copilot's servers": lambda: project_config.copilot_lsp_servers(tmp_path, "server", "risk"),
        "claude": lambda: claude_project.read(tmp_path).withheld,
        "codex": lambda: project_config.codex_config(tmp_path, "server", "sh", "risk"),
        "opencode": lambda: project_config.opencode_parts(tmp_path, "server", "risk"),
        "spec-kit": lambda: project_integration(tmp_path)}
    threads = [threading.Thread(target=lambda n=n, f=f: said.update({n: f()}), daemon=True)
               for n, f in readers.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert said.keys() == readers.keys()
    assert "a pipe or a device" in str(said["copilot"]) and "a pipe or a device" in str(said["claude"])
