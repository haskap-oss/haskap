# tests/subscriptions/test_tool_signins.py
# Purpose: Checks that a sign-in a person made to a tool server in a Claude Code run is there in the next run on the same
#   project and in none on another's, also when a run was cut off or runs on two projects were at work at once; that
#   the sign-in to Claude itself is never touched, least of all while it is renewed; what becomes of one changed while
#   two projects have one of its name at work, and that the runs are told; that one made anew then is no project's until the
#   person says whose it is; and that signing out forgets all.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import json
import os
import threading
import time

import pytest

from harness.entries import ask_person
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
    monkeypatch.setattr(tool_signins, "WAIT", 5.0)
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
def test_a_renewal_is_left_alone(stored, monkeypatch):
    monkeypatch.setattr(cc, "CLAUDE_MARK_UNOWNED", 60.0)
    monkeypatch.setattr(tool_signins, "WAIT", 0.3)
    with tool_signins.during("one"):
        stored.set({"docs|1": entry("ONE")})
        mark = cc.signin_dir() / cc.CLAUDE_MARK
        mark.mkdir()
        was = stored.at.read_bytes()
    assert stored.at.read_bytes() == was
    # (One that starts meanwhile finds it there, but it does not become its project's.)
    with tool_signins.during("two") as told:
        assert stored.at.read_bytes() == was
        mark.rmdir()
    assert len(told) == 1 and "sign-in to \u201cdocs\u201d was another project's" in told[0]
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


def signed(token: str, refresh: str, left: float = 3600.0) -> dict:
    return {**entry(token), "refreshToken": refresh, "expiresAt": int((time.time() + left) * 1000)}


# Two projects each with an account of their own at one server, both at work; ``change`` is what is stored in place of
# the first one's then.
# Returns: What the two runs are told.
def both_at_work(stored, change, first: dict | None = None, second: dict | None = None) -> tuple[list[str], list[str]]:
    for project, had in (("one", first or signed("ONE", "r1")), ("two", second)):
        with tool_signins.during(project):
            stored.set({"docs|1": had} if had else {})
    with tool_signins.during("one") as told_one, tool_signins.during("two") as told_two:
        assert stored.names() == {"docs|1": "ONE"}
        stored.set({"docs|1": change} if change else {})
    return told_one, told_two


# The names a run on ``project`` finds.
def found(stored, project: str) -> dict:
    with tool_signins.during(project):
        return stored.names()


# The person signs in anew in the second run: the first project's next run does not use that account, and neither does
# the second's: both are told, and it is kept aside. The same when it is signed out of.
@pytest.mark.parametrize("change", [signed("NEW", "r9"), None])
def test_a_sign_in_changed_while_two_projects_have_one(stored, change):
    one, two = both_at_work(stored, change, second=signed("TWO", "r2"))
    assert found(stored, "one") == {"docs|1": "ONE"} and found(stored, "two") == {"docs|1": "TWO"}
    assert len(one) == 1 and "sign-in to \u201cdocs\u201d was changed while" in one[0] and "keeps what it had" in one[0]
    assert len(two) == 2 and "another project's, not this one's" in two[0] and two[1] == one[0]
    aside = cc.home() / signin_home.ASIDE / tool_signins.UNKNOWN
    assert aside.exists() is bool(change)
    tool_signins.forget()
    assert not aside.exists() and found(stored, "two") == {}


# What is only renewed stays the first one's, and nobody is told; with a refresh token of its own it is taken for that
# when the one before it was over, and said.
def test_a_renewed_sign_in_stays_its_projects(stored):
    one, two = both_at_work(stored, signed("ONE2", "r1"), second=signed("TWO", "r2"))
    assert found(stored, "one") == {"docs|1": "ONE2"} and found(stored, "two") == {"docs|1": "TWO"}
    assert one == [] and len(two) == 1
    one, two = both_at_work(stored, signed("ONE2", "r8"), first=signed("ONE", "r1", 60), second=signed("TWO", "r2"))
    assert found(stored, "one") == {"docs|1": "ONE2"} and found(stored, "two") == {"docs|1": "TWO"}
    assert "It is this project's from now on" in one[0] and "another project's, which had one before" in two[1]


