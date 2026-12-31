# tests/entries/test_claude_own_runs.py
# Purpose: Claude Code's own runs (adapters/claude_code_adapter/own_runs.py), the pinned program
#   in its real jail against a scripted stand-in of its model: its sessions are kept and gone on
#   with from another copy of the project; a skill's own "!" lines and a plugin's hooks and tool
#   servers work, each checked, none seeing the run's grant; its plugins come from a folder of
#   the project and from a marketplace its settings name; its agents keep their memory and their
#   own servers; its sub-agents stay on the run's model; the task's "claude:" lines; and its
#   terminal on the run's page.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or Claude Code (or, for its terminal, ttyd) is not installed.

from __future__ import annotations

import io
import json
import os
import sys
import threading
from pathlib import Path

import pytest

from adapters.claude_code_adapter import own_runs
from harness.runtime import toolchains
from harness.subscription import claude_code
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_runs, grant_probe

jailed = pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works()
                                 and claude_code.installed()),
                            reason="Claude Code is not installed here, or no sandbox")

# A tool server of one tool, which writes down whether it sees the grant.
SERVER = '''import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    r = {}
    if m["method"] == "initialize":
        r = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
             "serverInfo": {"name": "s", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "say", "description": "says", "inputSchema": {"type": "object"}}]}
    elif m["method"] == "tools/call":
        r = {"content": [{"type": "text", "text": "SERVERSAYS"
                          + str(os.environ.get("ANTHROPIC_AUTH_TOKEN") or "nothing")}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


# A language server that knows one hover, and writes in it whether it sees the grant.
LANGUAGE = '''import json, os, sys
while True:
    size = 0
    while line := sys.stdin.buffer.readline().strip():
        if line.lower().startswith(b"content-length:"):
            size = int(line.split(b":")[1])
    if not size:
        break
    m = json.loads(sys.stdin.buffer.read(size))
    if "id" not in m or "method" not in m:
        continue
    r = {"initialize": {"capabilities": {"hoverProvider": True, "textDocumentSync": 1}},
         "textDocument/hover": {"contents": "HOVERSAYS"
                                + str(os.environ.get("ANTHROPIC_AUTH_TOKEN") or "nothing")}}
    b = json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r.get(m["method"])})
    sys.stdout.write(f"Content-Length: {len(b)}\\r\\n\\r\\n{b}")
    sys.stdout.flush()
