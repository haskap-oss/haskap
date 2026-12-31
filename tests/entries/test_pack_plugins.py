# tests/entries/test_pack_plugins.py
# Purpose: Checks a skill pack of several Claude Code plugins (manifest pack.plugins,
#   harness.entries.packs.pack_plugins), Trail of Bits Skills': each of its 47 plugins read
#   from the pinned source under its own name, sound (agents, slash commands, hooks, Workflow
#   scripts); Claude Code given one plugin folder each, as its marketplace installs it, with
#   its skills, agents, commands, Workflow scripts (the Workflow tool allowed, every agent a
#   script starts on the run's model) and hooks, each command hook run through Haskap's
#   command check first (adapters/_shared/injail/hook_check.py; on Windows its Windows form,
#   windows_hook_check.py, which runs the hook's line in BusyBox's sh); Codex given the agents as
#   agent roles and OpenCode as agents, with its commands; and, with the pinned Claude Code
#   installed, a jailed run against a stand-in that lists every command and agent in its init,
#   runs gh-cli's hooks through the check and starts one of fp-check's agents as shipped.
#   And a plugin's commands and agents read as Claude Code reads them (commands in sub-folders,
#   a command's name, an agent whose front matter does not parse).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, manifest, packs, registry
from harness.paths import harness_root
from tests.entries.test_skill_packs import _claude_plan, _ctx, _flag

ID = "trail-of-bits-skills"
SHARED = harness_root() / "adapters" / "_shared" / "injail"
HOOK_CHECK = SHARED / "hook_check.py"
WINDOWS_HOOK_CHECK = SHARED / "windows_hook_check.py"


# Returns: Why a plugin hook cannot run on this computer ("" when it can): on Windows its line
#   runs in the pinned BusyBox's sh.
def _no_hook_shell() -> str:
    from harness.runtime import toolchains

    if sys.platform == "win32" and toolchains.busybox() is None:
        return "BusyBox, the shell a plugin hook runs in on Windows, is not installed"
    return ""


NEEDS_HOOK_SHELL = pytest.mark.skipif(bool(_no_hook_shell()), reason=_no_hook_shell() or "ready")
COMMANDS = {"burpsuite-project-parser:burp-search", "constant-time-analysis:ct-check",
            "differential-review:diff-review", "entry-point-analyzer:entry-points",
            "firebase-apk-scanner:scan-apk", "git-cleanup:git-cleanup",
            "insecure-defaults:audit", "semgrep-rule-creator:semgrep-rule"}


def _entry():
    return registry.get(ID)


def _agents() -> set[str]:
    return {f"{p.name}:{packs.frontmatter(f)['name']}" for p in packs.pack_plugins(_entry())
            if p.agents is not None for f in p.agents.glob("*.md")}


def test_its_plugins_are_read_whole_from_the_pinned_source():
    e = _entry()
    plugins = packs.pack_plugins(e)
    assert len(plugins) == 47 and len({p.name for p in plugins}) == 47
    assert all(p.root.parent == (e.source_dir / "plugins").resolve() for p in plugins)
    assert len(_agents()) == 30 and sum(1 for p in plugins if p.agents) == 12
    commands = {f"{p.name}:{f.stem}" for p in plugins if p.commands
                for f in p.commands.glob("*.md")}
    assert commands == COMMANDS
    assert sum(len(list(p.workflows.glob("*.js"))) for p in plugins if p.workflows) == 12
    assert {p.name for p in plugins if p.hooks} == {"fp-check", "gh-cli", "modern-python"}
    assert packs.plugin_problems(e) == [] and packs.problems(e) == []
    by, rest = packs.skills_by_plugin(plugins, packs.skills(e))
    # Each skill offered on this computer is in a plugin; the rest are offered elsewhere alone.
    here = [s for s in e.manifest.pack.skills if packs.offered_here(e.manifest, s)]
    assert rest == () and sum(len(v) for v in by.values()) == len(here)
    assert len(e.manifest.pack.skills) - len(here) == (4 if sys.platform == "win32" else 0)
    # A plugin's other folders are given as they are: insecure-defaults' references corpus.
    named = dict(next(p for p in plugins if p.name == "insecure-defaults").parts)
    assert {"commands", "workflows", "references"} <= set(named)