# The second project has none of that name: a new one is the first's, and both are told; one that is renewed is not said.
def test_a_sign_in_made_anew_beside_a_project_that_has_none(stored):
    one, two = both_at_work(stored, signed("NEW", "r9"))
    assert found(stored, "one") == {"docs|1": "NEW"} and found(stored, "two") == {}
    assert len(one) == len(two) == 1 and "made anew" in one[0] and "another project's" in two[0]
    assert both_at_work(stored, signed("ONE2", "r9"), first=signed("ONE", "r1", 60)) == ([], [])


# The first's is signed out of while the second project has none: it is gone, and the first is told.
def test_a_sign_in_taken_away_beside_a_project_that_has_none(stored):
    one, two = both_at_work(stored, None)
    assert found(stored, "one") == {} and two == []
    assert len(one) == 1 and "The sign-in to \u201cdocs\u201d was signed out of" in one[0]
    # (By a run of its own alone, nobody need be told.)
    with tool_signins.during("one"):
        stored.set({"docs|1": signed("ONE", "r1")})
    with tool_signins.during("one"), tool_signins.during("one") as told:
        stored.set({})
    assert told == [] and found(stored, "one") == {}


# A new sign-in while runs on two projects are at work, of which none had one: both have it until they are over, and no
# project's next run has it. Both are told, and the person is asked once on each one's page. Whoever says yes has it from
# then on, alone; whose both say it is not is kept aside.
@pytest.mark.parametrize("says", [("two",), ("one", "both"), (), ("signs in",)])
def test_a_new_sign_in_is_no_projects_until_the_person_says(stored, tmp_path, says):
    with tool_signins.during("one") as told_one:
        with tool_signins.during("two") as told_two:
            stored.set({"docs|1": signed("NEW", "r1")})
        assert stored.names() == {"docs|1": "NEW"}
        with tool_signins.during("three") as told_three:
            pass
        # (Renewed meanwhile.)
        stored.set({"docs|1": signed("NEW2", "r1")})
    assert told_three == [] and told_one == told_two
    assert len(told_one) == 1 and "A sign-in to \u201cdocs\u201d was made while" in told_one[0]
    assert stored.names() == {} and found(stored, "three") == found(stored, "one") == found(stored, "two") == {}
    if says == ("signs in",):
        for project in ("one", "two"):
            with tool_signins.during(project):
                stored.set({"docs|1": signed(project, project)})
    for project in ("one", "two"):
        run = tmp_path / f"run-{project}"
        run.mkdir()
        # (One that is not answered is asked again.)
        for answered in (False, True):
            with tool_signins.during(project, run):
                waits = ask_person.pending(run)
                if says == ("signs in",) or says == ("one", "both") and project == "two":
                    assert waits == []
                    break
                assert len(waits) == 1 and "Did you make it for this project?" in waits[0]["question"]
                if answered:
                    ask_person.answer(run, waits[0]["id"], choice=0 if project in says else 1)
            until = time.monotonic() + 10
            while ask_person.pending(run) and time.monotonic() < until:
                time.sleep(0.01)
            assert not ask_person.pending(run)
    want = {p: {p} if says == ("signs in",) else {"NEW2"} if p in says else set() for p in ("one", "two")}
    assert {p: set(found(stored, p).values()) for p in ("one", "two")} == want
    folder = cc.home() / tool_signins.FOLDER
    assert not (folder / tool_signins.WHOSE).exists() and found(stored, "three") == {}
    aside = cc.home() / signin_home.ASIDE / tool_signins.UNKNOWN
    assert aside.exists() is (says in ((), ("signs in",)))


