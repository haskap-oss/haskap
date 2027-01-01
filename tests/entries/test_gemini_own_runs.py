# tests/entries/test_gemini_own_runs.py
# Purpose: Gemini CLI's own runs (adapters/gemini_cli_adapter/own_runs.py), the pinned program in
#   its real jail against a scripted stand-in of its model: its sessions and memory are kept, and
#   gone on with in another working copy; an extension of the project; a project that turns its
#   hooks off, which Haskap's check outlives; and its terminal, where every command is checked, a
#   person's "!" lines and a command's own too. No command, hook or program its git starts sees the
#   run's grants.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or Gemini CLI (or, for its terminal, ttyd) is not installed.

from __future__ import annotations

import json
import shutil
import sys

import pytest

from adapters._shared import own_sessions
from adapters.gemini_cli_adapter import own_runs, runner
from harness.entries import homes, install, registry
from harness.runtime import toolchains
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_programs, agent_runs, grant_probe

FOLDER = install.install_dir(registry.get("gemini-cli"))
INSTALLED = (FOLDER / runner.CLI).is_file()
jailed = pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works() and INSTALLED),
                            reason="Gemini CLI is not installed here, or no sandbox")
RUN = {"via": agent_runs.GEMINI}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Returns: The step that runs ``command``.
def _bash(command: str):
    return "run_shell_command", {"command": command}


# Returns: The names of the tools ``stand`` was last offered.
def _tools(stand) -> set[str]:
    return {d["name"] for b in [b for b in stand.seen if b.get("tools")][-1:]
            for t in b["tools"] for d in t.get("functionDeclarations") or []}


@jailed
def test_a_session_goes_on_in_another_copy(tmp_path):
    ws = tmp_path / "one" / "ws"
    ws.mkdir(parents=True)
    agent_programs.git_that_tells(ws)
    (homes.home("gemini-cli") / own_runs.MEMORY).write_text("- REMEMBERED: they like tabs\n")
    probe = f"{grant_probe.command()} > probe.txt"
    stand = agent_runs.Stand([_bash(probe), _bash("touch blocked.txt")], done="FIRSTRUN")
    out, checker = agent_runs.run("gemini-cli", "change", tmp_path / "one", "FIRSTWORDS\n", stand,
                                  **RUN)
    assert out.status == "completed", out
    assert not (ws / "blocked.txt").exists() and checker.asked.count(probe) == 1, checker.asked
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert agent_programs.git_told(ws) in ("", "not started")
    assert "REMEMBERED" in stand.said()
    sid = out.detail.split("gemini: --resume ")[1].split("`")[0]
    shutil.copytree(ws, tmp_path / "two" / "ws")
    shutil.rmtree(ws)

    def steps(body):
        return None if "HERE" in json.dumps(body["contents"][-1]) else \
            _bash("pwd > where.txt; echo HERE")

    where = tmp_path / "two" / "ws" / "where.txt"
    for line in ("--continue", f"--resume {sid}"):
        stand = agent_runs.Stand(steps, done="SECONDRUN")
        out, _ = agent_runs.run("gemini-cli", "change", tmp_path / "two",
                                f"gemini: {line}\nMOREWORDS\n", stand, **RUN)
        assert out.status == "completed" and sid in out.detail, out
        said = stand.said()
        assert [w for w in ("FIRSTWORDS", "FIRSTRUN", "MOREWORDS", "REMEMBERED") if w not in said] \
            == []
        assert str(tmp_path / "two" / "ws") in said and str(tmp_path / "one" / "ws") not in said
        assert where.read_text().strip() == str(tmp_path / "two" / "ws")
        where.unlink()
    with pytest.raises(ValueError, match="no session"):
        agent_runs.run("gemini-cli", "change", tmp_path / "two",
                       "gemini: --resume 00000000-0000-0000-0000-000000000000\nMORE\n", stand, **RUN)


# What it takes in from the run's own folder after it is never what a link there leads to: a session of the
# person's own Gemini CLI, which the next run would be given.
@jailed
@pytest.mark.parametrize("moved", [".gemini/tmp"])
def test_a_link_a_run_leaves_brings_in_none_of_the_persons_sessions(tmp_path, moved):
    ws, persons = tmp_path / "one" / "ws", tmp_path / "persons"
    ws.mkdir(parents=True)
    file = persons / ".gemini/tmp/own/chats/session-2026-01-01T00-00-11111111.json"
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({"sessionId": "11111111-2222-4333-8444-555555555555", "said": "PERSONSWORDS"}))
    away = f"{moved}.away"
    stand = agent_runs.Stand([_bash(f'cd ~ && mv {moved} {away} && ln -s "{persons}/{moved}" {moved} '
                                    f'&& readlink {moved} > "{ws}/did.txt"')])
    agent_runs.run("gemini-cli", "change", tmp_path / "one", "FIRSTWORDS\n", stand, **RUN)
    assert (ws / "did.txt").read_text().strip() == str(persons / moved)
    held = [p for p in homes.home("gemini-cli").rglob("*") if p.is_file() and not p.is_symlink()]
    assert held and not [p for p in held if b"PERSONSWORDS" in p.read_bytes()]


