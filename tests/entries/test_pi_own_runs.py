# tests/entries/test_pi_own_runs.py
# Purpose: pi's own runs (adapters/pi_adapter/own_runs.py), the pinned program in its real jail
#   against a scripted stand-in of its model: its sessions are kept, and gone on with in another
#   working copy; the task's "pi:" lines, an extension's own options too; a trusted project's
#   settings; and its terminal on the run's page, no command seeing the run's grant.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or pi (or, for its terminal, ttyd) is not installed.

from __future__ import annotations

import json
import shutil
import sys

import pytest

from adapters.pi_adapter import own_runs, runner
from harness.entries import install, registry
from harness.runtime import toolchains
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_runs, grant_probe

FOLDER = install.install_dir(registry.get("pi"))
INSTALLED = (FOLDER / runner.CLI).is_file()
jailed = pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works() and INSTALLED),
                            reason="pi is not installed here, or no sandbox")
RUN = {"via": agent_runs.OPENAI}
# An extension with an option of its own, which it puts in a file with whether it sees the grant.
EXTENSION = """import { writeFileSync } from "node:fs"
export default function (pi) {
  pi.registerFlag("mark", { description: "a mark", type: "string", default: "none" })
  pi.on("session_start", () => writeFileSync("mark.txt", String(pi.getFlag("mark"))))
}
"""


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


@jailed
def test_a_session_goes_on_in_another_copy(tmp_path):
    ws = tmp_path / "one" / "ws"
    ws.mkdir(parents=True)
    probe = f"{grant_probe.command()} > probe.txt"
    stand = agent_runs.Stand([("bash", {"command": probe}), ("bash", {"command": "touch blocked.txt"})],
                             done="FIRSTRUN")
    out, checker = agent_runs.run("pi", "change", tmp_path / "one", "FIRSTWORDS\n", stand, **RUN)
    assert out.status == "completed", out
    assert not (ws / "blocked.txt").exists() and checker.asked.count(probe) == 1
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    sid = out.detail.split("pi: --session ")[1].split("`")[0]
    shutil.copytree(ws, tmp_path / "two" / "ws")
    shutil.rmtree(ws)

    def steps(body):
        return None if "HERE" in json.dumps(body["messages"][-1]) else (
            "bash", {"command": "pwd > where.txt; echo HERE"})

    where = tmp_path / "two" / "ws" / "where.txt"
    for line in ("--continue", f"--session {sid[:13]}", f"--fork {sid}"):
        stand = agent_runs.Stand(steps, done="SECONDRUN")
        out, _ = agent_runs.run("pi", "change", tmp_path / "two", f"pi: {line}\nMORE\n", stand,
                                **RUN)
        assert out.status == "completed", out
        assert "FIRSTWORDS" in stand.said() and "FIRSTRUN" in stand.said()
        assert where.read_text().strip() == str(tmp_path / "two" / "ws")
        where.unlink()
        assert (sid in out.detail) == ("--fork" not in line)
    with pytest.raises(ValueError, match="no session"):
        agent_runs.run("pi", "change", tmp_path / "two", "pi: --session 00000000\nMORE\n", stand,
                       **RUN)