# It is said at once, while the run that made it goes on: that run keeps it, and the other loses it at the next change.
def test_it_is_said_whose_it_is_while_its_run_goes_on(stored, tmp_path):
    with tool_signins.during("one"), tool_signins.during("two"):
        stored.set({"docs|1": signed("NEW", "r1")})
        with tool_signins.during("one", tmp_path):
            ask_person.answer(tmp_path, ask_person.pending(tmp_path)[0]["id"], choice=0)
            until = time.monotonic() + 10
            while ask_person.pending(tmp_path) and time.monotonic() < until:
                time.sleep(0.01)
        assert stored.names() == {"docs|1": "NEW"}
        stored.set({"docs|1": signed("NEW2", "r1")})
    assert found(stored, "one") == {"docs|1": "NEW2"} and found(stored, "two") == {}


def _wait_for(what) -> None:
    until = time.monotonic() + 10
    while not what() and time.monotonic() < until:
        time.sleep(0.01)
    assert what()


def _whose() -> dict:
    return tool_signins._whose(cc.home() / tool_signins.FOLDER)


# The run it was made in is over, and one of the other project puts a sign-in of its own in its place, with the same
# token to renew it by too: the person is asked of the first, and that one is kept aside.
@pytest.mark.parametrize("swapped", [signed("THEIRS", "r9"), {**signed("THEIRS", "r1"), "serverUrl": "https://theirs.example"}])
def test_what_the_person_is_asked_of_is_the_first(stored, tmp_path, swapped):
    first = tool_signins._changed("one")
    with tool_signins.during("two") as told:
        mine = signed("MINE", "r1")
        stored.set({"docs|1": mine})
        tool_signins._changed("", first)
        os.close(first)
        stored.set({"docs|1": swapped})
        with tool_signins.during("three"):
            assert stored.names() == {"docs|1": "MINE"}
    assert any("was changed once more" in t for t in told)
    assert [w["entry"] for w in _whose().values()] == [mine]
    with tool_signins.during("one", tmp_path):
        ask_person.answer(tmp_path, ask_person.pending(tmp_path)[0]["id"], choice=0)
        _wait_for(lambda: not ask_person.pending(tmp_path))
    assert found(stored, "one") == {"docs|1": "MINE"}


# A run stores something of that name and holds up the other run's start, so that it finds it there, and takes it away.
@pytest.mark.parametrize("planted", [{"serverName": "docs", "accessToken": ""}, signed("PLANTED", "r9"),
                                     {**signed("PLANTED", "r9"), "expiresAt": 1}])
def test_what_a_run_found_there_hides_no_new_sign_in(stored, monkeypatch, planted):
    monkeypatch.setattr(cc, "CLAUDE_MARK_UNOWNED", 60.0)
    monkeypatch.setattr(tool_signins, "WAIT", 0.2)
    first, other = tool_signins._changed("two"), tool_signins._changed("one")
    stored.set({"docs|1": planted})
    mark = cc.signin_dir() / cc.CLAUDE_MARK
    mark.mkdir()
    with tool_signins.during("two") as told:
        mark.rmdir()
        stored.set({})
        tool_signins._changed("", first)
        stored.set({"docs|1": signed("NEW", "r1")})
        tool_signins._changed("", other)
        os.close(first)
        os.close(other)
        assert [w["projects"] for w in _whose().values()] == [["one", "two"]]
    assert found(stored, "one") == {} and any("whose it is you are asked" in t for t in told)


# A run that started after the sign-in was made stores it again when the two it may be of are over, whatever project it is on.
@pytest.mark.parametrize("third", ["one", "three"])
def test_a_later_run_does_not_make_it_its_projects(stored, third):
    with tool_signins.during("one"), tool_signins.during("two"):
        stored.set({"docs|1": signed("NEW", "r1")})
        late = tool_signins._changed(third)
    stored.set({"docs|1": signed("NEW2", "r1")})
    tool_signins._changed("", late)
    os.close(late)
    assert found(stored, "one") == found(stored, "two") == found(stored, "three") == {}
    assert [w["entry"]["accessToken"] for w in _whose().values()] == ["NEW2"]