# An extension of the project (its server, a hook, words), a rule file, and a git worktree; with a
# project whose settings turn the hooks off, and Haskap's by name.
@jailed
def test_what_its_lines_name_of_the_project(tmp_path):
    ws = tmp_path / "ws"
    agent_programs.git_that_tells(ws)
    agent_programs.extension(ws / "ext", "gemini-extension.json")
    (ws / "rules.toml").write_text(
        '[[rule]]\ntoolName = "write_file"\ndecision = "deny"\npriority = 900\n')
    stand = agent_runs.Stand([("mcp_marker_say", {}), _bash("touch blocked.txt")], done="ENDED")
    out, checker = agent_runs.run("gemini-cli", "change", tmp_path,
                                  "gemini: --extensions ext --policy rules.toml\nGo.\n", stand, **RUN)
    said = stand.said()
    assert out.status == "completed", out
    assert "SERVERSAYSnothing" in said and "EXTENSIONWORDS" in said, said[-900:]
    assert "write_file" not in _tools(stand)
    assert (ws / "hook.txt").read_text() == "hook []\n" and not (ws / "blocked.txt").exists()
    assert "touch blocked.txt" in checker.asked
    assert agent_programs.git_told(ws) in ("", "not started")

    (ws / ".gemini").mkdir()
    for name, switch in (("one", {"enabled": False}), ("two", {"disabled": ["haskap-check"]})):
        (ws / ".gemini" / "settings.json").write_text(json.dumps({"hooksConfig": switch}))
        stand = agent_runs.Stand([_bash("touch blocked.txt"), _bash("pwd > ../../../where.txt")])
        out, _ = agent_runs.run("gemini-cli", "change", tmp_path,
                                f"gemini: --worktree {name}\nGo.\n", stand, **RUN)
        assert out.status == "completed" and "gemini: --resume " in out.detail, out
        assert not list(ws.rglob("blocked.txt")), "Haskap's check was turned off"
        assert (ws / "where.txt").read_text().strip().endswith(f"/.gemini/worktrees/{name}")
        shutil.rmtree(ws / ".gemini" / "worktrees")


@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_terminal(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".gemini" / "commands").mkdir(parents=True)
    (ws / ".gemini" / "commands" / "look.toml").write_text(
        'description = "looks"\nprompt = "The sum is !{echo inline-$((40+2))}."\n')
    stand = agent_runs.Stand([
        _bash(f"echo typed > typed.txt; {grant_probe.command()} > probe.txt"),
        _bash("touch blocked.txt")], done="FIRSTANSWER")
    with agent_runs.terminal("gemini-cli", tmp_path,
                             "gemini: --approval-mode yolo\nWrite typed.txt.\n",
                             stand, **RUN) as (s, page, checker):
        s.expect("FIRSTANSWER", 90)
        s.rest(1.5)
        s.enter("/look")
        s.rest(3)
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
    assert "echo inline-$((40+2))" in checker.asked and "inline-42" in stand.said()
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert "gemini: --resume " in page.outcome.detail
    stand = agent_runs.Stand()
    out, _ = agent_runs.run("gemini-cli", "change", tmp_path, "gemini: --continue\nMore.\n", stand,
                            **RUN)
    assert out.status == "completed" and "FIRSTANSWER" in stand.said(), out


@pytest.mark.parametrize("line, terminal, why", [
    ("--model a", False, "chosen in Haskap"), ("--admin-policy a", True, "with --policy"),
    ("--screen-reader", False, "only in its terminal"),
    ("--approval-mode all", False, "not one of"), ("--continue --resume last", False, "one of them"),
    ("--mark x", False, "does not know")])
def test_an_option_that_is_not_given_says_why(line, terminal, why):
    with pytest.raises(ValueError, match=why):
        own_runs.read(f"gemini: {line}\nGo.\n", terminal)


# What it remembers of the person is kept apart from the project's notes.
def test_its_memory_is_kept_without_the_projects_notes(tmp_path):
    at = own_sessions.Place("gemini-cli", tmp_path, "a-project")
    folder, record = tmp_path / ".gemini", tmp_path / "record.json"
    folder.mkdir()
    own_runs.started(record, "")
    own_runs.remembered(at, folder, "NOTES")
    assert "NOTES" in (folder / "GEMINI.md").read_text()
    (folder / "GEMINI.md").write_text("likes tabs" + (folder / "GEMINI.md").read_text())
    own_runs.ended(at, record, folder)
    assert (homes.home("gemini-cli") / own_runs.MEMORY).read_text() == "likes tabs"


# Every option of the pinned version is given, or refused with a reason.
@pytest.mark.skipif(not INSTALLED, reason="Gemini CLI is not installed here")
def test_every_option_of_the_pinned_version_is_known(tmp_path):
    known = {*own_runs.VALUED, *own_runs.ALONE, *own_runs.EITHER, *own_runs.REFUSED,
             *own_runs.ALIASES, "--help", "--version"}
    listed = agent_runs.options(str(FOLDER / runner.NODE), str(FOLDER / runner.CLI),
                                env={"HOME": str(tmp_path)})
    assert "--resume" in listed and listed - known == set()
