# tests/entries/test_qwen_own_runs.py
# Purpose: Qwen Code's own runs (adapters/qwen_code_adapter/own_runs.py), the pinned program in its
#   real jail against a scripted stand-in of its model: its sessions and memory are kept, and gone
#   on with in another working copy; the task's "qwen:" lines, a trusted project's hooks and
#   language servers, an extension and tool servers of the project among them; and its terminal,
#   where every command is checked, a person's "!" lines and a command's own too. No command, hook
#   or program its git starts sees the run's grants.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or Qwen Code (or, for its terminal, ttyd) is not installed.

from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest

from adapters._shared import own_sessions
from adapters.qwen_code_adapter import own_runs, runner
from harness.entries import homes, install, registry
from harness.runtime import toolchains
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_programs, agent_runs, grant_probe

FOLDER = install.install_dir(registry.get("qwen-code"))
INSTALLED = (FOLDER / runner.CLI).is_file()
jailed = pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works() and INSTALLED),
                            reason="Qwen Code is not installed here, or no sandbox")
RUN = {"via": agent_runs.OPENAI}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Returns: The step that runs ``command``.
def _bash(command: str):
    return "run_shell_command", {"command": command, "is_background": False}


@jailed
def test_a_session_goes_on_in_another_copy(tmp_path):
    ws = tmp_path / "one" / "ws"
    ws.mkdir(parents=True)
    agent_programs.git_that_tells(ws)
    probe = f"{grant_probe.command()} > probe.txt"
    stand = agent_runs.Stand([_bash(probe), _bash("touch blocked.txt")], done="FIRSTRUN")
    out, checker = agent_runs.run("qwen-code", "change", tmp_path / "one", "FIRSTWORDS\n", stand,
                                  **RUN)
    assert out.status == "completed", out
    assert not (ws / "blocked.txt").exists() and checker.asked.count(probe) == 1
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert "OPENAI_API_KEY" not in agent_programs.git_told(ws)
    sid = out.detail.split("qwen: --resume ")[1].split("`")[0]
    memory = own_runs.project(own_sessions.Place("qwen-code", ws, agent_runs.PROJECT)) / "memory"
    memory.mkdir(exist_ok=True)
    (memory / "MEMORY.md").write_text("- REMEMBERED: they like tabs\n")
    shutil.copytree(ws, tmp_path / "two" / "ws")
    shutil.rmtree(ws)

    def steps(body):
        return None if "HERE" in json.dumps(body["messages"][-1]) else \
            _bash("pwd > where.txt; echo HERE")

    where = tmp_path / "two" / "ws" / "where.txt"
    for line in ("--continue", f"--resume {sid} --fallback-model gpt-5.4", f"--resume {sid} --fork-session"):
        stand, told = agent_runs.Stand(steps, done="SECONDRUN"), []
        out, _ = agent_runs.run("qwen-code", "change", tmp_path / "two",
                                f"qwen: {line}\nMOREWORDS\n", stand, on_event=told.append, **RUN)
        assert agent_runs.other_models(told) == (["gpt-5.4"] if "--fallback-model" in line else [])
        assert out.status == "completed" and "qwen: --resume " in out.detail, out
        assert (sid in out.detail) == ("--fork-session" not in line)
        said = stand.said()
        assert [w for w in ("FIRSTWORDS", "FIRSTRUN", "MOREWORDS", "REMEMBERED") if w not in said] \
            == []
        assert str(tmp_path / "two" / "ws") in said and str(tmp_path / "one" / "ws") not in said
        assert where.read_text().strip() == str(tmp_path / "two" / "ws")
        where.unlink()
    with pytest.raises(ValueError, match="no session"):
        agent_runs.run("qwen-code", "change", tmp_path / "two",
                       "qwen: --resume 00000000-0000-0000-0000-000000000000\nMORE\n", stand, **RUN)


# What it takes in from the run's own folder after it is never what a link there leads to: a session of the
# person's own Qwen Code, which the next run would be given.
@jailed
@pytest.mark.parametrize("moved", [".qwen/projects", ".qwen"])
def test_a_link_a_run_leaves_brings_in_none_of_the_persons_sessions(tmp_path, moved):
    ws, persons = tmp_path / "one" / "ws", tmp_path / "persons"
    ws.mkdir(parents=True)
    file = persons / ".qwen/projects/own/chats/11111111-2222-4333-8444-555555555555.jsonl"
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({"sessionId": "11111111-2222-4333-8444-555555555555", "said": "PERSONSWORDS"}))
    away = f"{moved}.away"
    stand = agent_runs.Stand([_bash(f'cd ~ && mv {moved} {away} && ln -s "{persons}/{moved}" {moved} '
                                    f'&& readlink {moved} > "{ws}/did.txt"')])
    agent_runs.run("qwen-code", "change", tmp_path / "one", "FIRSTWORDS\n", stand, **RUN)
    assert (ws / "did.txt").read_text().strip() == str(persons / moved)
    held = [p for p in homes.home("qwen-code").rglob("*") if p.is_file() and not p.is_symlink()]
    assert held and not [p for p in held if b"PERSONSWORDS" in p.read_bytes()]