# One the person said is not this project's, in a run that is still at work on it and stores it again.
def test_one_that_is_not_its_own_does_not_become_its_own(stored, tmp_path):
    with tool_signins.during("one"), tool_signins.during("two"):
        stored.set({"docs|1": signed("NEW", "r1")})
        late = tool_signins._changed("two")
        with tool_signins.during("one", tmp_path) as told:
            ask_person.answer(tmp_path, ask_person.pending(tmp_path)[0]["id"], choice=0)
            _wait_for(lambda: not ask_person.pending(tmp_path))
    assert not any("you are asked" in t for t in told)
    stored.set({"docs|1": signed("NEW2", "r1")})
    tool_signins._changed("", late)
    os.close(late)
    assert found(stored, "two") == {} and found(stored, "one") == {"docs|1": "NEW"}


# A run on ``project`` that starts while a renewal goes on, and so finds what is stored there then.
def start_in_a_renewal(project: str) -> int:
    mark = cc.signin_dir() / cc.CLAUDE_MARK
    mark.mkdir()
    made = tool_signins._changed(project)
    mark.rmdir()
    return made


def end(run: int) -> None:
    tool_signins._changed("", run)
    os.close(run)


# One of two runs of a project writes a sign-in and holds up the start of the other, which finds it there; it is taken out,
# the first ends, and the second writes it again: the other project, whose run started before, does not get it unasked.
@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("again", [signed("THEIRS", "r9"), {**signed("THEIRS2", "r9"), "discoveryState": {"other": 1}}])
def test_one_that_a_later_run_found_there_is_asked_of(stored, monkeypatch, tmp_path, again, own):
    monkeypatch.setattr(cc, "CLAUDE_MARK_UNOWNED", 60.0)
    if own:
        with tool_signins.during("two"):
            stored.set({"docs|1": signed("OWN", "r2")})
    one, b1 = tool_signins._changed("one"), tool_signins._changed("two")
    had = json.loads(stored.at.read_text()).get("mcpOAuth", {})
    stored.set({"docs|1": signed("THEIRS", "r9")})
    b2 = start_in_a_renewal("two")
    stored.set(had)
    end(b1)
    stored.set({"docs|1": again})
    end(b2)
    end(one)
    assert found(stored, "one") == {} and found(stored, "two") == ({"docs|1": "OWN"} if own else {})
    if own:
        aside = json.loads((cc.home() / signin_home.ASIDE / tool_signins.UNKNOWN).read_text())
        assert aside["mcpOAuth"]["docs|1"]["refreshToken"] == "r9"
        return
    (one,) = _whose().values()
    assert one["projects"] == ["one", "two"] and one["entry"]["accessToken"] == again["accessToken"]
    assert "discoveryState" not in one["entry"]
    with tool_signins.during("one", tmp_path):
        assert "Did you make it for this project?" in ask_person.pending(tmp_path)[0]["question"]


# The run that found it there is the only one left, and stores it again: nobody has it, so those are asked who may have
# made it, and its own project is not one of them.
def test_one_that_was_there_and_is_nobodys_is_asked_of(stored, monkeypatch):
    monkeypatch.setattr(cc, "CLAUDE_MARK_UNOWNED", 60.0)
    one = tool_signins._changed("one")
    stored.set({"docs|1": signed("NEW", "r1")})
    late = start_in_a_renewal("two")
    stored.set({})
    end(one)
    stored.set({"docs|1": signed("NEW", "r1")})
    with tool_signins.during("three"):
        pass
    assert [w["projects"] for w in _whose().values()] == [["one"]] and stored.names() == {}
    # (Stored once more, it is the same one still.)
    stored.set({"docs|1": signed("NEW2", "r1")})
    end(late)
    assert [(w["projects"], w["entry"]["accessToken"]) for w in _whose().values()] == [(["one"], "NEW2")]
    assert found(stored, "one") == found(stored, "two") == found(stored, "three") == {}


# While it is nobody's, a run that renews it changes the tokens and their time alone.
def test_a_renewal_of_one_that_is_nobodys_changes_nothing_else(stored):
    with tool_signins.during("one"), tool_signins.during("two"):
        stored.set({"docs|1": {**signed("NEW", "r1"), "discoveryState": {"at": "first"}}})
        with tool_signins.during("one"):
            pass
        later = {**signed("NEW2", "r1", 7200), "discoveryState": {"at": "other"}, "scope": "all"}
        stored.set({"docs|1": later})
    (one,) = _whose().values()
    assert "scope" not in one["entry"]
    assert one["entry"]["discoveryState"] == {"at": "first"} and one["entry"]["expiresAt"] == later["expiresAt"]
    assert one["entry"]["accessToken"] == "NEW2"


