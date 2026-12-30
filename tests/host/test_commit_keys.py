# tests/host/test_commit_keys.py
# Purpose: Checks that a password or key in any commit a change is put into the person's repository as stops
#   the change (harness.host.commits.held_keys, harness.host.checks), also when a later commit takes it away:
#   in a file, a merge or a message; that one Haskap itself saved between two checks is left out instead; and
#   that a change an older Haskap checked is looked at when it is approved.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.host import apply, checks, commits
from tests.host.host_world import FIXED, World, act
from tests.host.test_commit_names import BRANCH, config  # noqa: F401 - Ada's computer, for every test
from tests.host.test_host_checks import SETTINGS, _git, _wf
from tests.host.test_host_jail import _bwrap_works
from tests.host.test_step_commits import _older, _waiting, agent, commit, copy  # noqa: F401 - copy: a fixture

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="the sandbox the tests run in cannot start here")

# (In two parts: this file holds no key.)
KEY = "AKIA" + "QWERTYUIOPASDFGH"


# Returns: What the check of a run whose step does ``work`` says, and the run's world.
def _checked(tmp_path, monkeypatch, work):
    w = World(tmp_path, monkeypatch, git=True)

    def script(_n):
        work(w.workspace)
        return act()

    w.script = {"claude-code": script}
    w.host(_wf(), **SETTINGS).start()
    return json.dumps(w.host(_wf(), **SETTINGS).results()["check"]), w


def test_a_key_taken_away_later_stops_the_change(tmp_path, monkeypatch):
    def work(ws):
        commit(ws, "Add settings", **{"settings.txt": f"id = {KEY}\n"})
        commit(ws, "Greet", **{"app.py": FIXED, "settings.txt": "id = from the environment\n"})

    said, w = _checked(tmp_path, monkeypatch, work)
    res = json.loads(said)
    assert res["outcome"] != "passed", res
    assert "settings.txt" in said and "Add settings" in said and "branch's history" in said
    assert KEY not in said and KEY not in (w.run_dir / "audit.jsonl").read_text()
    assert not _git(w.repo, "branch", "--list", BRANCH)


def test_the_same_change_without_the_key_passes(tmp_path, monkeypatch):
    def work(ws):
        commit(ws, "Add settings", **{"settings.txt": "id = from the environment\n"})
        commit(ws, "Greet", **{"app.py": FIXED})

    _waiting(tmp_path, monkeypatch, work)


def test_where_a_key_is_found(copy):  # noqa: F811
    commit(copy.ws, "one", **{"a.txt": f"{KEY}\n"})
    commit(copy.ws, "two", **{"a.txt": "none\n"})
    commit(copy.ws, f"three\n\nwith {KEY}", **{"b.txt": "x"})
    commit(copy.ws, "")
    frozen, sha = copy.signed(copy.base)
    held = commits.held_keys(copy.run, frozen, sha, copy.base)
    assert [(s, f.file) for s, f in held] == [("one", "a.txt"), ("three", "")]
    words = commits.keys_words(held)
    assert 'a.txt in the commit "one"' in words and "the message of one of its commits" in words and KEY not in words
    # Its first line may be the key itself.
    commit(copy.ws, f"{KEY}", **{"b.txt": f"{KEY}\n"})
    frozen, sha = copy.signed(copy.base)
    assert KEY not in commits.keys_words(commits.held_keys(copy.run, frozen, sha, copy.base))


# A merge is held to what it brings itself: not what its parents hold, which they are looked at for.
def test_a_merge(copy):  # noqa: F811
    agent(copy.ws, "checkout", "-q", "-b", "side")
    commit(copy.ws, "side", **{"s.txt": f"{KEY}\n"})
    agent(copy.ws, "checkout", "-q", "main")
    commit(copy.ws, "main", **{"m.txt": "x"})
    agent(copy.ws, "merge", "-q", "--no-ff", "--no-commit", "side")
    commit(copy.ws, "Join", **{"own.txt": f"{KEY}\n"})
    frozen, sha = copy.signed(copy.base)
    assert [(s, f.file) for s, f in commits.held_keys(copy.run, frozen, sha, copy.base)] == [
        ("side", "s.txt"), ("Join", "own.txt")]