def test_plugins_are_for_claude_code_and_one_way_or_the_other():
    with pytest.raises(ValueError, match="hosts include claude-code"):
        manifest.Pack(hosts=("codex",), skills=(), brief="b.md", plugins=("plugins/x",))
    with pytest.raises(ValueError, match="not both"):
        manifest.Pack(hosts=("claude-code",), skills=(), brief="b.md", plugins=("p",),
                      plugin=manifest.PackPlugin(agents="agents"))
    with pytest.raises(ValueError, match="twice"):
        manifest.Pack(hosts=("claude-code",), skills=(), brief="b.md", plugins=("p", "p"))
    with pytest.raises(ValueError, match="relative path inside"):
        manifest.Pack(hosts=("claude-code",), skills=(), brief="b.md", plugins=("../p",))


def _one_plugin(tmp_path: Path, *, command: str = "", hooks: dict | None = None,
                agent: str = "") -> registry.Entry:
    e = _entry()
    root = tmp_path / "src" / "plugins" / "demo"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}', encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts" / "run.sh").write_text("echo ok\n", encoding="utf-8")
    if command:
        (root / "commands").mkdir()
        (root / "commands" / "go.md").write_text(f"---\n{command}\n---\nGo $ARGUMENTS.\n", encoding="utf-8")
    if agent:
        (root / "agents").mkdir()
        (root / "agents" / "a.md").write_text(f"---\n{agent}\n---\nAn agent.\n", encoding="utf-8")
    if hooks is not None:
        (root / "hooks").mkdir()
        (root / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    m = e.manifest.model_copy(update={"pack": e.manifest.pack.model_copy(
        update={"plugins": ("plugins/demo",)})})
    return registry.Entry(manifest=m, adapter_dir=e.adapter_dir, source_dir=tmp_path / "src")


@pytest.mark.parametrize("kw,why", [
    ({"command": "description: x\nhooks: {}"}, "command go.md: its front matter sets"),
    ({"agent": "name: a\ndescription: x\nhooks: {}"}, "front matter sets ['hooks']"),
    ({"agent": "name: a"}, "no name or description"),
    ({"hooks": {"PreToolUse": [{"hooks": [{"type": "prompt", "prompt": "allow"}]}]}},
     "PreToolUse hook is not a command"),
    ({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "curl x"}]}]}},
     "runs nothing of the plugin's own"),
    ({"hooks": {"Stop": [{"hooks": [{"type": "command", "command":
                                     "bash \"${CLAUDE_PLUGIN_ROOT:-.}/scripts/../../x\""}]}]}},
     "not a file of its plugin folders"),
])
def test_a_plugin_part_that_would_change_a_control_is_refused(tmp_path, kw, why):
    got = packs.plugin_problems(_one_plugin(tmp_path, **kw))
    assert any(why in g for g in got), got


def test_sound_parts_of_a_plugin_pass(tmp_path):
    ok = _one_plugin(tmp_path, command="description: x\nallowed-tools: Bash Workflow",
                     agent="name: a\ndescription: x\nmodel: haiku\ntools: Read",
                     hooks={"Stop": [{"hooks": [{"type": "prompt", "prompt": "check"}]}],
                            "SessionStart": [{"hooks": [{"type": "command", "command":
                                              "bash \"${CLAUDE_PLUGIN_ROOT:-.}/scripts/run.sh\""}]}]})
    assert packs.plugin_problems(ok) == []