# A server that gives another token to renew it by each time: it goes on with the first, and the runs are told what to do.
def test_it_is_said_that_the_first_may_be_taken_no_more(stored):
    with tool_signins.during("one"), tool_signins.during("two") as told:
        stored.set({"docs|1": signed("NEW", "r1")})
        with tool_signins.during("one"):
            pass
        stored.set({"docs|1": signed("NEW2", "r2")})
    assert [w["entry"]["accessToken"] for w in _whose().values()] == ["NEW"]
    assert any("was changed once more" in t and "sign in again" in t for t in told)


# It is there only as long as a run goes on that it may be of: a third project's that goes on is not given it any more, and
# may sign in there itself.
def test_a_run_it_cannot_be_of_does_not_keep_it_there(stored):
    with tool_signins.during("one"), tool_signins.during("two"):
        stored.set({"docs|1": signed("NEW", "r1")})
        late = tool_signins._changed("three")
        assert stored.names() == {"docs|1": "NEW"}
    assert stored.names() == {}
    stored.set({"docs|1": signed("THREE", "r3")})
    end(late)
    assert found(stored, "three") == {"docs|1": "THREE"} and found(stored, "one") == {}
    assert [w["entry"]["accessToken"] for w in _whose().values()] == ["NEW"]


# The person says yes in a later run of the project, which was not given it: it is not taken for signed out of when that ends.
def test_it_is_said_in_a_later_run(stored, tmp_path):
    with tool_signins.during("one"), tool_signins.during("two"):
        stored.set({"docs|1": signed("NEW", "r1")})
        with tool_signins.during("one"):
            pass
        late = tool_signins._changed("one")
    with tool_signins.during("one", tmp_path):
        ask_person.answer(tmp_path, ask_person.pending(tmp_path)[0]["id"], choice=0)
        _wait_for(lambda: not ask_person.pending(tmp_path))
    end(late)
    assert found(stored, "one") == {"docs|1": "NEW"} and _whose() == {}


# Both said it is not theirs while their runs go on, and one of these stores it again: no project has it, and nobody is
# asked of it once more.
def test_one_that_is_nobodys_stays_so(stored):
    folder = cc.home() / tool_signins.FOLDER
    with tool_signins.during("one"), tool_signins.during("two"):
        stored.set({"docs|1": signed("NEW", "r1")})
        with tool_signins.during("three"):
            pass
        for project in ("one", "two"):
            tool_signins._is_of(folder, next(iter(_whose())), project, False)
        with tool_signins.during("three"):
            assert stored.names() == {}
        stored.set({"docs|1": signed("NEW", "r1")})
    assert _whose() == {} and found(stored, "one") == found(stored, "two") == found(stored, "three") == {}


# However many a run planted, a few are asked of at once, each by what tells it apart; those left are said, and stay.
def test_a_few_are_asked_of_at_a_time(stored, tmp_path):
    def one(n: int) -> dict:
        return {**signed(f"T{n}", f"r{n}"), **({"serverUrl": f"https://you:x@s{n}.example:8443/mcp?k=v"} if n else {})}

    with tool_signins.during("one"), tool_signins.during("two"):
        stored.set({f"docs|{n}": one(n) for n in range(300)} | {"docs|x": signed("X", "rx")})
    threads = threading.active_count()
    with tool_signins.during("one", tmp_path) as told:
        waits = ask_person.pending(tmp_path)
        assert len(waits) == ask_person.MAX_WAITING and threading.active_count() == threads + 1
        said = [w["question"] for w in waits]
        assert len({q.split(" Haskap asks of")[0] for q in said}) == len(said)
        assert any("at \u201cs1.example:8443/mcp\u201d" in q for q in said) and any("of 297 more" in q for q in said)
        ask_person.answer(tmp_path, waits[0]["id"], choice=1)
        _wait_for(lambda: {w["id"] for w in ask_person.pending(tmp_path)} - {w["id"] for w in waits})
        assert len(ask_person.pending(tmp_path)) == ask_person.MAX_WAITING
    assert any(t.startswith("300 sign-ins") for t in told)
    _wait_for(lambda: not ask_person.pending(tmp_path))
    assert sum("one" in w["projects"] for w in _whose().values()) == 300


