# tests/host/test_step_commits.py
# Purpose: Checks that the commits a step made itself reach the person's repository as the person's own
#   (harness.host.commits): each with its files, place, merges, author's date and message, less the lines
#   that say who or what made it; what was left uncommitted after them; one commit where the history does
#   not come from the run's base; every one verified; approved again, and published, as before. And that a
#   change an older Haskap checked is not put there under Haskap's name.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from harness.github import person
from harness.host import apply, change_message, checks, commits, publish
from harness.runtime import git_ops
from tests.host import test_publish
from tests.host.host_world import APP, FIXED, World, act
from tests.host.test_commit_names import BRANCH, WHO, config  # noqa: F401 - Ada's computer, for every test
from tests.host.test_host_checks import SETTINGS, _git, _wf
from tests.host.test_host_jail import _bwrap_works

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="the sandbox the tests run in cannot start here")

ADA = "Ada Lovelace <ada@localhost>"
AGENT = ("-c", "user.name=haskap", "-c", "user.email=haskap@localhost")
DATE = "2024-03-01T10:00:00+0530"


# Runs git in ``at`` as an agent's, its commits dated DATE. Returns: what it printed.
def agent(at, *args) -> str:
    import os

    return subprocess.run(["git", "-C", str(at), *AGENT, *args], check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_DATE": DATE}).stdout.strip()


# Commits ``files`` ({name: text}) in ``at`` with ``message``. Returns: the commit.
def commit(at, message: str, **files) -> str:
    for name, text in files.items():
        (at / name).write_text(text, encoding="utf-8")
    agent(at, "add", "-A")
    agent(at, "commit", "-q", "--allow-empty", "--allow-empty-message", "-m", message)
    return agent(at, "rev-parse", "HEAD")


# A run whose step does ``work`` (given the working copy), waiting for the approval.
def _waiting(tmp_path, monkeypatch, work):
    w = World(tmp_path, monkeypatch, git=True)

    def script(_n):
        work(w.workspace)
        return act()

    w.script = {"claude-code": script}
    status = w.host(_wf(), **SETTINGS).start()
    assert status["status"] == "waiting", status
    return w


def _approve(w) -> dict:
    status = w.host(_wf(), **SETTINGS).resume({"decision": "approve"})
    assert status["outcome"] == "completed" and status["applied"]["ok"], status
    return status["applied"]


# Returns: [(subject, "author|committer")] of the branch's commits after the run's base, oldest first.
def _log(w, more=()) -> list[str]:
    return _git(w.repo, "log", "--reverse", "--topo-order", "--format=%s", *more, f"{w.base}..{BRANCH}").splitlines()


def _all_adas(w) -> None:
    assert set(_git(w.repo, "log", WHO, f"{w.base}..{BRANCH}").splitlines()) == {f"{ADA}|{ADA}"}


def test_two_commits_and_what_was_left(tmp_path, monkeypatch):
    def work(ws):
        commit(ws, "Note what greet() should say\n\nThe test asks for it.", note="hello, world\n")
        commit(ws, "Greet the world\n\nCo-authored-by: aider (gpt-5) <noreply@aider.chat>", **{"app.py": FIXED})
        (ws / "left.txt").write_text("not committed\n")

    w = _waiting(tmp_path, monkeypatch, work)
    done = _approve(w)
    _all_adas(w)
    subjects = _log(w)
    assert subjects[:2] == ["Note what greet() should say", "Greet the world"] and "greet()" in subjects[2]
    said = _git(w.repo, "log", "--format=%B", f"{w.base}..{BRANCH}")
    assert "The test asks for it." in said and "aider" not in said and "haskap" not in said.lower()
    assert "- left.txt" in _git(w.repo, "log", "-1", "--format=%B", BRANCH)
    # Each with its files, and the date it was made.
    assert _git(w.repo, "show", "--format=", "--name-only", f"{BRANCH}~2") == "note"
    assert _git(w.repo, "show", "--format=", "--name-only", f"{BRANCH}~1") == "app.py"
    assert _git(w.repo, "log", "-1", "--format=%aI", f"{BRANCH}~1") == "2024-03-01T10:00:00+05:30"
    cand = json.loads((w.run_dir / "host" / checks.LATEST).read_text())
    assert done["commit"] == cand["commit"] == _git(w.repo, "rev-parse", BRANCH)
    assert _git(w.repo, "rev-parse", f"{BRANCH}^{{tree}}") == cand["tree"] and _git(
        w.repo, "rev-parse", f"{BRANCH}~3") == w.base
    # The step's own commits did not come along.
    assert subprocess.run(["git", "-C", str(w.repo), "cat-file", "-e", _git(w.workspace, "rev-parse", "HEAD")],
                          check=False, capture_output=True).returncode
    # Approved again: the same commit, there or taken away.
    run = w.host(_wf(), **SETTINGS).run
    assert apply.apply_change(run, "approve", by="you")["repeated"]
    _git(w.repo, "update-ref", "-d", f"refs/heads/{BRANCH}")
    again = apply.apply_change(run, "approve", by="you")
    assert again["ok"] and not again["repeated"] and again["commit"] == done["commit"]


def test_a_steps_only_commit_keeps_its_message(tmp_path, monkeypatch):
    w = _waiting(tmp_path, monkeypatch, lambda ws: commit(ws, "Greet the world", **{"app.py": FIXED}))
    _approve(w)
    _all_adas(w)
    assert _log(w) == ["Greet the world"]


def test_a_merge_keeps_its_parents(tmp_path, monkeypatch):
    def work(ws):
        agent(ws, "checkout", "-q", "-b", "side")
        commit(ws, "Add a note", note="a\n")
        agent(ws, "checkout", "-q", "-")
        commit(ws, "Greet the world", **{"app.py": FIXED})
        agent(ws, "merge", "-q", "--no-ff", "-m", "Merge the note", "side")

    w = _waiting(tmp_path, monkeypatch, work)
    _approve(w)
    _all_adas(w)
    assert _git(w.repo, "log", "-1", "--format=%s", BRANCH) == "Merge the note"
    assert [_git(w.repo, "log", "-1", "--format=%s", f"{BRANCH}^{n}") for n in (1, 2)] == [
        "Greet the world", "Add a note"]
    assert {_git(w.repo, "rev-parse", f"{BRANCH}^{n}^") for n in (1, 2)} == {w.base}


# A branch of the person's own that a step merged is theirs already: its commits stay as they are.
def test_a_merged_branch_of_the_persons_stays_as_it_is(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, git=True)
    _git(w.repo, "checkout", "-q", "-b", "colleague")
    (w.repo / "theirs").write_text("b\n")
    _git(w.repo, "add", "-A")
    _git(w.repo, "-c", "user.name=Bob", "-c", "user.email=bob@example.org", "commit", "-qm", "Bob's work")
    bobs = _git(w.repo, "rev-parse", "HEAD")
    _git(w.repo, "checkout", "-q", "-")

    def script(_n):
        agent(w.workspace, "fetch", "-q", "origin", "colleague")
        commit(w.workspace, "Greet the world", **{"app.py": FIXED})
        agent(w.workspace, "merge", "-q", "-m", "Bring in Bob's work", "FETCH_HEAD")
        return act()

    w.script = {"claude-code": script}
    assert w.host(_wf(), **SETTINGS).start()["status"] == "waiting"
    _approve(w)
    assert _git(w.repo, "rev-parse", f"{BRANCH}^2") == bobs
    assert _git(w.repo, "log", "-2", "--first-parent", WHO, BRANCH).splitlines() == [f"{ADA}|{ADA}"] * 2


# A history begun anew, and one rebased away from the base: one commit on the base.
@pytest.mark.parametrize("begin", ["orphan", "amended"])
def test_a_history_not_from_the_base(tmp_path, monkeypatch, begin):
    def work(ws):
        if begin == "orphan":
            agent(ws, "checkout", "-q", "--orphan", "new")
            commit(ws, "Everything", **{"app.py": FIXED})
        else:
            (ws / "app.py").write_text(FIXED)
            agent(ws, "commit", "-qa", "--amend", "-m", "Rewritten")

    w = _waiting(tmp_path, monkeypatch, work)
    _approve(w)
    _all_adas(w)
    assert _git(w.repo, "rev-parse", f"{BRANCH}^") == w.base and len(_log(w)) == 1
    assert "greet()" in _log(w)[0]


def test_approved_then_published(tmp_path, monkeypatch):
    held = []

    def fix(_n):
        ws = held[0].workspace
        commit(ws, "Add a note", note="a\n")
        commit(ws, "Greet the world", **{"app.py": FIXED})
        return act()

    class Held(World):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            held.append(self)

    monkeypatch.setattr(test_publish, "World", Held)
    monkeypatch.setattr(test_publish, "_fix", fix)
    w, g = test_publish._world(tmp_path, monkeypatch)
    assert _log(w) == ["Add a note", "Greet the world"]
    final = test_publish._act(w, g, "push")["record"]["final_commit"]
    assert _git(g["bare"], "log", "-1", WHO, final) == "|".join([test_publish.ACCOUNT] * 2)
    assert _git(g["bare"], "rev-parse", f"{final}^") == w.base
    assert _git(g["bare"], "rev-parse", f"{final}^{{tree}}") == _git(w.repo, "rev-parse", f"{BRANCH}^{{tree}}")


# ------------------------------------------------------------------ a change an older Haskap checked

# Has the run's candidate be as an older Haskap left it: its commit by Haskap, and nothing said of whose.
def _older(w) -> dict:
    path = w.run_dir / "host" / checks.LATEST
    cand = json.loads(path.read_text())
    _git(cand["frozen"], "fetch", "-q", str(w.workspace), "HEAD")
    parent = _git(w.workspace, "rev-parse", "HEAD^")
    old = _git(cand["frozen"], *AGENT, "-c", "user.useConfigOnly=true", "commit-tree", cand["tree"], "-p", parent,
               "-m", "Haskap host run host-test: the change as checked (visit 1)")
    _git(cand["frozen"], "update-ref", "refs/frozen/candidate", old)
    cand = {k: v for k, v in cand.items() if k != "author"} | {"commit": old}
    path.write_text(json.dumps(cand))
    (w.run_dir / "host" / commits.SNAPSHOTS).unlink()
    return cand


@pytest.mark.parametrize("own", [False, True])
def test_an_older_candidate_is_made_the_persons(tmp_path, monkeypatch, own):
    def work(ws):
        if own:
            commit(ws, "Add a note", note="a\n")
        (ws / "app.py").write_text(FIXED)

    w = _waiting(tmp_path, monkeypatch, work)
    old = _older(w)
    done = _approve(w)
    _all_adas(w)
    subjects = _log(w)
    assert len(subjects) == 1 + own and "greet()" in subjects[-1] and "Haskap" not in "".join(subjects)
    now = json.loads((w.run_dir / "host" / checks.LATEST).read_text())
    assert now["commit"] == done["commit"] != old["commit"] and now["checked_commit"] == old["commit"]
    assert done["tree"] == now["tree"] == old["tree"] and done["base"] == now["base"] == old["base"]
    assert publish.facts(w.run_dir)["checks"]["commit"] == done["commit"]
    # The one that was checked is kept as it was.
    assert _git(old["frozen"], "rev-parse", "refs/frozen/candidate") == old["commit"]
    said = [json.loads(x) for x in (w.run_dir / "audit.jsonl").read_text().splitlines()]
    assert [x["checked"] for x in said if x["event"] == "host_applied"] == [old["commit"]]
    assert apply.apply_change(w.host(_wf(), **SETTINGS).run, "approve", by="you")["repeated"]


def test_an_older_candidate_keeps_every_refusal(tmp_path, monkeypatch):
    w = _waiting(tmp_path, monkeypatch, lambda ws: (ws / "app.py").write_text(FIXED))
    old, run = _older(w), w.host(_wf(), **SETTINGS).run
    path = w.run_dir / "host" / checks.LATEST
    # Its branch at another commit, its frozen commit moved, another tree than the checked one.
    _git(w.repo, "update-ref", f"refs/heads/{BRANCH}", w.base)
    assert "at another commit" in apply.apply_change(run, "approve", by="you")["why"]
    _git(w.repo, "update-ref", "-d", f"refs/heads/{BRANCH}")
    _git(old["frozen"], "update-ref", "refs/frozen/candidate", w.base)
    assert "cannot be read as it was checked" in apply.apply_change(run, "approve", by="you")["why"]
    _git(old["frozen"], "update-ref", "refs/frozen/candidate", old["commit"])
    path.write_text(json.dumps({**old, "tree": _git(w.repo, "rev-parse", f"{w.base}^{{tree}}")}))
    no = apply.apply_change(run, "approve", by="you")
    assert not no["ok"] and "not the checked ones" in no["why"]
    # Nothing was put there, and the candidate is still the checked one: it can be approved.
    assert json.loads(path.read_text())["commit"] == old["commit"] and not _git(w.repo, "branch", "--list", BRANCH)
    path.write_text(json.dumps(old))
    assert apply.apply_change(run, "approve", by="you")["ok"]
    _all_adas(w)


# One already on its branch when Haskap was updated: the person's approval of it stands.
def test_an_older_candidate_already_applied_stays(tmp_path, monkeypatch):
    w = _waiting(tmp_path, monkeypatch, lambda ws: (ws / "app.py").write_text(FIXED))
    old = _older(w)
    _git(w.repo, "fetch", "-q", old["frozen"], f"refs/frozen/candidate:refs/heads/{BRANCH}")
    again = apply.apply_change(w.host(_wf(), **SETTINGS).run, "approve", by="you")
    assert again["ok"] and again["repeated"] and again["commit"] == old["commit"]


# ------------------------------------------------------------------ histories, without a run

# A repository, its copy and what commits.sign() needs of a run, its history ready to be frozen.
@pytest.fixture
def copy(tmp_path, monkeypatch):
    repo, ws, host = tmp_path / "repo", tmp_path / "ws", tmp_path / "run" / "host"
    host.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for n in range(3):
        commit(repo, f"before {n}", **{"app.py": f"{APP}# {n}\n"})
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(repo), str(ws)], check=True)
    run = SimpleNamespace(repo=repo, run_dir=tmp_path / "run", host_dir=host, goal="Fix greet()",
                          workflow=SimpleNamespace(nodes=()))

    # Freezes the copy's branch and signs it. Returns: (the frozen repository, the new last commit).
    def signed(base):
        tip = _git(ws, "rev-parse", "HEAD")
        _git(ws, "branch", "-f", "frozen", tip)
        frozen = git_ops.freeze(repo=ws, branch="frozen", expect=tip, dest=tmp_path / "c" / "repo.frozen")
        sha, tree = commits.sign(run, frozen, tip, base, person.of(repo), 1_700_000_000)
        assert tree == _git(ws, "rev-parse", "HEAD^{tree}") == _git(frozen, "rev-parse", f"{sha}^{{tree}}")
        assert _git(frozen, "rev-parse", "refs/frozen/candidate") == sha
        assert not _git(frozen, "for-each-ref", "refs/heads")
        return frozen, sha

    return SimpleNamespace(repo=repo, ws=ws, run=run, base=_git(ws, "rev-parse", "HEAD"), signed=signed,
                           tmp=tmp_path)