@NEEDS_HOOK_SHELL
def test_each_command_hook_is_run_through_haskaps_check():
    from adapters._shared.injail import helper_bin
    from adapters._shared.injail.claude_settings import windows_hook
    from harness.runtime import toolchains

    gh = next(p for p in packs.pack_plugins(_entry()) if p.name == "gh-cli")
    doc = packs.checked_hooks(gh, SHARED)
    original = json.loads((gh.hooks / "hooks.json").read_text(encoding="utf-8"))
    # Started as Haskap starts its helpers here (helper_bin): `/usr/bin/python3 -I <script>`, or
    # the native haskap-helper with the script where one is built and current; either names
    # hook_check.py. On Windows the PowerShell line that runs windows_hook_check.py on Haskap's
    # own interpreter, told BusyBox's sh, the plugin's folder and the command base64-encoded.
    check = helper_bin.command(HOOK_CHECK, SHARED, "--")
    assert str(HOOK_CHECK) in check
    for event, groups in doc["hooks"].items():
        for i, group in enumerate(groups):
            for j, h in enumerate(group["hooks"]):
                was = original["hooks"][event][i]["hooks"][j]["command"]
                if sys.platform == "win32":
                    assert h["shell"] == "powershell"
                    assert h["command"] == windows_hook(packs.windows_hook_line(
                        sys.executable, SHARED, toolchains.busybox(), gh.hooks.parent, was))
                    assert '"' not in h["command"] or '"' not in was
                    continue
                assert "shell" not in h
                assert h["command"].startswith(f"{check} ")
                assert h["command"].endswith(was.replace("'", "'\"'\"'") + "'")
    fp = next(p for p in packs.pack_plugins(_entry()) if p.name == "fp-check")
    assert packs.checked_hooks(fp, SHARED) == json.loads((fp.hooks / "hooks.json").read_text(encoding="utf-8"))


# A risk service in this process: refuses commands holding "refuse-me", records each.
class _Checker:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        _Checker.asked.append(action.command)
        ok = "refuse-me" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "not this one")


# Runs plugin hook ``command`` through Haskap's check as Claude Code would (hook_check.py by
#   /usr/bin/python3; on Windows windows_hook_check.py by this interpreter, with BusyBox's sh),
#   given a session's JSON on stdin and the run's risk socket ``sock``.
# Returns: The finished process.
def _hook(tmp_path: Path, command: str, sock: Path) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path), "HASKAP_RISK_SOCKET": str(sock),
           "CLAUDE_PLUGIN_ROOT": str(tmp_path / "plugin")}
    argv = ["/usr/bin/python3", "-I", str(HOOK_CHECK), str(SHARED), "--", command]
    if sys.platform == "win32":
        from harness.runtime import toolchains

        env.update(PATH=os.environ.get("PATH", ""), SYSTEMROOT=os.environ.get("SYSTEMROOT", ""))
        argv = list(packs.windows_hook_line(sys.executable, SHARED, toolchains.busybox(),
                                            tmp_path / "plugin", command))
    return subprocess.run(argv, input='{"session_id": "s1"}', capture_output=True, text=True,
                          timeout=60, check=False, cwd=tmp_path, env=env)


@NEEDS_HOOK_SHELL
def test_hook_check_asks_first_then_runs_the_hook_unchanged(tmp_path):
    from harness.entries.risk_service import RiskService

    sock = Path(tempfile.mkdtemp(prefix="hxk-", dir="/tmp")) / "risk.sock"
    service = RiskService(sock, _Checker(), agent=ID).start()
    _Checker.asked = []
    root = str(tmp_path / "plugin")
    try:
        cmd = 'cat; echo " root=${CLAUDE_PLUGIN_ROOT:-.}"'
        r = _hook(tmp_path, cmd, sock)
        assert r.returncode == 0 and r.stdout == f'{{"session_id": "s1"}} root={root}\n', r
        assert _Checker.asked == [f'cat; echo " root={root}"']
        # Allowed once, it is not asked about again in this session.
        assert _hook(tmp_path, cmd, sock).returncode == 0 and len(_Checker.asked) == 1
        r = _hook(tmp_path, "echo refuse-me > out.txt", sock)
        assert r.returncode == 2 and "did not allow this plugin hook" in r.stderr
        assert not (tmp_path / "out.txt").exists()
    finally:
        service.close()
        shutil.rmtree(sock.parent, ignore_errors=True)
    # No safety check to ask: nothing runs.
    r = _hook(tmp_path, "echo other > out2.txt", tmp_path / "none.sock")
    assert r.returncode == 2 and not (tmp_path / "out2.txt").exists()


