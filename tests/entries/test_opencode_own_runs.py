# tests/entries/test_opencode_own_runs.py
# Purpose: OpenCode's own runs (adapters/opencode_adapter/own_runs.py), the pinned program in its
#   real jail against a scripted stand-in of its model: its sessions are kept, and gone on with in
#   another working copy; the project's skills, its formatter and its settings of what is still
#   being made are given, each program checked, none seeing the run's grants; the task's
#   "opencode:" lines; and both its terminals on the run's page.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or OpenCode (or, for its terminal, ttyd) is not installed.

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading

import pytest

from adapters._shared import own_sessions
from adapters.opencode_adapter import own_runs
from harness.entries import install, registry
from harness.runtime import toolchains
from tests.entries.test_kept_home_links import SWAP
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_runs, grant_probe

ENTRY = registry.get("opencode")
INSTALLED = install.program(ENTRY, install.install_dir(ENTRY)).is_file()
jailed = pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works() and INSTALLED),
                            reason="OpenCode is not installed here, or no sandbox")
RUN = {"via": agent_runs.OPENAI}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Makes a project with one commit in ``folder``.
def _repo(folder) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "README.md").write_text("a project\n")
    subprocess.run("git init -q . && git add . && git -c user.name=t -c user.email=t@t commit -q "
                   "-m one", shell=True, cwd=folder, check=True)


@jailed
def test_its_project_and_a_session_that_goes_on(tmp_path):
    ws = tmp_path / "one" / "ws"
    _repo(ws)
    (ws / ".opencode" / "skills" / "look").mkdir(parents=True)
    (ws / ".opencode" / "skills" / "look" / "SKILL.md").write_text(
        "---\nname: look\ndescription: looks\n---\nLOOKSKILL\n")
    (ws / "fmt.sh").write_text("#!/bin/sh\necho \"formatted [$HASKAP_GRANT$HASKAP_OWN_SEARCH]\" "
                               ">> \"$1\"\n")
    (ws / "bad.sh").write_text("#!/bin/sh\ntouch ran-anyway\n")
    (ws / "opencode.json").write_text(json.dumps({
        "formatter": {"mine": {"command": ["sh", str(ws / "fmt.sh"), "$FILE"],
                               "extensions": [".txt"]},
                      "blocked": {"command": ["sh", str(ws / "bad.sh"), "blocked"],
                                  "extensions": [".md"]}},
        "experimental": {"todo": True, "schedules": True}, "model": "x/y"}))
    probe = f"{grant_probe.command()} > probe.txt"
    stand = agent_runs.Stand([
        ("shell", {"command": probe, "description": "d"}), ("skill", {"id": "look"}),
        ("write", {"path": "b.txt", "content": "one\n"}),
        ("write", {"path": "c.md", "content": "two\n"}),
        ("execute", {"code": "return Object.keys(tools.opencode)"}),
        ("grep", {"pattern": "one"}), ("shell", {"command": "touch blocked.txt",
                                                 "description": "d"})], done="FIRSTRUN")
    out, checker = agent_runs.run("opencode", "change", tmp_path / "one", "FIRSTWORDS\n", stand,
                                  **RUN)
    assert out.status == "completed", out
    said = stand.said()
    assert "LOOKSKILL" in said and "the test says no" in said
    assert not (ws / "blocked.txt").exists() and not (ws / "ran-anyway").exists()
    assert (ws / "b.txt").read_text() == "one\nformatted []\n"
    assert (ws / "c.md").read_text() == "two\n"
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert checker.asked.count(probe) == 1
    # What of upstream's is still being made is there when the project turns it on.
    assert "todowrite" in [t["function"]["name"] for t in stand.seen[-1]["tools"]]
    assert "schedule_create" in said      # (Of its Code Mode's own tools.)
    assert "model" in out.detail and "formatter" not in out.detail \
        and "experimental" not in out.detail

    # The next run has another working copy of the project, and the first is gone.
    sid = out.detail.split("opencode: --session ")[1].split("`")[0]
    shutil.copytree(ws, tmp_path / "two" / "ws")
    shutil.rmtree(ws)

    def steps(body):
        return None if "HERE" in json.dumps(body["messages"][-1]) else (
            "shell", {"command": "pwd > where.txt; echo HERE", "description": "d"})

    for line in ("--continue", f"--session {sid} --fork"):
        stand = agent_runs.Stand(steps, done="SECONDRUN")
        out, _ = agent_runs.run("opencode", "change", tmp_path / "two",
                                f"opencode: {line}\nMORE\n", stand, **RUN)
        assert out.status == "completed", out
        assert "FIRSTWORDS" in stand.said() and "FIRSTRUN" in stand.said()
        where = tmp_path / "two" / "ws" / "where.txt"
        assert where.read_text().strip() == str(tmp_path / "two" / "ws")
        where.unlink()
        assert (sid in out.detail) == (line == "--continue")


