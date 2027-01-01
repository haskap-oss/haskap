# tests/subscriptions/test_tool_signins.py
# Purpose: Checks that a sign-in a person made to a tool server in a Claude Code run is there in the next run on the same
#   project and in none on another's, also when a run was cut off or runs on two projects were at work at once; that
#   the sign-in to Claude itself is never touched, least of all while it is renewed; and that signing out forgets all.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os

import pytest

from harness.subscription import claude_code as cc
from harness.subscription import signin_home, tool_signins

MINE = {"claudeAiOauth": {"accessToken": "t", "refreshToken": "r"}}


def entry(token: str) -> dict:
    return {"serverName": "docs", "accessToken": token}


class Stored:
    def __init__(self) -> None:
        self.at = cc.signin_dir() / signin_home.CREDENTIALS
        self.set({})

    # What Claude Code stores in a run: ``tools``, beside the sign-in to Claude.
    def set(self, tools: dict, kind: str = "mcpOAuth") -> None:
        self.at.write_text(json.dumps({**MINE, **({kind: tools} if tools else {})}))

    def names(self, kind: str = "mcpOAuth") -> dict:
        doc = json.loads(self.at.read_text())
        assert doc["claudeAiOauth"] == MINE["claudeAiOauth"]
        return {n: e["accessToken"] for n, e in doc.get(kind, {}).items()}


@pytest.fixture
def stored(tmp_path, monkeypatch) -> Stored:
    monkeypatch.setattr(cc, "home", lambda profile=cc.CLAUDE: tmp_path / "claude-code")
    monkeypatch.setattr(cc, "CLAUDE_MARK_WAIT", 0.1)
    monkeypatch.setattr(signin_home, "MARK_WAIT", 0.2)
    monkeypatch.setattr("harness.entries.project_names.alone", lambda name, kept: False)
    (tmp_path / "claude-code").mkdir()
    return Stored()


# It is there in the project's next run, not in another's, nor in between; one signed out of stays so.
def test_a_sign_in_is_its_projects(stored):
    with tool_signins.during("one"):
        stored.set({"docs|1": entry("ONE")})
    assert stored.names() == {}
    with tool_signins.during("two"):
        assert stored.names() == {}
        stored.set({"docs|1": entry("TWO")})
    with tool_signins.during("one"):
        assert stored.names() == {"docs|1": "ONE"}
        stored.set({"docs|1": entry("NEWER"), "wiki|2": entry("W")})
    with tool_signins.during("two"):
        assert stored.names() == {"docs|1": "TWO"}
        stored.set({})
    with tool_signins.during("one"):
        assert stored.names() == {"docs|1": "NEWER", "wiki|2": "W"}
    with tool_signins.during("two"):
        assert stored.names() == {}


# While both are at work each has its own; of one server with two accounts the one at work stays, and the other's is
# there again in its next run.
def test_runs_on_two_projects_at_once(stored):
    with tool_signins.during("one"):
        stored.set({"docs|1": entry("ONE")})
    with tool_signins.during("two"):
        stored.set({"docs|1": entry("TWO"), "wiki|2": entry("W")})
    with tool_signins.during("one"):
        with tool_signins.during("two"):
            assert stored.names() == {"docs|1": "ONE", "wiki|2": "W"}
            with tool_signins.during("two"):
                pass
            assert stored.names() == {"docs|1": "ONE", "wiki|2": "W"}
        assert stored.names() == {"docs|1": "ONE"}
    with tool_signins.during("two"):
        assert stored.names() == {"docs|1": "TWO", "wiki|2": "W"}


# Haskap was ended while a run was at work: what it signed in to is its project's, and is not in the next run of another.
def test_a_run_that_was_cut_off(stored):
    cut = tool_signins._changed("one")
    stored.set({"docs|1": entry("ONE")})
    os.close(cut)
    with tool_signins.during("two"):
        assert stored.names() == {}
    with tool_signins.during("one"):
        assert stored.names() == {"docs|1": "ONE"}
    folder = cc.home() / tool_signins.FOLDER
    assert not list((folder / tool_signins.AT_WORK).iterdir())
    assert os.name == "nt" or all(p.stat().st_mode & 0o77 == 0 for p in (folder, *folder.rglob("*")))


# What was stored while every project's was together goes to the project when it was the only one, else to none: it is
# kept aside.
@pytest.mark.parametrize("only", [True, False])
def test_what_was_stored_before(only, stored, monkeypatch):
    monkeypatch.setattr("harness.entries.project_names.alone", lambda name, kept: only)
    stored.set({"docs|1": entry("OLD")})
    with tool_signins.during("one"):
        assert stored.names() == ({"docs|1": "OLD"} if only else {})
    with tool_signins.during("two"):
        assert stored.names() == {}
    aside = cc.home() / signin_home.ASIDE / tool_signins.UNKNOWN
    assert aside.exists() is not only
    assert only or json.loads(aside.read_text()) == {"mcpOAuth": {"docs|1": entry("OLD")}}


# A sign-in that is being renewed is not written over, whatever is beside it: that is made up for afterwards.
def test_a_renewal_is_left_alone(stored):
    with tool_signins.during("one"):
        stored.set({"docs|1": entry("ONE")})
        mark = cc.signin_dir() / cc.CLAUDE_MARK
        mark.mkdir()
        was = stored.at.read_bytes()
    assert stored.at.read_bytes() == was
    # (One that starts meanwhile finds it there, but it does not become its project's.)
    with tool_signins.during("two"):
        assert stored.at.read_bytes() == was
        mark.rmdir()
    assert stored.names() == {}
    with tool_signins.during("two"):
        assert stored.names() == {}
    with tool_signins.during("one"):
        assert stored.names() == {"docs|1": "ONE"}


# Signing out of Claude forgets them all; a sign-in file nobody can read, or none, costs nothing of what is kept.
def test_signed_out_and_unreadable(stored):
    with tool_signins.during("one"):
        stored.set({"docs|1": entry("ONE")})
    with tool_signins.during("one"):
        stored.at.write_text("{")
    stored.at.unlink()
    with tool_signins.during("one"):
        assert not stored.at.exists()
    stored.set({})
    with tool_signins.during("one"):
        assert stored.names() == {"docs|1": "ONE"}
        stored.at.unlink()
        tool_signins.forget()
    stored.set({})
    with tool_signins.during("one"):
        assert stored.names() == {}