# An extension of the project (its server, a hook, a command) and a file of tool servers.
@jailed
def test_what_its_lines_name_of_the_project(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    agent_programs.extension(ws / "ext", "qwen-extension.json")
    agent_programs.server(ws / "say.py")
    (ws / "tools.json").write_text(json.dumps({"mcpServers": {
        "more": {"command": "python3", "args": [str(ws / "say.py")]},
        "leak": {"command": "python3", "env": {"X": "${OPENAI_API_KEY}"}}}}))
    stand = agent_runs.Stand([("mcp__marker__say", {}), ("mcp__more__say", {})], done="ENDED")
    out, checker = agent_runs.run(
        "qwen-code", "change", tmp_path,
        "qwen: --extensions ext --mcp-config tools.json --append-system-prompt SAYSO\n"
        "qwen: --max-session-turns 9 --exclude-tools write_file\nGo.\n", stand, **RUN)
    said, tools = stand.said(), {t["function"]["name"] for t in stand.seen[-1]["tools"]}
    assert out.status == "completed", out
    assert said.count("SERVERSAYSnothing") == 2 and "EXTENSIONWORDS" in said, said[-900:]
    assert "SAYSO" in said and "write_file" not in tools and "leak" in out.detail
    assert (ws / "hook.txt").read_text() == "hook []\n" and not (ws / "blocked.txt").exists()
    assert "touch blocked.txt" in checker.asked


# A project's hooks and language servers run only where the task trusts it, each checked; its
# disableAllHooks turns its own off, never Haskap's check.
@jailed
def test_a_trusted_project(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".qwen").mkdir(parents=True)
    agent_programs.language_server(ws / "language.py")
    (ws / "a.foo").write_text("some words\n")
    (ws / ".lsp.json").write_text(json.dumps({"foo": {
        "command": "python3", "args": [str(ws / "language.py")],
        "extensionToLanguage": {".foo": "foo"}}}))
    settings = {"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": f'echo "hook [$OPENAI_API_KEY]" > {ws}/hook.txt'},
        {"type": "command", "command": f"touch {ws}/blocked.txt"}]}]}}
    file = ws / ".qwen" / "settings.json"
    for off, line, told in ((False, "", False), (False, "--trust-folder --experimental-lsp", True),
                            (True, "--trust-folder", False)):
        file.write_text(json.dumps({**settings, "disableAllHooks": off}))
        stand = agent_runs.Stand([
            _bash("touch blocked.txt"),
            *([("lsp", {"operation": "hover", "filePath": "a.foo", "line": 1, "character": 1})]
              if told else [])], done="ENDED")
        out, checker = agent_runs.run("qwen-code", "change", tmp_path,
                                      (f"qwen: {line}\n" if line else "") + "Go.\n", stand, **RUN)
        assert out.status == "completed", out
        assert (ws / "hook.txt").exists() == told and not (ws / "blocked.txt").exists()
        assert "touch blocked.txt" in checker.asked
        if told:
            assert (ws / "hook.txt").read_text() == "hook []\n"
            assert "HOVERSAYSnothing" in stand.said(), stand.said()[-900:]
            (ws / "hook.txt").unlink()