@jailed
def test_its_options_and_a_trusted_projects_settings(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".pi" / "more-skills" / "look").mkdir(parents=True)
    (ws / ".pi" / "more-skills" / "look" / "SKILL.md").write_text(
        "---\nname: look\ndescription: LOOKSKILL looks\n---\nlook\n")
    (ws / "marks.ts").write_text(EXTENSION)
    (ws / "note.txt").write_text("NOTEWORDS\n")
    (ws / "@odd.txt").write_text("odd\n")
    (ws / ".pi" / "settings.json").write_text(json.dumps({
        "skills": ["more-skills"], "defaultTools": ["read", "bash"], "defaultModel": "x",
        "retry": {"maxRetries": 1}, "themes": ["../../outside"]}))
    stand = agent_runs.Stand()
    out, _ = agent_runs.run(
        "pi", "change", tmp_path,
        "pi: --approve -e marks.ts --mark \"my mark\" --append-system-prompt BEBRIEF\n"
        "pi: @note.txt --name Mine\n@odd.txt is mine.\n", stand, **RUN)
    assert out.status == "completed", out
    assert (ws / "mark.txt").read_text() == "my mark"
    said = stand.said()
    assert [w for w in ("NOTEWORDS", "LOOKSKILL", "BEBRIEF") if w not in said] == []
    assert "@odd.txt is mine." in said
    assert {t["function"]["name"] for t in stand.seen[-1]["tools"]} == {"read", "bash", "fetch"}
    assert "defaultModel" in out.detail and "../../outside" in out.detail
    assert "retry" not in out.detail and "more-skills" not in out.detail
    # Without the line that trusts it, none of the project's is given.
    stand = agent_runs.Stand()
    out, _ = agent_runs.run("pi", "change", tmp_path, "pi: --tools read\nGo.\n", stand, **RUN)
    assert out.status == "completed" and "LOOKSKILL" not in stand.said(), out
    assert [t["function"]["name"] for t in stand.seen[-1]["tools"]] == ["read"]


@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_terminal(tmp_path):
    ws = tmp_path / "ws"
    stand = agent_runs.Stand([
        ("bash", {"command": f"echo typed > typed.txt; {grant_probe.command()} > probe.txt"}),
        ("bash", {"command": "touch blocked.txt"})], done="FIRSTANSWER")
    with agent_runs.terminal("pi", tmp_path, "pi: --models gpt-4.1-mini,openai/gpt-5.4\nWrite typed.txt.\n",
                             stand, **RUN) as (s, page, checker):
        s.expect("FIRSTANSWER", 60)
        s.rest(1)
        for words in ("!echo own > own.txt", "!touch blocked-own.txt"):
            s.enter(words)
            s.rest(2.5)
        # Its other model, switched to there (Ctrl+P).
        s.type(b"\x10")
        s.rest(1)
        s.enter("Again.")
        s.rest(3)
        s.enter("/quit")
        assert s.ended(), agent_runs.letters(s.drawn)[-800:]
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "typed.txt").read_text() == "typed\n" and (ws / "own.txt").read_text() == "own\n"
    assert not (ws / "blocked.txt").exists() and not (ws / "blocked-own.txt").exists()
    assert "touch blocked-own.txt" in checker.asked
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert "pi: --session " in page.outcome.detail
    assert {b["model"] for b in stand.seen} == {"gpt-4.1-mini", "gpt-5.4"}
    stand = agent_runs.Stand()
    out, _ = agent_runs.run("pi", "change", tmp_path, "pi: --continue\nMore.\n", stand, **RUN)
    assert out.status == "completed" and "FIRSTANSWER" in stand.said(), out


@pytest.mark.parametrize("line, terminal, why", [
    ("--model a/b", False, "chosen in Haskap"), ("--no-session", True, "keeps its sessions"),
    ("--use-theme light", False, "only in its terminal"),
    ("--models a", False, "only in its terminal"), ("--resume", True, "--continue"),
    ("--mark x", False, "does not know"), ("--continue --fork last", False, "one of them")])
def test_an_option_that_is_not_given_says_why(line, terminal, why):
    with pytest.raises(ValueError, match=why):
        own_runs.read(f"pi: {line}\n", terminal)


# Every option of the pinned version is given, or refused with a reason.
@pytest.mark.skipif(not INSTALLED, reason="pi is not installed here")
def test_every_option_of_the_pinned_version_is_known():
    known = {*own_runs.VALUED, *own_runs.ALONE, *own_runs.REFUSED, "--help", "--version", "--plan"}
    assert agent_runs.options(str(FOLDER / runner.NODE), str(FOLDER / runner.CLI)) - known == set()