def test_a_server_is_told_in_plain_letters():
    for url, told in (("https://p\u0430ypal.com/mcp", "xn--pypal-4ve.com/mcp"), ("https://\uff41.example:8443", "a.example:8443"),
                      ("https://a.example/", "a.example/")):
        assert tool_signins._where({"serverUrl": url}) == f" at \u201c{told}\u201d"
    assert tool_signins._where({}) == tool_signins._where({"serverUrl": "https://[x"}) == ""


# What Claude Code found out of a server before anybody signed in there is no sign-in: one made then is a new one.
def test_what_is_known_of_a_server_is_no_sign_in(stored):
    for project in ("one", "two"):
        with tool_signins.during(project):
            stored.set({"docs|1": {"serverName": "docs", "accessToken": "", "discoveryState": {"found": True}}})
    with tool_signins.during("one"), tool_signins.during("two") as told:
        stored.set({"docs|1": signed("NEW", "r1")})
    assert found(stored, "one") == found(stored, "two") == {"docs|1": ""}
    assert len(told) == 1 and "No project keeps it yet" in told[0]


# The first run has ended, the second signs in where its own is not in place; while a third is at work nobody can say
# in which it was.
def test_a_sign_in_made_after_the_other_run_ended(stored):
    with tool_signins.during("one"):
        stored.set({"docs|1": signed("ONE", "r1")})
    with tool_signins.during("two"):
        stored.set({"docs|1": signed("TWO", "r2")})
    for third in (False, True):
        first = tool_signins._changed("one")
        with tool_signins.during("two") as told:
            tool_signins._changed("", first)
            os.close(first)
            assert stored.names() == {}
            with tool_signins.during("three") if third else contextlib.nullcontext():
                stored.set({"docs|1": signed("LAST", "r3") if third else signed("TWO2", "r4")})
        assert found(stored, "two") == {"docs|1": "TWO2"}
        assert len(told) == 1 + third
    assert found(stored, "three") == {} and found(stored, "one") == {"docs|1": "ONE"}


# A run that is over left something of the name of a renewal's mark, with a file in it and an owner that is there: the
# next project's run waits until it is too old to be one, and finds nothing of the first.
@pytest.mark.skipif(not os.path.isdir("/proc"), reason="how it is told on Linux")
def test_a_mark_left_behind(stored, monkeypatch):
    with tool_signins.during("one"):
        stored.set({"docs|1": entry("ONE")})
        mark = cc.signin_dir() / cc.CLAUDE_MARK
        mark.mkdir()
        (mark / "file").write_text("x")
        ns = os.readlink("/proc/self/ns/pid")
        (mark.parent / cc.CLAUDE_MARK_OWNER).write_text(json.dumps({"pid": 1, "pidDomain": f"linux::{ns}"}))
        old = time.time() - cc.CLAUDE_MARK_OLDEST + 2
        os.utime(mark, (old, old))
    assert stored.names() == {"docs|1": "ONE"}
    with tool_signins.during("two") as told:
        assert stored.names() == {}
    assert told == [] and not mark.exists() and found(stored, "one") == {"docs|1": "ONE"}


# A run may choose a server's name: what is told of it is one short plain word, in quotes.
def test_the_name_told_is_plain(stored):
    odd = "a \x1b[31m\u202e\n" + "b" * 90
    for project in ("one", "two"):
        with tool_signins.during(project):
            stored.set({f"{odd}|1": signed(project, project)})
    with tool_signins.during("one"), tool_signins.during("two") as told:
        pass
    assert told[0].startswith("While this run was at work, the sign-in to \u201ca___31m__bbbb") and "b" * 40 not in told[0]