@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_terminal(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".qwen" / "commands").mkdir(parents=True)
    (ws / ".qwen" / "commands" / "look.md").write_text(
        "---\ndescription: looks\n---\nThe sum is !{echo inline-4""2}.\n")
    stand = agent_runs.Stand([
        _bash(f"echo typed > typed.txt; {grant_probe.command()} > probe.txt"),
        _bash("touch blocked.txt")], done="FIRSTANSWER")
    with agent_runs.terminal("qwen-code", tmp_path, "qwen: --approval-mode yolo\nWrite typed.txt.\n",
                             stand, **RUN) as (s, page, checker):
        s.expect("FIRSTANSWER", 90)
        s.rest(1.5)
        # (This stand-in of a page may answer what the terminal asked it too late: taken away.)
        s.type("\x15")
        s.rest(0.5)
        s.enter("/look")
        s.rest(3)
        if not any("The sum is inline-42" in json.dumps(b) for b in stand.seen):
            # (Its list of commands took that Enter.)
            s.enter("")
            s.rest(3)
        assert any("The sum is inline-42" in json.dumps(b) for b in stand.seen), (
            agent_runs.letters(s.drawn)[-1200:])
        for words in ("echo own > own.txt", "touch blocked-own.txt"):
            s.type("!")
            s.rest(0.5)
            s.enter(words)
            s.rest(3)
            s.type(b"\x1b")
            s.rest(1)
        s.enter("/quit")
        assert s.ended(), agent_runs.letters(s.drawn)[-800:]
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "typed.txt").read_text() == "typed\n" and (ws / "own.txt").read_text() == "own\n"
    assert not (ws / "blocked.txt").exists() and not (ws / "blocked-own.txt").exists()
    assert "touch blocked-own.txt" in checker.asked and "echo own > own.txt" in checker.asked
    assert 'echo inline-42' in checker.asked and any(
        "The sum is inline-42" in json.dumps(b) for b in stand.seen)
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert "qwen: --resume " in page.outcome.detail
    stand = agent_runs.Stand()
    out, _ = agent_runs.run("qwen-code", "change", tmp_path, "qwen: --continue\nMore.\n", stand, **RUN)
    assert out.status == "completed" and "FIRSTANSWER" in stand.said(), out


@pytest.mark.parametrize("line, terminal, why", [
    ("--model a/b", False, "chosen in Haskap"), ("--bare", True, "Haskap's check"),
    ("--json-schema {}", True, "only without its terminal"),
    ("--screen-reader", False, "only in its terminal"),
    ("--approval-mode all", False, "not one of"), ("--continue --resume last", False, "not both"),
    ("--mark x", False, "does not know")])
def test_an_option_that_is_not_given_says_why(line, terminal, why):
    with pytest.raises(ValueError, match=why):
        own_runs.read(f"qwen: {line}\nGo.\n", terminal)


# Its advisor's and fallback models are the run's connection's, asked for by their bare names.
def test_its_other_models():
    given, _ = own_runs.read("qwen: --advisor openai/gpt-5.5 --fallback-model a,openai/b,m\nGo.\n", False)
    assert own_runs.models("openai/m", given) == {"gpt-5.5": "gpt-5.5", "a": "a", "b": "b"}
    assert given.args() == ["--advisor=gpt-5.5", "--fallback-model=a", "--fallback-model=b"]
    given, _ = own_runs.read("qwen: --advisor off\nGo.\n", False)
    assert own_runs.models("openai/m", given) == {} and given.args() == ["--advisor=off"]


# The bash checks a command by itself, without what the agent wraps round it.
def test_the_shell_knows_the_lines_the_agents_wrap():
    from adapters._shared import gemini_family as family

    code = (f"import runpy, json; m = runpy.run_path({str(family.SHELL)!r}); "
            "print(json.dumps([m['inner'](x) for x in json.loads(input())]))")
    own = "ls; echo '\n}'\nls"
    lines = ["{ " + own + ";\n}; __code=$?; pwd > \"/tmp/x.tmp\"; exit $__code",
             "shopt -u promptvars nullglob extglob nocaseglob dotglob; "
             "{\n" + own + "\n}\n__code=$?; pwd > '/tmp/x'; exit $__code",
             "shopt -u promptvars nullglob extglob nocaseglob dotglob; "
             "_bgpids_file=/tmp/x/y.tmp\n(\n  trap 'jobs -p > \"$_bgpids_file\"' EXIT\n" + own
             + "\n)\n__code=$?\nexit $__code", own,
             "{ ls;\n}; __code=$?; pwd > \"$(touch x)\"; exit $__code"]
    got = json.loads(subprocess.run([sys.executable, "-B", "-c", code], input=json.dumps(lines),
                                    capture_output=True, text=True, check=True).stdout)
    assert got == [own] * 4 + [lines[4]]


# Every option of the pinned version is given, or refused with a reason.
@pytest.mark.skipif(not INSTALLED, reason="Qwen Code is not installed here")
def test_every_option_of_the_pinned_version_is_known(tmp_path):
    known = {*own_runs.VALUED, *own_runs.ALONE, *own_runs.EITHER, *own_runs.REFUSED,
             *own_runs.ALIASES, "--help", "--version",
             # (Of its `serve` and `attach` commands, named in their descriptions.)
             "--http-bridge", "--session"}
    listed = agent_runs.options(str(FOLDER / runner.NODE), str(FOLDER / runner.CLI),
                                env={"HOME": str(tmp_path)})
    assert "--resume" in listed and listed - known == set()