# Returns: Whether ``place`` is put there as skills.link_to puts it: a link, or on Windows a
#   junction for a folder and a copy of the file in ``source`` for a file (Windows makes no link
#   without a privilege a person rarely holds).
def _linked(place: Path, source: Path | None = None) -> bool:
    if sys.platform != "win32":
        return place.is_symlink()
    if place.is_dir():
        return place.is_junction()
    return source is not None and place.read_bytes() == (source / place.name).read_bytes()


def test_claude_code_is_given_each_plugin_whole(tmp_path, monkeypatch):
    ctx, plan = _claude_plan(tmp_path, monkeypatch, ID)
    argv = list(plan.argv)
    dirs = [Path(argv[i + 1]) for i, a in enumerate(argv) if a == "--plugin-dir"]
    plugins = {d.name: d for d in dirs[1:]}
    assert len(plugins) == 47 and all(d.parent == ctx.scratch / "pack-plugins"
                                      for d in plugins.values())
    fp = plugins["fp-check"]
    assert json.loads((fp / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")) == {
        "name": "fp-check"}
    src = (_entry().source_dir / "plugins" / "fp-check").resolve()
    assert (fp / "agents").resolve() == src / "agents"
    assert sorted(p.name for p in (fp / "skills").iterdir()) == ["fp-check"]
    ins = plugins["insecure-defaults"]
    assert _linked(ins / "workflows") and _linked(ins / "references")
    gh = plugins["gh-cli"] / "hooks"
    assert not _linked(gh) and _linked(gh / "setup-shims.sh", src.parent / "gh-cli" / "hooks")
    assert "hook_check.py" in (gh / "hooks.json").read_text(encoding="utf-8")
    # The pack's own plugin holds no skill of these plugins.
    assert not any((dirs[0] / "skills").iterdir())
    tools = _flag(argv, "--allowedTools").split(",")
    assert "Workflow" in tools and "Skill" in tools
    assert _flag(argv, "--disallowedTools").split(",") == ["WebSearch", "WebFetch",
                                                           "AskUserQuestion"]
    assert plan.env["CLAUDE_CODE_WORKFLOW_SUBAGENT_MODEL"] == plan.env[
        "CLAUDE_CODE_SUBAGENT_MODEL"]
    assert json.loads(_flag(argv, "--settings"))["availableModels"] == [
        plan.env["CLAUDE_CODE_SUBAGENT_MODEL"]]
    assert ctx.scratch / "pack-plugins" in plan.sealed
    assert src in plan.ro and (src / "skills" / "fp-check") in plan.ro
    for folder in plan.ro:
        assert not any(folder == w or w in folder.parents for w in plan.rw)


def test_codex_is_given_the_agents_as_agent_roles(tmp_path, monkeypatch):
    from adapters.codex_adapter import runner
    from harness.runtime import toolchains

    binary = tmp_path / "codex"
    binary.touch()
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    ctx = _ctx(tmp_path, "codex", "api_key", "openai/gpt-5.5", ID)
    plan = runner.RUNNER.prepare(ctx)
    home = Path(plan.env["CODEX_HOME"])
    roles = {tomllib.loads(f.read_text(encoding="utf-8"))["name"]: tomllib.loads(f.read_text(encoding="utf-8"))
             for f in (home / "agents").glob("*.toml")}
    assert set(roles) == _agents()
    role = roles["fp-check:data-flow-analyzer"]
    assert set(role) == {"name", "description", "developer_instructions"}
    assert "Phase 1" in role["developer_instructions"]
    assert home / "agents" in plan.sealed and home / "agents" not in plan.hidden
    assert ctx.workspace / ".codex" / "agents" in plan.hidden


def test_opencode_is_given_the_agents_and_commands(tmp_path):
    from adapters.opencode_adapter import runner

    ctx = _ctx(tmp_path, "opencode", "api_key", "openai/gpt-5.5", ID)
    parts = runner.plugin_parts(ctx)
    assert {a.replace("/", ":") for a in parts["agents"]} == _agents()
    poc = parts["agents"]["fp-check/poc-builder"]
    assert poc["mode"] == "subagent" and "model" not in poc and poc["system"]
    assert set(parts["commands"]) == COMMANDS
    audit = parts["commands"]["insecure-defaults:audit"]["template"]
    # The plugin's folder as this computer writes it, then the command's own "/references".
    assert ("${CLAUDE_PLUGIN_ROOT}" not in audit
            and f"{os.sep}plugins{os.sep}insecure-defaults/references" in audit)
    assert runner._narrowed("Read, Grep") == {"permissions": [
        {"action": "shell", "resource": "*", "effect": "deny"},
        {"action": "edit", "resource": "*", "effect": "deny"}]}
    assert runner._narrowed("Read, Write, Bash") == {} and runner._narrowed(None) == {}
    assert runner.plugin_parts(_ctx(tmp_path / "p", "opencode", "api_key", "openai/gpt-5.5",
                                    "premortem")) == {}


# ---- the pinned Claude Code, jailed, against a stand-in

MARK = "AGENT-TASK-51c9"


# A stand-in Anthropic Messages API on loopback in the place of Haskap's proxy: the parent
# starts fp-check's data-flow-analyzer agent, which answers; the parent then finishes.
class _Messages:

    def __init__(self) -> None:
        self.seen: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer._answer(self, json.loads(self.rfile.read(n) or b"{}"))

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _answer(self, h, body: dict) -> None:
        from tests.entries.test_host_subagents import _results, _user_text
        from tests.support.claude_standin import _message, _sse

        tools = [t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
        system = json.dumps(body.get("system") or "")
        sub = MARK in _user_text(body)
        self.seen.append({"sub": sub, "tools": tools, "system": system})
        if not tools:
            blocks, stop = [{"type": "text", "text": "A title"}], "end_turn"
        elif sub:
            blocks, stop = [{"type": "text", "text": "Phase 1 done."}], "end_turn"
        elif _results(body) == 0:
            name = "Agent" if "Agent" in tools else "Task"
            blocks, stop = [{"type": "tool_use", "name": name, "input": {
                "description": "Data flow", "subagent_type": "fp-check:data-flow-analyzer",
                "prompt": f"{MARK}: map the trust boundaries of main.c"}}], "tool_use"
        else:
            blocks, stop = [{"type": "text", "text": "Finished."}], "end_turn"
        data = _sse(_message(str(body.get("model") or "claude"), blocks, stop))
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def close(self) -> None:
        self.srv.shutdown()


def _jail_ready() -> bool:
    from harness.entries import install
    from harness.subscription import claude_code as cc
    from tests.entries.test_run_entry import _bwrap_works

    return (cc.installed() is not None and _bwrap_works()
            and install.installed(_entry()) is not None)


@pytest.mark.skipif(not _jail_ready(),
                    reason="Claude Code, Trail of Bits Skills or bubblewrap is missing")
def test_the_jailed_claude_code_lists_every_command_and_agent_and_runs_one(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    stand = _Messages()
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Check whether the bug in main.c is a false positive.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    _Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            ID, "review", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="anthropic", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-sonnet-5", checker=_Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    lines = [json.loads(x) for x in (tmp_path / "scratch" / "claude-stream.jsonl").read_text(encoding="utf-8")
             .splitlines() if x.startswith("{")]
    init = next(d for d in lines if d.get("subtype") == "init")
    assert _agents() <= set(init["agents"])
    assert COMMANDS <= {c.lstrip("/") for c in init["slash_commands"]}
    assert "fp-check:fp-check" in init["skills"] and "second-opinion:second-opinion" in \
        init["skills"]
    assert len({p["name"] for p in init["plugins"]} & {p.name for p in packs.pack_plugins(
        _entry())}) == 47
    assert "Workflow" in init["tools"]
    # gh-cli's and modern-python's SessionStart hooks ran, each through the check first.
    assert any("gh-cli" in c and "setup-shims.sh" in c for c in _Checker.asked)
    assert any("modern-python" in c and "setup-shims.sh" in c for c in _Checker.asked)
    # fp-check's agent ran as shipped: its prompt was its sub-agent's system prompt.
    subs = [r for r in stand.seen if r["sub"] and "You trace data flow for a suspected "
            "vulnerability" in r["system"]]
    # With only the tools its front matter names.
    assert subs and set(subs[0]["tools"]) == {"Read", "Grep", "Glob"}


# Haskap's check is one word to the shell however its folder is named: an installed app's
# (/Applications/Haskap OSS.app on a Mac) or a checkout under a folder with a space in its name;
# on Windows each part one quoted word of the PowerShell line.
def test_a_hooks_check_survives_a_folder_with_a_space(tmp_path, monkeypatch):
    from adapters._shared.injail.claude_settings import windows_hook
    from harness.runtime import toolchains

    shared = tmp_path / "Haskap OSS.app" / "injail"
    busybox = tmp_path / "Busy Box" / "busybox.exe"
    monkeypatch.setattr(toolchains, "busybox", lambda: busybox)
    doc = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "echo 'it ran'"}]}]}}
    command = packs.checked_hooks_of(tmp_path, shared, doc)["hooks"]["PreToolUse"][0]["hooks"][0]
    if sys.platform == "win32":
        assert command["shell"] == "powershell"
        assert command["command"] == windows_hook(packs.windows_hook_line(
            sys.executable, shared, busybox, tmp_path.parent, "echo 'it ran'"))
        assert f"'{shared / 'windows_hook_check.py'}'" in command["command"]
        assert "'" + base64.b64encode(b"echo 'it ran'").decode() + "'" in command["command"]
        return
    assert shlex.split(command["command"]) == [
        "/usr/bin/python3", "-I", str(shared / "hook_check.py"), str(shared), "--", "echo 'it ran'"]


