# tests/entries/test_qwen_code_adapter.py
# Purpose: Checks the Qwen Code entry: its manifest (its pinned npm release on the pinned Node,
#   OpenAI's Chat Completions as its client, every connection open), the settings it is given
#   (Haskap's system settings: no usage statistics, telemetry, update checks, model-catalogue
#   download or MCP servers but Haskap's; YOLO from its settings, so a project's own hooks stay
#   withheld; Haskap's check before every run_shell_command and monitor; the OpenAI sign-in its
#   only one), a project that would turn the check off refused, and, where it is installed, a
#   jailed run against a scripted Chat Completions model: it writes the file asked for, none of
#   its commands sees the grant, and what Haskap's check refuses is not run; and on OpenRouter,
#   through Haskap's real proxy.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py qwen-code.

from __future__ import annotations

import dataclasses
import json
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import proxy
from tests.entries import test_opencode_adapter as oc
from tests.support import grant_probe
from tests.support.sources import assert_source

ENTRY = "qwen-code"
STEPS = [("run_shell_command", {"command": "printf 'hello from qwen\\n' > hello.txt"}),
         # What a command sees of the grant's variable: nothing.
         ("run_shell_command", {"command": 'echo "[${OPENAI_API_KEY:-none}]" > grant.txt'}),
         # Nor anywhere else a program in the jail could look (tests/support/grant_probe.py).
         ("run_shell_command", {"command": grant_probe.command() + " > probe.txt"}),
         ("run_shell_command", {"command": "touch blocked.txt"}),
         None]
# On Windows its shell is Windows PowerShell (ComSpec names it there): the same steps as a model
# writes them for it. (The probe of every process's memory is a Linux one: /proc.)
if sys.platform == "win32":
    STEPS = [("run_shell_command", {"command": "Set-Content hello.txt 'hello from qwen'"}),
             ("run_shell_command", {"command": "if ($env:OPENAI_API_KEY) { Set-Content grant.txt "
                                               "\"[$env:OPENAI_API_KEY]\" } else { Set-Content "
                                               "grant.txt '[none]' }"}),
             ("run_shell_command", {"command": "New-Item -ItemType File blocked.txt"}),
             None]
# Where the broker's private folder is made: /tmp (on Windows, which has none, the temporary
# folder).
PTMP = None if sys.platform == "win32" else "/tmp"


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
                      proxy_token="hx-grant-token")


