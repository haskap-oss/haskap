# tests/entries/test_pack_plugins.py
# Purpose: Checks a skill pack of several Claude Code plugins (manifest pack.plugins,
#   harness.entries.packs.pack_plugins), Trail of Bits Skills': each of its 47 plugins read
#   from the pinned source under its own name, sound (agents, slash commands, hooks, Workflow
#   scripts); Claude Code given one plugin folder each, as its marketplace installs it, with
#   its skills, agents, commands, Workflow scripts (the Workflow tool allowed, every agent a
#   script starts on the run's model) and hooks, each command hook run through Haskap's
#   command check first (adapters/_shared/injail/hook_check.py); Codex given the agents as
#   agent roles and OpenCode as agents, with its commands; and, with the pinned Claude Code
#   installed, a jailed run against a stand-in that lists every command and agent in its init,
#   runs gh-cli's hooks through the check and starts one of fp-check's agents as shipped.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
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
    assert rest == () and sum(len(v) for v in by.values()) == len(e.manifest.pack.skills)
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
    ({"command": "description: x\nmodel: opus"}, "command go.md: its front matter sets"),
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


def test_each_command_hook_is_run_through_haskaps_check():
    gh = next(p for p in packs.pack_plugins(_entry()) if p.name == "gh-cli")
    doc = packs.checked_hooks(gh, SHARED)
    original = json.loads((gh.hooks / "hooks.json").read_text(encoding="utf-8"))
    for event, groups in doc["hooks"].items():
        for i, group in enumerate(groups):
            for j, h in enumerate(group["hooks"]):
                was = original["hooks"][event][i]["hooks"][j]["command"]
                assert h["command"].startswith(f"/usr/bin/python3 -I {HOOK_CHECK} {SHARED} -- ")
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


def _hook(tmp_path: Path, command: str, sock: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/python3", "-I", str(HOOK_CHECK), str(SHARED), "--",
                           command], input='{"session_id": "s1"}', capture_output=True,
                          text=True, timeout=30, check=False, cwd=tmp_path,
                          env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path),
                               "HASKAP_RISK_SOCKET": str(sock),
                               "CLAUDE_PLUGIN_ROOT": str(tmp_path / "plugin")})


def test_hook_check_asks_first_then_runs_the_hook_unchanged(tmp_path):
    from harness.entries.risk_service import RiskService

    sock = Path(tempfile.mkdtemp(prefix="hxk-", dir="/tmp")) / "risk.sock"
    service = RiskService(sock, _Checker(), agent=ID).start()
    _Checker.asked = []
    try:
        cmd = 'cat; echo " root=${CLAUDE_PLUGIN_ROOT:-.}"'
        r = _hook(tmp_path, cmd, sock)
        assert r.returncode == 0 and r.stdout == f'{{"session_id": "s1"}} root={tmp_path}/plugin\n'
        assert _Checker.asked == [f'cat; echo " root={tmp_path}/plugin"']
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
    assert (ins / "workflows").is_symlink() and (ins / "references").is_symlink()
    gh = plugins["gh-cli"] / "hooks"
    assert not gh.is_symlink() and (gh / "setup-shims.sh").is_symlink()
    assert "hook_check.py" in (gh / "hooks.json").read_text(encoding="utf-8")
    # The pack's own plugin holds no skill of these plugins.
    assert not any((dirs[0] / "skills").iterdir())
    tools = _flag(argv, "--allowedTools").split(",")
    assert "Workflow" in tools and "Skill" in tools
    assert _flag(argv, "--disallowedTools").split(",") == ["WebSearch", "WebFetch",
                                                           "AskUserQuestion"]
    assert plan.env["CLAUDE_CODE_WORKFLOW_SUBAGENT_MODEL"] == plan.env[
        "CLAUDE_CODE_SUBAGENT_MODEL"]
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
    assert "${CLAUDE_PLUGIN_ROOT}" not in audit and "/plugins/insecure-defaults/references" in audit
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
# (/Applications/Haskap OSS.app on a Mac) or a checkout under a folder with a space in its name.
def test_a_hooks_check_survives_a_folder_with_a_space(tmp_path):
    shared = tmp_path / "Haskap OSS.app" / "injail"
    doc = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "echo 'it ran'"}]}]}}
    command = packs.checked_hooks_of(tmp_path, shared, doc)["hooks"]["PreToolUse"][0]["hooks"][0]
    assert shlex.split(command["command"]) == [
        "/usr/bin/python3", "-I", str(shared / "hook_check.py"), str(shared), "--", "echo 'it ran'"]