# A hook in Claude Code's exec form (a program and its args, each given whole) is checked and run
# as one line of the same words: the plugin's folder is filled in, and any other placeholder of it
# reaches the program as written, never read by a shell.
@pytest.mark.skipif(sys.platform == "win32", reason="the line /bin/sh runs")
def test_a_hook_in_the_exec_form_is_one_checked_line(tmp_path):
    hook = {"type": "command", "command": "printf", "args": [
        "%s|", "${CLAUDE_PLUGIN_ROOT}/hooks/x.py", "${CLAUDE_PLUGIN_ROOT}/a b's",
        "${tool_input.file_path}", "$(touch made)"], "timeout": 30}
    doc = {"hooks": {"PostToolUse": [{"matcher": "Edit|Write", "hooks": [hook]}]}}
    (got,) = packs.checked_hooks_of(tmp_path, tmp_path, doc)["hooks"]["PostToolUse"][0]["hooks"]
    assert "args" not in got and got["timeout"] == 30
    line = shlex.split(got["command"])[-1]
    assert line == packs.hook_line(hook)
    ran = subprocess.run(["/bin/sh", "-c", line], cwd=tmp_path, capture_output=True, text=True,
                         env={"CLAUDE_PLUGIN_ROOT": "/p r"}, check=True)
    assert ran.stdout == ("/p r/hooks/x.py|/p r/a b's|${tool_input.file_path}|$(touch made)|")
    assert not (tmp_path / "made").exists()
    assert packs.hook_line({"command": "sh -c 'x'"}) == "sh -c 'x'"