# As many as there are, in one pass; an empty one, one without a message, an unusual message and a first
# commit of its own among them.
def test_many_commits(copy):
    for n in range(300):
        commit(copy.ws, f"step {n}", **{"n.txt": str(n)})
    commit(copy.ws, "Nothing changed")
    commit(copy.ws, "", **{"quiet.txt": "x"})
    commit(copy.ws, "Zażółć: 日本 <b>\n\nmark :1\ndata 3\nfrom x\n", **{"odd name\t.txt": "x"})
    agent(copy.ws, "checkout", "-q", "--orphan", "apart")
    agent(copy.ws, "rm", "-rqf", ".")
    commit(copy.ws, "Begun apart", **{"apart.txt": "x"})
    agent(copy.ws, "checkout", "-q", "main")
    agent(copy.ws, "merge", "-q", "--allow-unrelated-histories", "-m", "Join", "apart")
    frozen, sha = copy.signed(copy.base)
    assert set(_git(frozen, "log", WHO, f"{copy.base}..{sha}").splitlines()) == {f"{ADA}|{ADA}"}
    was = _git(copy.ws, "log", "--topo-order", "--format=%T %aI", f"{copy.base}..HEAD").splitlines()
    now = _git(frozen, "log", "--topo-order", "--format=%T %aI", f"{copy.base}..{sha}").splitlines()
    assert sorted(was) == sorted(now) and len(now) == 305
    said = _git(frozen, "log", "--first-parent", "--format=%B%x00", "-4", sha)
    assert "mark :1\ndata 3\nfrom x" in said and "Fix greet()\n\nChanges:\n- quiet.txt" in said
    assert _git(frozen, "rev-list", "--max-parents=0", "--count", sha) == "2"