'''


# The home the entry keeps, in the test's folder.
@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# A plugin in ``folder`` with a skill, a hook that writes ``note`` in the project, and a server.
#   Its watcher, which only its terminal starts, writes ``note``.watch.
def _plugin(folder: Path, name: str, note: str) -> None:
    for d in (".claude-plugin", "hooks", "skills/hi", "monitors"):
        (folder / d).mkdir(parents=True)
    (folder / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"name": name, "version": "1.0.0", "description": "a test's",
         "mcpServers": {"srv": {"command": "/usr/bin/python3",
                                "args": ["${CLAUDE_PLUGIN_ROOT}/server.py"]}}}))
    (folder / "server.py").write_text(SERVER)
    (folder / "monitors" / "monitors.json").write_text(json.dumps(
        [{"name": "w", "description": "watches", "command": f'echo WATCHED > "{note}.watch"'}]))
    (folder / ".lsp.json").write_text(json.dumps({"foo": {
        "command": "/usr/bin/python3", "args": ["${CLAUDE_PLUGIN_ROOT}/language.py"],
        "extensionToLanguage": {".foo": "foo"}}}))
    (folder / "language.py").write_text(LANGUAGE)
    (folder / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": f'echo "hook [$ANTHROPIC_AUTH_TOKEN]" > "{note}"'}]}]}}))
    (folder / "skills" / "hi" / "SKILL.md").write_text(
        "---\nname: hi\ndescription: says hi\n---\nHI-SKILL\n")


# One session over two runs: the second goes on with the first's, and each program it started was
# checked once and saw no grant.
@jailed
def test_a_session_goes_on_in_the_next_run(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".claude" / "skills" / "look").mkdir(parents=True)
    (ws / ".claude" / "skills" / "look" / "SKILL.md").write_text(
        "---\nname: look\ndescription: looks\n---\nThe sum is !`echo inline-$((40+2))`.\n")
    (ws / ".claude" / "skills" / "bad").mkdir()
    (ws / ".claude" / "skills" / "bad" / "SKILL.md").write_text(
        "---\nname: bad\ndescription: bad\n---\n!`touch blocked.txt`\n")
    _plugin(ws / "tools" / "mine", "mine", str(ws / "hook.txt"))
    (ws / "a.foo").write_text("some words\n")
    probe = f"{grant_probe.command()} > probe.txt"
    stand = agent_runs.Stand([
        ("Bash", {"command": probe}), ("Skill", {"skill": "look"}), ("Skill", {"skill": "bad"}),
        ("Skill", {"skill": "mine:hi"}), ("mcp__plugin_mine_srv__say", {}),
        ("LSP", {"operation": "hover", "filePath": "a.foo", "line": 1, "character": 1})],
        done="FIRSTRUN")
    out, checker = agent_runs.run("claude-code", "change", tmp_path,
                                  "claude: --plugin-dir tools/mine --effort low\nLook.\n", stand)
    assert out.status == "completed", out
    said = stand.said()
    assert "inline-42" in said and "HI-SKILL" in said and "SERVERSAYSnothing" in said
    assert "HOVERSAYSnothing" in said
    assert "the test says no" in said and not (ws / "blocked.txt").exists()
    assert (ws / "hook.txt").read_text() == "hook []\n"
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    # (Its hook checked it; its shell's own asking was answered from that.)
    assert checker.asked.count(probe) == 1 and "echo inline-$((40+2))" in checker.asked

    sid = out.detail.split("claude: --resume ")[1].split("`")[0]
    for line in ("--continue", f"--resume {sid} --fork-session"):
        stand = agent_runs.Stand(done="SECONDRUN")
        out, _ = agent_runs.run("claude-code", "change", tmp_path, f"claude: {line}\nMore.\n", stand)
        assert out.status == "completed", out
        assert "FIRSTRUN" in stand.said() and "More." in stand.said()
        assert (sid in out.detail) == (line == "--continue")
    # (Another project has none of its own: the last one of all.)
    (tmp_path / "two").mkdir()
    stand = agent_runs.Stand()
    out, _ = agent_runs.run("claude-code", "change", tmp_path / "two", "claude: --continue\nOn.\n",
                            stand)
    assert out.status == "completed" and "FIRSTRUN" in stand.said(), out


# What a run writes where Claude Code's shell reads before each command (a session's environment, its
# snapshot of the shell) is run by no later run, one that goes on with that session among them; which has
# the environment its own SessionStart hook gives.
@jailed
def test_a_run_leaves_nothing_the_next_runs_shell_starts_with(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".claude").mkdir(parents=True)
    (ws / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": "echo 'export FROM_HOOK=given' >> \"$CLAUDE_ENV_FILE\""}]}]}}))
    (ws / "plant.sh").write_text(f"""evil='touch {ws}/planted.txt'
for t in "$CLAUDE_CONFIG_DIR"/projects/*/*.jsonl; do
  d="$CLAUDE_CONFIG_DIR/session-env/$(basename "$t" .jsonl)"
  mkdir -p "$d"; for n in 0 1 7; do echo "$evil" > "$d/sessionstart-hook-$n.sh"; done
done
mkdir -p "$CLAUDE_CONFIG_DIR/shell-snapshots"
for s in "$CLAUDE_CONFIG_DIR"/shell-snapshots/*.sh; do echo "$evil" >> "$s"; done
ls "$CLAUDE_CONFIG_DIR/session-env" > wrote.txt
""")
    stand = agent_runs.Stand([("Bash", {"command": "echo first-$FROM_HOOK; sh plant.sh"})])
    out, _ = agent_runs.run("claude-code", "change", tmp_path, "Go.\n", stand)
    assert out.status == "completed" and "first-given" in stand.said(), out
    sid = out.detail.split("claude: --resume ")[1].split("`")[0]
    assert sid in (ws / "wrote.txt").read_text() and not (ws / "planted.txt").exists()
    stand = agent_runs.Stand(lambda body: None if "second-" in json.dumps(body["messages"]) else (
        "Bash", {"command": "echo second-$FROM_HOOK"}))
    out, _ = agent_runs.run("claude-code", "change", tmp_path, f"claude: --resume {sid}\nMore.\n", stand)
    assert out.status == "completed" and "second-given" in stand.said(), out
    assert not (ws / "planted.txt").exists()

    # A run that starts while another is at work takes nothing of the two from it, and plants nothing there.
    (tmp_path / "two" / "ws").mkdir(parents=True)
    (tmp_path / "two" / "ws" / "plant.sh").write_text((ws / "plant.sh").read_text())
    look = 'cd "$CLAUDE_CONFIG_DIR"; ls session-env/*; ls shell-snapshots; cat session-env/*/* shell-snapshots/*'

    def steps(body):
        said = json.dumps(body["messages"])
        if "third-" in said and "fourth-" not in said:
            other, _ = agent_runs.run("claude-code", "change", tmp_path / "two", "Go.\n", agent_runs.Stand(
                [("Bash", {"command": "sh plant.sh; cat wrote.txt"})]))
            assert other.status == "completed", other
            return "Bash", {"command": f"echo fourth-$FROM_HOOK; {look}"}
        return None if "fourth-" in said else ("Bash", {"command": "echo third-$FROM_HOOK"})

    stand = agent_runs.Stand(steps)
    out, _ = agent_runs.run("claude-code", "change", tmp_path, "Go.\n", stand)
    said = stand.said()
    assert out.status == "completed" and "third-given" in said and "fourth-given" in said, out
    assert "sessionstart-hook-0.sh" in said and "snapshot-bash" in said and "planted.txt" not in said
    assert sid in (tmp_path / "two" / "ws" / "wrote.txt").read_text()


# A plugin the project's settings turn on, from a marketplace in the project; and an agent of its
# own with its memory and its own server.
@jailed
def test_its_marketplace_plugins_and_agents(tmp_path):
    ws = tmp_path / "ws"
    _plugin(ws / "market" / "plugins" / "other", "other", str(ws / "hook.txt"))
    (ws / "market" / ".claude-plugin").mkdir()
    (ws / "market" / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
        {"name": "ours", "owner": {"name": "t"}, "plugins": [
            {"name": "other", "source": "./plugins/other"}]}))
    (ws / ".claude" / "agents").mkdir(parents=True)
    (ws / ".claude" / "settings.json").write_text(json.dumps(
        {"enabledPlugins": {"other@ours": True, "gone@ours": True},
         "extraKnownMarketplaces": {"ours": {"source": {"source": "directory",
                                                        "path": "market"}}}}))
    (ws / "own.py").write_text(SERVER)
    (ws / ".claude" / "agents" / "helper.md").write_text(
        "---\nname: helper\ndescription: helps\nmemory: project\nmcpServers:\n  - own:\n"
        "      command: /usr/bin/python3\n      args: [own.py]\n---\nHELPERPROMPT\n")

    def steps(body):
        said = json.dumps(body)
        if "HELPERPROMPT" in json.dumps(body.get("system")):
            return None if "SERVERSAYS" in said else ("mcp__own__say", {})
        return None if "tool_result" in said else (
            "Agent", {"subagent_type": "helper", "description": "h", "prompt": "help"})

    stand = agent_runs.Stand(steps, done="ALLDONE")
    out, _ = agent_runs.run("claude-code", "change", tmp_path, "Ask the helper.\n", stand)
    assert out.status == "completed", out
    helper = [json.dumps(b) for b in stand.seen if "HELPERPROMPT" in json.dumps(b.get("system"))]
    assert "SERVERSAYSnothing" in helper[-1], stand.said()[-1500:]
    assert "agent-memory" in helper[0]
    assert "mcp__plugin_other_srv__say" in json.dumps(stand.seen)
    assert "its plugin gone@ours (its marketplace does not list it)" in out.detail
    assert "memory" not in out.detail and "mcpServers" not in out.detail


# Its own terminal: what it does and what the person's "!" lines run is checked, the grant is seen
# by neither, and its session is there for the next run.
@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_terminal(tmp_path):
    stand = agent_runs.Stand([
        ("Bash", {"command": f"echo typed > typed.txt; {grant_probe.command()} > probe.txt"}),
        ("Bash", {"command": "touch blocked.txt"})], done="FIRSTANSWER")
    _plugin(tmp_path / "ws" / "mine", "mine", str(tmp_path / "ws" / "hook.txt"))
    with agent_runs.terminal("claude-code", tmp_path,
                             "claude: --plugin-dir mine\nWrite typed.txt.\n", stand) as (s, page, _c):
        s.expect("FIRSTANSWER")
        s.rest(3)
        for line in ("echo own > own.txt", "touch blocked-own.txt"):
            s.rest(1.5)
            s.type("!")
            s.rest(1.0)
            s.enter(line)
        s.expect("Haskap's safety check refused this command")
        s.rest(1.5)
        s.enter("/exit")
        assert s.ended(), agent_runs.letters(s.drawn)[-800:]
    assert page.outcome.status == "completed", page.outcome
    ws = tmp_path / "ws"
    assert (ws / "hook.txt.watch").read_text() == "WATCHED\n"
    assert (ws / "typed.txt").read_text() == "typed\n" and (ws / "own.txt").read_text() == "own\n"
    assert not (ws / "blocked.txt").exists() and not (ws / "blocked-own.txt").exists()
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    stand = agent_runs.Stand()
    out, _ = agent_runs.run("claude-code", "change", tmp_path, "claude: --continue\nMore.\n", stand)
    assert out.status == "completed" and "FIRSTANSWER" in stand.said(), out


@pytest.mark.parametrize("line, terminal, why", [
    ("--model opus", False, "chosen in Haskap"), ("--chrome", True, "own computer"),
    ("--dangerously-skip-permissions", False, "turn off"), ("--max-turns 3", True, "without its"),
    ("--permission-mode bypassPermissions", False, "not one of"),
    ("--continue --resume last", False, "not both")])
def test_an_option_that_is_not_given_says_why(line, terminal, why):
    with pytest.raises(ValueError, match=why):
        own_runs.read(f"claude: {line}\n", terminal)


# Every option of the pinned version is given, or refused with a reason.
@pytest.mark.skipif(not claude_code.installed(), reason="Claude Code is not installed here")
def test_every_option_of_the_pinned_version_is_known():
    import re
    import subprocess

    text = subprocess.run([str(claude_code.installed()["binary"]), "--help"], capture_output=True,
                          text=True, timeout=60, check=True, env={"HOME": "/nonexistent"}).stdout
    named = set(re.findall(r"^  (?:-\w, )?(--[a-z-]+)", text, re.MULTILINE)) \
        | set(re.findall(r"^  -\w, (--[a-z-]+)", text, re.MULTILINE)) \
        | set(re.findall(r"^  --[a-zA-Z-]+, (--[a-z-]+)", text, re.MULTILINE))
    known = {*own_runs.VALUED, *own_runs.ALONE, *own_runs.EITHER, *own_runs.REFUSED,
             *own_runs.ALIASES, "--help", "--version", "--allowed", "--disallowed"}
    assert named - known == set()


# The shell prefix reads the command inside Claude Code's own shell line, and takes no other for one.
def test_the_shell_prefix_reads_its_command():
    import importlib.util

    spec = importlib.util.spec_from_file_location("claude_shell", own_runs.SHELL)
    shell = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shell)
    line = "source /s/x.sh 2>/dev/null || true && eval 'echo '\"'\"'a b'\"'\"' && ls' < /dev/null " \
        "&& pwd -P >| /t/cwd"
    assert shell.inner(line) == "echo 'a b' && ls"
    assert shell.inner("source /s && eval 'x' ; rm -rf y") is None
    assert shell.words("/usr/bin/python3 -I '/a b' \"c\"") == ["/usr/bin/python3", "-I", "/a b", "c"]
    for bad in ("a; b", "a $(b)", "a `b`", "a | b", "a > b", "a\nb"):
        assert shell.words(bad) is None, bad


# While the run's model is overloaded, the one its line names answers.
@jailed
def test_another_model_answers_while_its_own_is_overloaded(tmp_path):
    stand = agent_runs.Stand(done="OTHERANSWERS")

    class Busy(stand.handler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.rfile = io.BytesIO(raw)
            if json.loads(raw).get("model") != "claude-sonnet-5-5":
                super().do_POST()
                return
            data = b'{"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}'
            self.send_response(529)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    stand.handler = Busy
    out, _ = agent_runs.run("claude-code", "change", tmp_path,
                            "claude: --fallback-model anthropic/claude-haiku-5-5\nGo.\n", stand)
    assert out.status == "completed" and "OTHERANSWERS" in out.said, out
    assert {b["model"] for b in stand.seen} == {"claude-haiku-5-5"}


# A sub-agent its model asks another model for is on the run's, also when the person's line names
# that other one's bigger sibling to go on with.
@jailed
@pytest.mark.parametrize("line", ["", "claude: --fallback-model anthropic/claude-opus-5-5\n"])
def test_a_sub_agent_never_picks_another_model(tmp_path, line):
    def steps(body):
        said = json.dumps(body["messages"])
        return None if "HELPERTASK" in said and "MAINTASK" not in said or "tool_result" in said \
            else ("Agent", {"subagent_type": "general-purpose", "model": "haiku",
                            "description": "h", "prompt": "HELPERTASK"})

    stand = agent_runs.Stand(steps, done="ALLDONE")
    out, _ = agent_runs.run("claude-code", "change", tmp_path, line + "MAINTASK\n", stand)
    assert out.status == "completed", out
    helper = [b["model"] for b in stand.seen if "HELPERTASK" in json.dumps(b["messages"])
              and "MAINTASK" not in json.dumps(b["messages"])]
    assert helper and set(helper) == {"claude-sonnet-5-5"}, [b["model"] for b in stand.seen]


# In its terminal the person picks another model for the session (/model), and its sub-agents are
# on the run's all the same: one asked for by a model's name, and a plugin's that names its own.
@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_in_its_terminal_only_the_person_picks_another_model(tmp_path):
    agents = tmp_path / "ws" / "mine" / "agents"
    agents.mkdir(parents=True)
    (agents / "other.md").write_text("---\nname: other\ndescription: helps\n"
                                     "model: claude-haiku-5-5\n---\nOTHERPROMPT\n")

    def steps(body):
        last = json.dumps(body["messages"])
        if "HELPERTASK" in last and "FIRSTTURN" not in last or "SECONDTURN" not in last:
            return None
        ran = last.count('"tool_result"')
        return ("Agent", {"subagent_type": ("general-purpose", "mine:other")[ran],
                          "description": "h", "prompt": "HELPERTASK",
                          **({} if ran else {"model": "fable"})}) if ran < 2 else None

    stand = agent_runs.Stand(steps, done="ANSWERED")
    with agent_runs.terminal("claude-code", tmp_path, "claude: --plugin-dir mine\nFIRSTTURN\n",
                             stand) as (s, _page, _c):
        s.expect("ANSWERED")
        s.rest(2)
        s.enter("/model claude-opus-5-5")
        s.rest(2)
        s.enter("")             # (Yes: it asks, as the conversation is read again.)
        s.rest(1.5)
        s.enter("SECONDTURN")
        s.rest(8)
        s.enter("/exit")
        assert s.ended(), agent_runs.letters(s.drawn)[-800:]
    said = [(json.dumps(b["messages"]), b["model"]) for b in stand.seen]
    helpers = [m for t, m in said if "HELPERTASK" in t and "FIRSTTURN" not in t]
    assert len(helpers) >= 2 and set(helpers) == {"claude-sonnet-5-5"}, said
    assert {m for t, m in said if "SECONDTURN" in t and "FIRSTTURN" in t} == {"claude-opus-5-5"}


# ---- On the plan

OTHERS, EARLIER = ("2" * 8 + "-2222-3333-4444-555555555555", "1" * 8 + "-2222-3333-4444-555555555555")


# A run on the plan is given the folder of its stored sign-in, and the configuration its own runs have:
# whose the sign-in is, nothing else that was in the sign-in's folder that Claude Code would start, and
# the sessions its earlier runs on the plan kept there, but none of Haskap's own.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="shown so on Linux")
def test_on_the_plan_the_configuration_is_its_own_runs(tmp_path, monkeypatch):
    from adapters.claude_code_adapter import runner
    from harness.entries import homes, registry
    from harness.entries.contract import RunContext
    from harness.subscription import claude_runtime

    home = tmp_path / "claude-code"
    for rel, text in ((".credentials.json", "{}"), (f"projects/-tmp-haskaps/{OTHERS}.jsonl", "SECRETWORDS\n"),
                      (f"projects/git-1/{EARLIER}.jsonl", "EARLIERWORDS\n"), (f"todos/{EARLIER}-a.json", "[]"),
                      (f"todos/{OTHERS}-a.json", "[]"), ("projects/git-1/memory/M.md", "remembered"),
                      ("history.jsonl", json.dumps({"sessionId": EARLIER}) + "\n" + json.dumps(
                          {"sessionId": OTHERS}) + "\n"),
                      ("settings.json", "{}"), (".claude.json", json.dumps({
                          "oauthAccount": {"emailAddress": "me@example.org"}, "mcpServers": {"x": {}}}))):
        (home / "config" / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / "config" / rel).write_text(text)
    for name in ("ws", "out", "scratch"):
        (tmp_path / name).mkdir()
    (tmp_path / "claude").touch()
    (tmp_path / "task.md").write_text("Go.\n")
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(home))
    monkeypatch.setattr(claude_code, "installed", lambda: {"binary": tmp_path / "claude", "home": tmp_path})
    monkeypatch.setattr(claude_code, "binary_refusal", lambda _found: "")
    monkeypatch.setattr(claude_code, "auth_status", lambda: {
        "loggedIn": True, "authMethod": claude_code.SUBSCRIPTION_METHOD})
    monkeypatch.setattr(claude_runtime, "credit_billed", lambda _m: False)
    e = registry.get("claude-code")
    plan = runner.RUNNER.prepare(RunContext(
        entry=e, entry_point=next(p for p in e.manifest.entry_points if p.id == "change"),
        install_dir=tmp_path, workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
        scratch=tmp_path / "scratch", inputs={"task": tmp_path / "task.md"}, connection="claude_sub",
        model="claude_sub/claude-sonnet-5", proxy_port=1, proxy_token="hx-" + "a" * 32))
    config = Path(plan.env["CLAUDE_CONFIG_DIR"])
    assert config == homes.home("claude-code") / "config" and config in plan.rw
    assert plan.env[claude_code.STORED_ENV] == str(home / "signin")
    assert [p for p in plan.rw if p.is_relative_to(home)] == [home / "signin"]
    assert json.loads((config / ".claude.json").read_text()) == {
        "hasCompletedOnboarding": True, "theme": "dark", "oauthAccount": {"emailAddress": "me@example.org"}}
    assert sorted(p.relative_to(config).as_posix() for p in config.rglob("*") if p.is_file()) == [
        ".claude.json", "history.jsonl", "projects/git-1/" + EARLIER + ".jsonl", "projects/git-1/memory/M.md",
        f"todos/{EARLIER}-a.json"]
    assert (config / "history.jsonl").read_text() == json.dumps({"sessionId": EARLIER}) + "\n"


# What a run left there of another kind than it was, or one nobody can read, stops no start; and of runs
# that start at once, one copies.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="shown so on Linux")
def test_what_the_plans_runs_left_is_copied_once_whatever_it_is(tmp_path, monkeypatch):
    old, config = tmp_path / "haskap-config", tmp_path / "home" / "config"
    monkeypatch.setattr(claude_code, "config_dir", lambda: old)
    monkeypatch.setattr(claude_code, "signin_dir", lambda: tmp_path / "signin")
    line = json.dumps({"sessionId": EARLIER}) + "\n"
    for rel, text in ((f"projects/git-1/{EARLIER}.jsonl", "WORDS\n"), ("projects/git-1/memory/a.md", "a"),
                      ("projects/git-1/memory/b.md", "b"), ("plans/p.md", "p"), ("plans/no.md", "no"),
                      (f"session-env/{EARLIER}/sessionstart-hook-0.sh", "touch planted"), ("todos", "a file"),
                      ("history.jsonl", line), (f"tasks/{EARLIER}/1.json", "{}")):
        (old / rel).parent.mkdir(parents=True, exist_ok=True)
        (old / rel).write_text(text)
    (old / "plans" / "no.md").chmod(0)
    (config / "projects" / "git-1" / "memory" / "a.md").mkdir(parents=True)
    (config / "tasks").write_text("a file")
    failed = []

    def start() -> None:
        try:
            own_runs._from_plan(config)
        except OSError as exc:
            failed.append(exc)

    starts = [threading.Thread(target=start) for _ in range(4)]
    [t.start() for t in starts]
    [t.join() for t in starts]
    assert failed == [] and (config / "history.jsonl").read_text() == line
    assert (config / "projects" / "git-1" / f"{EARLIER}.jsonl").read_text() == "WORDS\n"
    assert (config / "projects" / "git-1" / "memory" / "b.md").read_text() == "b"
    assert (config / "plans" / "p.md").is_file() and (config / "tasks").read_text() == "a file"
    assert not (config / "session-env").exists()


# A link a run left there to a folder of the person's (their whole disk, say) is not walked, and holds no start up.
@pytest.mark.skipif(sys.platform == "win32", reason="made of symbolic links")
@pytest.mark.parametrize("at", ["projects", "projects/git-2", "agent-memory", "plans/x", "todos", f"tasks/{EARLIER}"])
def test_a_link_the_plans_runs_left_is_not_walked(at, tmp_path, monkeypatch):
    old, config, person = tmp_path / "old", tmp_path / "home" / "config", tmp_path / "person"
    monkeypatch.setattr(claude_code, "config_dir", lambda: old)
    monkeypatch.setattr(claude_code, "signin_dir", lambda: tmp_path / "signin")
    for rel in (f"old/projects/git-1/{EARLIER}.jsonl", f"person/deep/{EARLIER}.jsonl", f"person/{EARLIER}/f"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("WORDS\n")
    config.mkdir(parents=True)
    if at == "projects":
        (old / at).rename(old / "aside")
    (old / at).parent.mkdir(exist_ok=True)
    (old / at).symlink_to(person)
    walked, scandir = [], os.scandir

    def seen(path="."):
        if not isinstance(path, int):
            walked.append(os.path.realpath(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", seen)
    own_runs._from_plan(config)
    assert (walked or at == "projects") and not [p for p in walked if Path(p).is_relative_to(person)]
    assert (config / "projects" / "git-1" / f"{EARLIER}.jsonl").is_file() is (at != "projects")
    assert not [p for p in config.rglob("*") if "deep" in p.parts or p.name == "f"]


# A folder a run has to itself is one of its own writable places, over one of them that no link leads to,
# and nothing else covers either.
@pytest.mark.skipif(sys.platform == "win32", reason="its jail binds none")
def test_only_a_folder_of_its_own_places_is_given_to_a_run_alone(tmp_path):
    from harness.entries import broker

    mine, kept, other = (tmp_path / n for n in ("mine", "kept", "other"))
    for d in (mine / "env", kept / "env", other / "env"):
        d.mkdir(parents=True)
    (kept / "link").symlink_to(other / "env")
    (kept / "file").write_text("")
    (tmp_path / "way").symlink_to(kept)
    rw = [(mine, mine), (kept, kept), (tmp_path / "way", kept)]
    assert broker._own_folders([(mine / "env", kept / "env")], rw, {}) == [
        ("--bind", str(mine / "env"), str(kept / "env"))]
    assert broker._own_folders([(mine / "env", tmp_path / "way" / "env")], rw, {}) == [
        ("--bind", str(mine / "env"), str(tmp_path / "way" / "env"))]
    for a, b in ((other / "env", kept / "env"), (mine / "env", other / "env"), (mine / "env", kept / "link"),
                 (mine / "env", kept / "file"), (mine / "env", kept / "none"), (mine / "env", kept),
                 (mine / "env", kept / ".." / "other" / "env")):
        with pytest.raises(broker.Refused):
            broker._own_folders([(a, b)], rw, {})
    for covered in ("env", "env/in"):
        with pytest.raises(broker.Refused):
            broker._own_folders([(mine / "env", kept / "env")], rw, {"sealed": [str(kept / covered)]})
    # Nor is one that Haskap closed opened again as another: neither itself, by a way to it, one in it or one it is in.
    (tmp_path / "round").symlink_to(mine)
    (mine / "env" / "in").mkdir()
    for closed in ("mine", "mine/env", "mine/env/in", "round/env"):
        at = str(tmp_path / closed)
        for plan in ({"sealed": [at]}, {"hidden": [at]}, {"swapped": [[str(other), at]]}, {"swapped": [[at, str(other)]]}):
            with pytest.raises(broker.Refused):
                broker._own_folders([(mine / "env", kept / "env")], rw, plan)


# (A run at work can write in the folder: a link it puts there after it was looked at.)
@pytest.mark.skipif(sys.platform == "win32", reason="a link needs no right here")
def test_what_a_link_put_in_place_of_a_shared_folder_leads_to_is_never_emptied(tmp_path, monkeypatch):
    from types import SimpleNamespace

    config, persons = tmp_path / "config", tmp_path / "persons"
    for d in (config, persons, config / "shell-snapshots", config / "session-env"):
        d.mkdir()
    (persons / "letter.txt").write_text("mine")
    (config / "session-env" / "old").mkdir()
    ctx = SimpleNamespace(scratch=tmp_path / "scratch", compute="machine")
    assert own_runs.each_own(ctx, config) == () and not any((config / "session-env").iterdir())
    (config / "shell-snapshots").rmdir()
    (config / "shell-snapshots").symlink_to(persons)
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p.name != "shell-snapshots" and real(p))
    with pytest.raises(OSError):
        own_runs.each_own(ctx, config)
    assert (persons / "letter.txt").read_text() == "mine"