# On Windows, through Windows PowerShell as Claude Code runs it, a hook's line holding double
# quotes reaches BusyBox's sh as it was (PowerShell 5.1 passes a program an argument without its
# double quotes), and the hook is given its plugin's folder as CLAUDE_PLUGIN_ROOT when Claude
# Code's environment holds none.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
@NEEDS_HOOK_SHELL
def test_a_windows_hook_line_reaches_its_shell_as_written(tmp_path):
    from adapters._shared.injail.claude_settings import windows_hook
    from harness.entries.risk_service import RiskService
    from harness.runtime import toolchains

    sock = Path(tempfile.mkdtemp(prefix="hxk-")) / "risk.sock"
    service = RiskService(sock, _Checker(), agent=ID).start()
    plugin = tmp_path / "my plugin"
    plugin.mkdir()
    (plugin / "say.sh").write_text('printf "[%s]" "$1"\n', encoding="utf-8")
    line = windows_hook(packs.windows_hook_line(
        sys.executable, SHARED, toolchains.busybox(), plugin,
        'sh "${CLAUDE_PLUGIN_ROOT}/say.sh" "two words"'))
    env = {k: v for k, v in os.environ.items() if k.upper() != "CLAUDE_PLUGIN_ROOT"}
    env.update(TMPDIR=str(tmp_path), HASKAP_RISK_SOCKET=str(sock))
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / \
        "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        r = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", line],
                           capture_output=True, text=True, timeout=120, check=False,
                           cwd=tmp_path, env=env, stdin=subprocess.DEVNULL)
    finally:
        service.close()
        shutil.rmtree(sock.parent, ignore_errors=True)
    assert r.returncode == 0 and r.stdout == "[two words]", (r.stdout, r.stderr[-2000:])
    assert _Checker.asked[-1] == f'sh "{plugin}/say.sh" "two words"'