# While a command of a run puts a link to the person's folder in the place of what OpenCode keeps, again and
# again, another run of the project starts: what Haskap does there reaches nothing of the person's.
@jailed
def test_a_run_that_goes_on_cannot_lead_haskap_to_the_persons_files(tmp_path):
    project, theirs, ws = "one-00000000000000000001", tmp_path / "theirs", tmp_path / "one" / "ws"
    (theirs / "photos").mkdir(parents=True)
    for name in ("letter.txt", "photos/a.png"):
        (theirs / name).write_text("the person's")
    at = own_sessions.Place("opencode", ws, project)
    swapped = own_runs.kept_home(at)[0] / "opencode"
    ws.mkdir(parents=True)
    (ws / "swap.py").write_text(SWAP.replace("print(flush=True)", "open('begun', 'w').close()"))
    stand = agent_runs.Stand([("shell", {"command": (
        f"timeout 6 python3 swap.py {swapped} {theirs} {swapped.parent}/aside; true"),
        "description": "d"})], done="Fine.")
    going = threading.Thread(target=agent_runs.run, args=(
        "opencode", "change", tmp_path / "one", "Go.\n", stand), kwargs={**RUN, "project": project})
    going.start()
    tries, led = 0, 0
    while going.is_alive():
        if (ws / "begun").exists():
            led += swapped.is_symlink()
            tries += 1
            try:
                own_runs.kept_home(at)
            except OSError:
                pass
    going.join()
    assert tries > 20 and led, (tries, led)
    assert sorted(p.name for p in theirs.rglob("*")) == ["a.png", "letter.txt", "photos"]


@jailed
def test_its_options(tmp_path):
    _repo(tmp_path / "ws")
    (tmp_path / "ws" / "note.txt").write_text("NOTEWORDS\n")
    step = [("shell", {"command": "pwd > where.txt", "description": "d"})]
    stand = agent_runs.Stand(step)
    out, _ = agent_runs.run("opencode", "change", tmp_path, "opencode: --worktree side\nGo.\n",
                            stand, **RUN)
    assert out.status == "completed", out
    side = tmp_path / "ws" / own_runs.WORKTREES / "side"
    assert (side / "where.txt").read_text().strip() == str(side)
    stand = agent_runs.Stand()
    out, _ = agent_runs.run(
        "opencode", "change", tmp_path,
        "opencode: --agent plan --file note.txt --title Mine --thinking\nGo.\n", stand, **RUN)
    assert out.status == "completed" and "NOTEWORDS" in stand.said(), out
    with pytest.raises(ValueError, match="no session ses_"):
        agent_runs.run("opencode", "change", tmp_path,
                       "opencode: --session ses_0000000000000000\nGo.\n", stand, **RUN)


# Its picture tool, there when a connection makes images, asks Haskap's image route.
@jailed
def test_it_makes_a_picture(tmp_path, monkeypatch):
    from harness.runtime import images

    monkeypatch.setattr(images, "connected_payer", lambda: "openai")
    stand = agent_runs.Stand([("experimental_image_generate", {"prompt": "a cat",
                                                               "path": "cat.png"}),
                              ("shell", {"command": "sleep 3", "description": "d"})])
    out, _ = agent_runs.run("opencode", "change", tmp_path, "Draw a cat.\n", stand, **RUN)
    assert out.status == "completed", out
    assert stand.pictures, stand.said()[-1500:]
    req = images.read(json.dumps(stand.pictures[0]).encode(), "application/json")
    assert images.price_of("openai", req.model) is not None
    made = [p for p in (tmp_path / "ws").rglob("*.png")]
    assert made and made[0].read_bytes() == agent_runs.PNG, stand.said()[-1500:]