# The commits Haskap made of the copy, at each check, are not a step's: with none of its own, one commit.
def test_haskaps_own_snapshots(copy):
    for n in range(2):
        commits.note(copy.run, commit(copy.ws, "Fix greet()", **{"n.txt": str(n)}))
    frozen, sha = copy.signed(copy.base)
    assert _git(frozen, "rev-parse", f"{sha}^") == copy.base
    commit(copy.ws, "A step's", **{"m.txt": "x"})
    frozen, sha = copy.signed(copy.base)
    assert _git(frozen, "log", "--reverse", "--format=%s", f"{copy.base}..{sha}").splitlines() == [
        "Fix greet()", "Fix greet()", "A step's"]


# A history cut off above the base, and a copy of a repository that is itself a shallow clone.
def test_shallow_histories(copy):
    commit(copy.ws, "one", **{"a.txt": "x"})
    commit(copy.ws, "two", **{"b.txt": "x"})
    (copy.ws / ".git" / "shallow").write_text(_git(copy.ws, "rev-parse", "HEAD") + "\n")
    frozen, sha = copy.signed(copy.base)
    assert _git(frozen, "rev-parse", f"{sha}^") == copy.base
    _git(copy.repo, "fetch", "-q", str(frozen), "refs/frozen/candidate:refs/heads/new")
    assert _git(copy.repo, "rev-list", "--count", "new") == "4" and not (copy.repo / ".git" / "shallow").exists()

    small, ws = copy.tmp / "small", copy.tmp / "small-ws"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{copy.repo}", str(small)], check=True)
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(small), str(ws)], check=True)
    commit(ws, "one", **{"a.txt": "x"})
    tip = _git(ws, "rev-parse", "HEAD")
    _git(ws, "branch", "frozen")
    frozen = git_ops.freeze(repo=ws, branch="frozen", expect=tip, dest=copy.tmp / "d" / "repo.frozen")
    copy.run.repo = small
    sha, _tree = commits.sign(copy.run, frozen, tip, copy.base, person.of(small), 1_700_000_000)
    _git(small, "fetch", "-q", str(frozen), "refs/frozen/candidate:refs/heads/new")
    assert _git(small, "log", "-1", "--format=%s|%an|%P", "new") == f"one|Ada Lovelace|{copy.base}"