# What is in the person's repository already is theirs, and no change is stopped for it.
def test_the_persons_own_branch(copy):  # noqa: F811
    _git(copy.repo, "checkout", "-q", "-b", "theirs")
    commit(copy.repo, "their key", **{"t.txt": f"{KEY}\n"})
    _git(copy.repo, "checkout", "-q", "main")
    agent(copy.ws, "fetch", "-q", "origin")
    commit(copy.ws, "main", **{"m.txt": "x"})
    agent(copy.ws, "merge", "-q", "--no-ff", "-m", "Join", "origin/theirs")
    frozen, sha = copy.signed(copy.base)
    assert not commits.held_keys(copy.run, frozen, sha, copy.base)


# A history that begins anew in the change is read from its first commit.
def test_a_first_commit(copy):  # noqa: F811
    agent(copy.ws, "checkout", "-q", "--orphan", "apart")
    agent(copy.ws, "rm", "-rqf", ".")
    commit(copy.ws, "Begun apart", **{"apart.txt": f"{KEY}\n"})
    agent(copy.ws, "checkout", "-q", "main")
    agent(copy.ws, "merge", "-q", "--allow-unrelated-histories", "-m", "Join", "apart")
    frozen, sha = copy.signed(copy.base)
    assert [s for s, _f in commits.held_keys(copy.run, frozen, sha, copy.base)] == ["Begun apart"]


# A key a step left uncommitted when it was checked, which Haskap saved, and which is gone at the next check:
# the step could not take it out of Haskap's commit, so that commit does not come along. Its other files do.
def test_haskaps_own_save_is_left_out(copy):  # noqa: F811
    commit(copy.ws, "First", **{"one.txt": "x"})
    for text in (KEY, f"{KEY} again"):
        commits.note(copy.run, commit(copy.ws, "Fix greet()", **{"left.txt": f"{text}\n", "kept.txt": text[-5:]}))
    commit(copy.ws, "Second", **{"left.txt": "none\n"})
    frozen, sha = copy.signed(copy.base)
    assert _git(frozen, "log", "--reverse", "--format=%s", f"{copy.base}..{sha}").splitlines() == ["First", "Second"]
    assert _git(frozen, "show", "--format=", "--name-only", sha).split() == ["kept.txt", "left.txt"]
    assert not commits.held_keys(copy.run, frozen, sha, copy.base)
    # One without a key stays, as before.
    commits.note(copy.run, commit(copy.ws, "Fix greet()", **{"more.txt": "x"}))
    commit(copy.ws, "Third", **{"more.txt": "y"})
    frozen, sha = copy.signed(copy.base)
    assert _git(frozen, "rev-list", "--count", f"{copy.base}..{sha}") == "4"


def test_an_older_candidate_is_looked_at(tmp_path, monkeypatch):
    def work(ws):
        commit(ws, "Add settings", **{"settings.txt": "id = AKIA\n"})
        commit(ws, "Greet", **{"app.py": FIXED, "settings.txt": "none\n"})
        (ws / "left.txt").write_text("not committed\n")

    w = _waiting(tmp_path, monkeypatch, work)
    old, run = _older(w), w.host(_wf(), **SETTINGS).run
    # (Haskap now knows "id = AKIA" for a key, as if the older one had let one through.)
    from harness.checks import secrets

    monkeypatch.setattr(secrets, "_run_key_values", lambda: {"id = AKIA": "SHOP"})
    no = apply.apply_change(run, "approve", by="you")
    assert not no["ok"] and "settings.txt" in no["why"] and "without it" in no["why"], no
    assert not _git(w.repo, "branch", "--list", BRANCH)
    assert json.loads((w.run_dir / "host" / checks.LATEST).read_text())["commit"] == old["commit"]
    assert not list((w.run_dir / "host" / checks.CANDIDATES).glob("*.part"))