# OpenCode's terminal takes the first model of the list when it is asked before it has read its settings: the
# run's own stays there, whatever small model names the sessions.
@pytest.mark.parametrize("small", ["gpt-4.1-nano", "gpt-4.1-mini"])
def test_the_runs_own_model_stays_the_first(small):
    own = {"name": "gpt-4.1-mini", "limit": {"context": 1000, "output": 100}}
    doc = {"providers": {"haskap": {"models": {"gpt-4.1-mini": own}}}}
    own_runs.small_model(doc, small, {})
    models = doc["providers"]["haskap"]["models"]
    assert next(iter(models)) == "gpt-4.1-mini"
    assert models["gpt-4.1-mini"] == own
    assert small in models and doc["agents"]["title"]["model"] == f"haskap/{small}"


# Its terminals: what it does and what the person's "!" lines run is checked, and its session is
# there for the next run.
@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
@pytest.mark.parametrize("line", ["opencode: --small-model gpt-4.1-nano\n", "opencode: --mini\n"])
def test_its_terminal(tmp_path, line):
    _repo(tmp_path / "ws")
    stand = agent_runs.Stand([
        ("shell", {"command": f"echo typed > typed.txt; {grant_probe.command()} > probe.txt",
                   "description": "d"}),
        ("shell", {"command": "touch blocked.txt", "description": "d"})], done="FIRSTANSWER")
    with agent_runs.terminal("opencode", tmp_path, line + "Write typed.txt.\n", stand,
                             **RUN) as (s, page, checker):
        s.expect("FIRSTANSWER", 60)
        s.rest(1.5)
        for words in ("echo own > own.txt", "touch blocked-own.txt",
                      "opencode session list --standalone > sessions.txt 2>&1"):
            s.type("!")
            s.rest(0.8)
            s.enter(words)
            s.rest(3)
            # (Listing its sessions starts OpenCode once more: some seconds on a busy computer.)
            for _ in range(30 if "sessions.txt" in words else 0):
                if (tmp_path / "ws" / "sessions.txt").stat().st_size:
                    break
                s.rest(1)
            s.type(b"\x1b")
            s.rest(1)
        s.enter("/exit")
        assert s.ended(), agent_runs.letters(s.drawn)[-800:]
    assert page.outcome.status == "completed", page.outcome
    # Its session is named by the small model its line gives, on the run's model otherwise.
    small = {"gpt-4.1-nano"} if "--small-model" in line else set()
    assert {b["model"] for b in stand.seen if not b.get("tools")} - {"gpt-4.1-mini"} == small
    assert {b["model"] for b in stand.seen if b.get("tools")} == {"gpt-4.1-mini"}
    ws = tmp_path / "ws"
    assert (ws / "typed.txt").read_text() == "typed\n" and (ws / "own.txt").read_text() == "own\n"
    assert not (ws / "blocked.txt").exists() and not (ws / "blocked-own.txt").exists()
    assert "touch blocked-own.txt" in checker.asked
    # Its other commands work there too.
    assert "ses_" in (ws / "sessions.txt").read_text(), (ws / "sessions.txt").read_text()[-600:]
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert "opencode: --session ses_" in page.outcome.detail
    stand = agent_runs.Stand()
    out, _ = agent_runs.run("opencode", "change", tmp_path, "opencode: --continue\nMore.\n", stand,
                            **RUN)
    assert out.status == "completed" and "FIRSTANSWER" in stand.said(), out


@pytest.mark.parametrize("line, terminal, why", [
    ("--model a/b", False, "chosen in Haskap"), ("--auto", True, "every command is checked"),
    ("--mini", False, "only in its terminal"), ("--worktree", True, "without its terminal"),
    ("--agent plan", True, "only with --mini"), ("--fork", False, "goes with"),
    ("--continue --session last", False, "not both")])
def test_an_option_that_is_not_given_says_why(line, terminal, why):
    with pytest.raises(ValueError, match=why):
        own_runs.read(f"opencode: {line}\n", terminal)


# Every option of the pinned version is given, or refused with a reason.
@pytest.mark.skipif(not INSTALLED, reason="OpenCode is not installed here")
def test_every_option_of_the_pinned_version_is_known():
    program = str(install.program(ENTRY, install.install_dir(ENTRY)))
    known = {*own_runs.VALUED, *own_runs.ALONE, *own_runs.EITHER, *own_runs.REFUSED,
             "--help", "--version", "--wizard", "--completions", "--log-level"}
    for command in ((), ("run",), ("mini",)):
        assert agent_runs.options(program, *command) - known == set(), command
