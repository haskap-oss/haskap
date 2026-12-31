# tests/entries/test_runs_at_once.py
# Purpose: What two runs of one coding agent that go on at the same time leave each other of what Haskap
#   keeps for it (its adapter's own_runs.py; adapters/_shared/own_sessions.py):
#   each its own chat and sessions, none taken for the other's, nothing that either wrote lost. The
#   adapters' functions alone: no agent runs. (What is the person's in every project:
#   test_own_sessions.py; that a project sees no other's sessions: test_projects_apart.py.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from adapters._shared import own_sessions
from adapters.aider_adapter import own_runs as aider
from tests.support import agent_runs


@pytest.fixture
def place(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)

    # Returns: The place of a run of ``entry`` in working copy ``name`` of one project.
    def of(entry: str, name: str) -> own_sessions.Place:
        (tmp_path / name).mkdir(exist_ok=True)
        return own_sessions.Place(entry, tmp_path / name, "project-one")

    return of


# ---- Aider

# Two runs go on with the project's last chat: the words of both are kept.
def test_two_runs_that_go_on_with_one_chat_both_keep_theirs(place, tmp_path):
    # Returns: (the run's place, its chat's file, its record).
    def start(name: str, found: dict):
        at, history, record = place("aider", name), tmp_path / f"{name}.md", tmp_path / f"{name}.json"
        aider.resumed(at, found, history, record)
        return at, history, record

    def ended(run) -> str:
        return aider.ended(*run)[0]

    first = start("zero", {})
    first[1].write_text("START\n")
    sid = ended(first)
    runs = [start(n, {aider.RESTORE: ""}) for n in ("one", "two", "three")]
    for run, words in zip(runs, ("ONE", "TWO", ""), strict=True):
        run[1].write_text(run[1].read_text() + words)
    assert ended(runs[0]) == sid
    other = ended(runs[1])
    # (One that said nothing more leaves the chat as the other kept it.)
    assert ended(runs[2]) == sid
    kept = {p.stem: p.read_text() for p in aider.sessions(first[0]).iterdir()}
    assert kept == {sid: "START\nONE", other: "START\nTWO"}
    # Alone, a run goes on in the same chat.
    last = start("four", {aider.SESSION: other})
    last[1].write_text(last[1].read_text() + "FOUR")
    assert ended(last) == other
    assert (aider.sessions(first[0]) / f"{other}.md").read_text() == "START\nTWOFOUR"