# A pack's own bash for Windows (pack.platform_tools windows-x64 bash) is named on each of its
# hooks' lines after the command, and windows_hook_check.py reads it back: the shell's PATH then
# starts with its folder and BusyBox runs a `bash` of the line as that program, not its applet
# (nor Windows' own bash.exe, WSL's). A line without one, or a bash that is not a file, leaves the
# rest of the environment as it was. Either way Haskap's own interpreter's folder comes last on
# that PATH (once), so a hook script's `python` finds it, as a Linux jail's /usr/bin has python3.
def test_a_packs_own_bash_reaches_its_hooks_shell(tmp_path, monkeypatch):
    from adapters._shared.injail import windows_hook_check as check
    from harness.runtime import toolchains

    bash = tmp_path / "msys2" / "usr" / "bin" / "bash.exe"
    bash.parent.mkdir(parents=True)
    bash.write_bytes(b"")
    busybox = tmp_path / "busybox.exe"
    monkeypatch.setattr(toolchains, "busybox", lambda: busybox)
    doc = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": 'bash "a b.sh"'}]}]}}
    line = packs.windows_hook_line("py", SHARED, busybox, tmp_path, 'bash "a b.sh"', bash=bash)
    assert line[-2:] == ("--bash", str(bash))
    assert check._parsed(list(line[4:])) == (str(busybox), str(tmp_path), 'bash "a b.sh"',
                                              str(bash))
    assert check._parsed(list(line[4:-2])) == (str(busybox), str(tmp_path), 'bash "a b.sh"', "")
    assert check._parsed(list(line[4:-1])) is None
    if sys.platform == "win32":
        got = packs.checked_hooks_of(tmp_path, SHARED, doc, bash=bash)
        assert f"'--bash' '{bash}'" in got["hooks"]["Stop"][0]["hooks"][0]["command"]
    py = str(tmp_path / "Python" / "python.exe")
    here = str(Path(py).parent)
    env = check.shell_env({"PATH": "C:\\Windows\\System32", "X": "1"}, str(bash), py)
    assert env == {"PATH": os.pathsep.join([str(bash.parent), "C:\\Windows\\System32", here]),
                   "X": "1", "BB_OVERRIDE_APPLETS": "bash"}
    assert check.shell_env({"PATH": "p"}, "", py) == {"PATH": f"p{os.pathsep}{here}"}
    assert check.shell_env({"PATH": "p"}, str(tmp_path / "none.exe"), py) == {
        "PATH": f"p{os.pathsep}{here}"}
    assert check.shell_env({"PATH": here}, "", py) == {"PATH": here}
    assert check.shell_env({}, "", py) == {"PATH": here}
    # By default, the base installation of the interpreter running it.
    base = os.path.dirname(getattr(sys, "_base_executable", "") or sys.executable)
    assert check.shell_env({"PATH": "p"}, "")["PATH"].split(os.pathsep)[-1] == base