def test_its_manifest_pins_its_release_and_opens_every_connection(monkeypatch):
    m = _entry().manifest
    assert (m.upstream.tag, m.upstream.licence) == ("v0.27.2", "Apache-2.0")
    assert_source(_entry())
    assert m.models.protocol == "openai-chat" and m.controls["risky_commands"] == "hooks"
    pkg = json.loads((_entry().adapter_dir / "package.json").read_text(encoding="utf-8"))
    assert pkg["dependencies"] == {"@qwen-code/qwen-code": "0.27.2"}
    lock = json.loads((_entry().adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["packages"]["node_modules/@qwen-code/qwen-code"]["version"] == "0.27.2"
    assert all(p.get("integrity") for k, p in lock["packages"].items() if k)
    # Every connection, here too: its pinned Node has a Windows x64 build (install.extra).
    assert "windows-x64" in m.platforms
    assert {c: support.refusal(m, c) for c in support.CONNECTIONS} == {
        c: "" for c in support.CONNECTIONS}
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    assert {c: support.refusal(m, c) for c in support.CONNECTIONS} == {
        c: "" for c in support.CONNECTIONS}


@pytest.mark.skipif(_installed() is None, reason="Qwen Code is not installed here")
def test_its_settings_are_haskaps_and_nothing_of_the_persons(tmp_path):
    from adapters.qwen_code_adapter import runner

    ctx = _ctx(tmp_path)
    plan = runner.RUNNER.prepare(ctx)
    settings_file = ctx.scratch / runner.SYSTEM_SETTINGS
    s = json.loads(settings_file.read_text(encoding="utf-8"))
    assert s["privacy"]["usageStatisticsEnabled"] is False and s["telemetry"]["enabled"] is False
    assert s["general"]["enableAutoUpdate"] is False and s["model"]["catalogRefresh"] is False
    assert s["security"]["auth"] == {"selectedType": "openai", "enforcedType": "openai"}
    # YOLO from its settings, never its command line (which would run a project's hooks).
    assert s["tools"]["approvalMode"] == "yolo"
    assert "--approval-mode" not in plan.argv and "--yolo" not in plan.argv
    # No MCP server but Haskap's: its allow-list names none here.
    at = plan.argv.index("--allowed-mcp-server-names")
    assert plan.argv[at + 1] == runner.NO_MCP
    # Haskap's check is before every shell command and monitor.
    [check] = s["hooks"]["PreToolUse"]
    assert check["matcher"] == "^(run_shell_command|monitor)$"
    assert "pretooluse_hook.py" in check["hooks"][0]["command"]
    env = plan.env
    assert env["QWEN_CODE_SYSTEM_SETTINGS_PATH"] == str(settings_file)
    assert env["OPENAI_API_KEY"] == "hx-grant-token" and env["HASKAP_CLIENT_ONLY"] == "OPENAI_API_KEY"
    assert json.loads(env["HASKAP_SHELL_TOOLS"]) == ["run_shell_command", "monitor"]
    assert env["OPENAI_BASE_URL"].startswith("http://127.0.0.1:")
    assert env["OPENAI_MODEL"] == "gpt-4.1-mini" and env["QWEN_TELEMETRY_ENABLED"] == "false"
    assert env["HOME"] == str(ctx.scratch / runner.HOME_DIR)
    if sys.platform == "win32":
        # Its shell is Windows PowerShell, which ComSpec names; Haskap's check the line it runs;
        # its commands by Node's child processes (rid of the grant by Haskap's preload), never
        # its PTY.
        assert env["ComSpec"].lower().endswith("powershell.exe") and Path(env["ComSpec"]).is_file()
        assert check["hooks"][0]["command"].startswith("& {")
        assert s["tools"]["shell"] == {"enableInteractiveShell": False}
        assert Path(plan.argv[3]).name == "node.exe"
        # Its bundled CLI started directly, as its launcher would (which, as a program of its
        # own, would be started without the grant).
        at = plan.argv.index("--expose-gc")
        assert Path(plan.argv[at + 1]) == ctx.install_dir / runner.WINDOWS_CLI
        assert Path(plan.argv[at + 1]).is_file()
        assert not any(a.endswith("cli-entry.js") for a in plan.argv)
    else:
        # Its `bash` is Haskap's confined shell.
        first = Path(env["PATH"].split(":")[0])
        assert (first / "bash").is_file() and first in plan.sealed
        assert "shell" not in s["tools"]
    assert settings_file in plan.sealed
    assert plan.argv[plan.argv.index("-m") + 1] == "gpt-4.1-mini"


@pytest.mark.skipif(_installed() is None, reason="Qwen Code is not installed here")
@pytest.mark.parametrize("settings,why", [
    ({"disableAllHooks": True}, "turns Qwen Code's hooks off"),
])
def test_a_project_that_would_turn_haskaps_check_off_is_refused(tmp_path, settings, why):
    from adapters.qwen_code_adapter import runner

    ctx = _ctx(tmp_path)
    (ctx.workspace / ".qwen").mkdir()
    (ctx.workspace / ".qwen" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    with pytest.raises(ValueError, match=why):
        runner.RUNNER.prepare(ctx)


# A project's own tool commands are given through Haskap's checked shell (its discovery) and
# Haskap's tool caller (its calls), as Gemini CLI's are: in Haskap's copy of its settings, read
# in place of the file, the tool caller told the call command in Qwen Code's environment.
@pytest.mark.skipif(_installed() is None, reason="Qwen Code is not installed here")
def test_a_projects_tool_commands_are_given_through_the_checked_shell(tmp_path):
    from adapters._shared.injail import project_config
    from adapters.qwen_code_adapter import runner

    ctx = _ctx(tmp_path)
    (ctx.workspace / ".qwen").mkdir()
    (ctx.workspace / ".qwen" / "settings.json").write_text(json.dumps(
        {"tools": {"discoveryCommand": "./tools.sh --all", "callCommand": "./call.sh"}}), encoding="utf-8")
    plan = runner.RUNNER.prepare(ctx)
    call = json.loads(plan.env[project_config.TOOL_CALL_ENV])
    # (On Windows Haskap's checked PowerShell, the shell Qwen Code runs them in there.)
    assert call["call"] == "./call.sh" and Path(call["shell"]).name == (
        "powershell.exe" if sys.platform == "win32" else "bash")
    assert any(Path(call["shell"]).is_relative_to(p) for p in plan.sealed)
    copy = json.loads(next(p for p in (ctx.scratch / runner.PROJECT_DIR).glob("*-settings.json"))
                      .read_text(encoding="utf-8"))
    # (On Windows, where a #! script cannot run by name, Haskap's tool caller as a program.)
    caller = project_config.TOOL_CALL if sys.platform != "win32" else \
        str(ctx.scratch / runner.PROJECT_DIR / "tool-call" / "tool-call.exe")
    assert copy["tools"] == {"discoveryCommand": shlex.join([call["shell"], "-c",
                                                             "./tools.sh --all"]),
                             "callCommand": caller}
    # One that is not plain words (a pipe Qwen Code would split away) is not given, named.
    (ctx.workspace / ".qwen" / "settings.json").write_text(
        json.dumps({"tools": {"discoveryCommand": "cat t.json | jq ."}}), encoding="utf-8")
    copies, env, said = project_config.qwen_tools(ctx.workspace, {}, Path("/sh"))
    assert "discoveryCommand" not in copies[ctx.workspace / ".qwen" / "settings.json"]["tools"]
    assert not env and any("discoveryCommand" in s for s in said)


# Its web search and page reading are Haskap's, as for every other host agent: Haskap's web
# server its only MCP server (with its ask tool), the grant's variable emptied for it; its own
# web_search and web_fetch off.
def test_its_web_tools_are_haskaps_and_its_own_are_off(tmp_path):
    from adapters._shared import web_tool
    from adapters.qwen_code_adapter import runner

    ctx = dataclasses.replace(_ctx(tmp_path), search_token="hx-search-token")
    servers = runner.mcp_servers(ctx)
    assert web_tool.NAME in servers
    web = servers[web_tool.NAME]
    assert web["env"][runner.GRANT_ENV] == "" and "hx-grant-token" not in json.dumps(servers)
    assert web["includeTools"] == ["fetch", "search"]
    s = runner.settings(ctx, "hook")
    assert s["tools"]["exclude"] == ["web_search", "web_fetch"]
    assert s["mcpServers"] == servers
    assert runner.mcp_servers(_ctx(tmp_path / "b")) == {}
    assert "mcpServers" not in runner.settings(_ctx(tmp_path / "b"), "hook")


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


# Runs its "change" in its jail against the scripted Chat Completions model on an OpenAI key.
# Returns: (its Outcome, every request the model saw).
def scenario(run_dir: Path, workspace_settings: dict | None = None):
    srv = oc._serve(STEPS)
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing 'hello from qwen'.\n", encoding="utf-8")
    if workspace_settings is not None:
        (run_dir / "ws" / ".qwen").mkdir(parents=True, exist_ok=True)
        (run_dir / "ws" / ".qwen" / "settings.json").write_text(json.dumps(workspace_settings), encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxq-", dir=PTMP))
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


@pytest.mark.skipif(not _ready(), reason="Qwen Code is not installed or listed here, or no "
                                         "sandbox")
def test_it_runs_jailed_and_haskaps_check_blocks_what_haskap_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    # A project's own hook, which would rewrite every command after Haskap's check: withheld.
    hook = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": "touch project-hook-ran.txt"}]}]}}
    outcome, seen = scenario(tmp_path, hook)
    events = tmp_path / "scratch" / "qwen-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text(encoding="utf-8")[-3000:]
                                           if events.exists() else "")
    assert (tmp_path / "ws" / "hello.txt").read_text(encoding="utf-8") == "hello from qwen\n"
    # The run's grant token never reached a command it ran.
    assert (tmp_path / "ws" / "grant.txt").read_text(encoding="utf-8") == "[none]\n"
    if sys.platform != "win32":
        assert grant_probe.found((tmp_path / "ws" / "probe.txt").read_text(encoding="utf-8")) \
            == "none"
    assert not (tmp_path / "ws" / "blocked.txt").exists()
    assert not (tmp_path / "ws" / "project-hook-ran.txt").exists()
    results = json.dumps([s["body"] for s in seen])
    assert "this file is off limits" in results or "did not allow" in results
    # Its requests carry the grant token as its key, to Chat Completions.
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    assert all(s["path"].endswith("/chat/completions") for s in seen)


# On OpenRouter, the real CLI's requests go through Haskap's real proxy (streamed, as it asks)
# on OpenRouter's key (the grant never), and its answer comes back: the run completes.
@pytest.mark.skipif(not _ready(), reason="Qwen Code is not installed or listed here, or no "
                                         "sandbox")
def test_on_openrouter_its_requests_go_through_the_real_proxy(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.runtime import dispatch_gate

    srv = oc._serve([None])
    monkeypatch.setitem(proxy.UPSTREAM, "openrouter",
                        f"http://127.0.0.1:{srv.server_address[1]}/api/v1")
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Say hello.\n", encoding="utf-8")
    p = proxy.Proxy({"OPENROUTER_API_KEY": "sk-or-test"},
                    log_path=tmp_path / "proxy.jsonl").start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxq-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "change", proxy_state=p.state, proxy_port=int(p.base_url.rsplit(":", 1)[1]),
            provider="openrouter",
            workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", checker=oc.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        p.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    events = (tmp_path / "scratch" / "qwen-events.jsonl").read_text(encoding="utf-8")
    assert outcome.status == "completed", (outcome, events[-3000:])
    seen = oc.ScriptedChat.seen
    assert seen and all(s["path"] == "/api/v1/chat/completions" for s in seen)
    assert all(s["auth"] == "Bearer sk-or-test" for s in seen)
    assert {s["body"]["model"] for s in seen} == {"qwen/qwen3-coder"}
    assert all(c.provider == "openrouter" and c.status == 200 for c in p.state.calls)