# Any commit that is not the one asked for, not the last one alone, stops it, and the candidate stays.
def test_every_commit_is_verified(copy, monkeypatch):
    commit(copy.ws, "one", **{"a.txt": "x"})
    commit(copy.ws, "two", **{"b.txt": "x"})
    real, calls = commits.objects, []

    def other(repo, ids):
        out = real(repo, ids)
        calls.append(ids)
        return out if len(calls) == 1 else {**out, ids[0]: out[ids[0]].replace(b"one", b"0ne")}

    monkeypatch.setattr(commits, "objects", other)
    with pytest.raises(git_ops.GitError, match="did not make the commit"):
        copy.signed(copy.base)
    assert _git(copy.tmp / "c" / "repo.frozen", "rev-parse", "refs/frozen/candidate") == _git(
        copy.ws, "rev-parse", "HEAD")


# ------------------------------------------------------------------ the messages

@pytest.mark.parametrize(("message", "left"), [
    ("Fix it\n\nWhy.\n\nCo-Authored-By: Claude Opus <noreply@anthropic.com>\n", "Fix it\n\nWhy.\n"),
    (("Fix it\n\n\U0001F916 Generated with [Claude Code](https://claude.com/claude-code)\n\n"
      "Co-Authored-By: Claude <x@y>\n"), "Fix it\n"),
    ("Fix it\n\nSigned-off-by: Bot <b@c>\nReviewed-by: Bob <bob@example.org>\nCo-authored-by: Bob\n b@c\n",
     "Fix it\n\nReviewed-by: Bob <bob@example.org>\n"),
    ("Fix it\n\nAssisted-by: x\nClaude-Session: https://example.org/s\nMade-with: Haskap\nModel: gpt-5\n",
     "Fix it\n"),
    ("Fix it\n\nWorked-on-by: Night Owl\n", "Fix it\n"),
    ("Generated with Codex", ""), ("Haskap: checkpoint", ""), ("", ""),
    # What is about the change stays.
    ("feat(gemini): retry\n\n- openai: retry too\nFixes: the claude route\nGenerated by protoc 3\n",
     "feat(gemini): retry\n\n- openai: retry too\nFixes: the claude route\nGenerated by protoc 3\n"),
])
def test_own_words(message, left):
    assert change_message.own_words(message, ["Night Owl"], "fix the greeting") == left


def test_a_change_to_haskap_may_name_it():
    assert change_message.own_words("Haskap says hello", [], "make Haskap greet") == "Haskap says hello\n"