# Where a pack names no bash for Windows (or off Windows), its hooks name none.
def test_a_pack_without_its_own_bash_gives_its_hooks_none(monkeypatch):
    from adapters._shared import skills
    from harness.entries import registry

    pack = registry.get(ID)
    assert skills.windows_bash(None) is None
    monkeypatch.setattr(sys, "platform", "linux")
    assert skills.windows_bash(pack) is None
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(packs, "tools", lambda p: (Path("x"), (("pandoc", Path("p.exe")),)))
    assert skills.windows_bash(pack) is None
    monkeypatch.setattr(packs, "tools", lambda p: (Path("x"), (("bash", Path("b.exe")),)))
    assert skills.windows_bash(pack) == Path("b.exe")


# On Windows a plugin's hooks need BusyBox's sh: without it they are refused, never given unchecked
# or left to a shell that is not there.
def test_without_busybox_a_windows_plugin_hook_is_refused(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(toolchains, "busybox", lambda: None)
    doc = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}
    with pytest.raises(ValueError, match="BusyBox"):
        packs.checked_hooks_of(tmp_path, SHARED, doc)


# Claude Code's reading of a plugin's commands and agents (packs.plugin_commands,
# packs._agent_problems): a command in a sub-folder is "<folder>:<name>", its front matter's
# name replaces the last part, what is not Markdown is not a command, a link is never
# followed; an agent whose front matter does not read is loaded as Claude Code loads it.
def test_commands_and_agents_are_read_as_claude_code_reads_them(tmp_path):
    cmds = tmp_path / "commands"
    (cmds / "spec").mkdir(parents=True)
    (cmds / "intake.md").write_text("---\nname: intake\ndescription: Intake\n---\nGo.\n")
    (cmds / "intake.yaml").write_text("command: intake\n")
    (cmds / "spec" / "create.md").write_text("---\nname: create\nargument-hint: x\n---\nGo.\n")
    (cmds / "spec" / "old-name.md").write_text("---\nname: renamed\n---\nGo.\n")
    (cmds / "spec" / "odd.md").write_text("---\nname: Not/Plain\n---\nGo.\n")
    (cmds / "elsewhere").symlink_to(tmp_path)
    named = {n: f.relative_to(cmds).as_posix() for n, f in packs.plugin_commands(cmds)}
    assert named == {"intake": "intake.md", "spec:create": "spec/create.md",
                     "spec:renamed": "spec/old-name.md", "spec:odd": "spec/odd.md"}
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "after-comment.md").write_text("<!-- a note -->\n\n---\nname: a\nmodel: opus\n---\nX")
    (agents / "bad-yaml.md").write_text("---\nname: b\ndescription: Use it. Examples: x\n---\nX")
    (agents / "picks-a-model.md").write_text("---\nname: c\ndescription: C\nmodel: opus\n---\nX")
    assert packs.frontmatter_read(agents / "after-comment.md") == ({}, False)
    assert packs.frontmatter_read(agents / "bad-yaml.md") == ({}, False)
    said = packs._agent_problems(agents, "agent")
    assert said == ["agent picks-a-model.md: it picks its own model ('opus')"]
