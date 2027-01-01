# tests/entries/test_bernstein_pull_request.py
# Purpose: The pull request of Bernstein's --auto-pr (adapters/bernstein_adapter/pull_request.py), against
#   the local stand-in of GitHub (tests/support/fake_github.py over a bare repository; nothing reaches a
#   real one): the person sees the repository, the branch, the title, the text and the change, and on their
#   yes each of the run's commits is on one new branch as theirs and the pull request is open; on a no
#   nothing is sent. A request that is not the orchestrating program's own, a second one, a key in any
#   commit (also one a later commit takes away), in a message, in the title or the text, a file made to hold
#   keys, commits that do not go on from the run's start, a repository the person may not push to and a
#   branch that came meanwhile all send nothing. And, where Bernstein and Codex are installed, a real run
#   in its jail that asks for one with "options: --auto-pr", in which no command finds what lets it ask.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Bernstein or Codex is
#   not installed or no sandbox can start.

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.bernstein_adapter import pull_request
from harness.entries import homes, senders
from harness.github import auth
from tests.entries import test_bernstein_orchestrate as whole
from tests.support import agent_runs
from tests.support.fake_github import FULL, TOKEN, FakeGitHub

ME = "Octo <4242+octo@users.noreply.github.com>"
KEY = "AKIA" + "Q3EGLZ7M2XWB5TKD"


# Returns: What git says of ``repo`` for ``args``, by somebody who is not the person.
def git(repo, *args) -> str:
    who = {f"GIT_{k}_{n}": v for k in ("AUTHOR", "COMMITTER") for n, v in (("NAME", "Haskap"), ("EMAIL", "h@x"))}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, **who, "GIT_CONFIG_GLOBAL": os.devnull}).stdout.strip()


# Commits ``files`` ({path: text, None for one to remove}) in ``repo``. Returns: The commit.
def commit(repo: Path, message: str, files: dict) -> str:
    for name, text in files.items():
        at = repo / name
        if text is None:
            at.unlink()
        else:
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_text(text, encoding="utf-8")
    git(repo, "add", "-A", "-f")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


# The person's project on GitHub, and a run of Bernstein's on it.
class World:

    def __init__(self, tmp: Path, monkeypatch) -> None:
        self.tmp, self.answers, self.asked, self.events = tmp, [0], [], []
        self.bare = tmp / "gh" / f"{FULL}.git"
        self.bare.parent.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        self.hub = FakeGitHub(self.bare)
        monkeypatch.setattr(pull_request, "WEB", f"file://{tmp / 'gh'}")
        monkeypatch.setattr(pull_request, "TRANSPORT", lambda m, u, h, b: self.hub(
            m, u.replace("https://api.github.com", "https://api.test"), h, b))
        monkeypatch.setattr(auth, "load_token", lambda: (TOKEN, "file"))
        self.repo = tmp / "project"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.base = commit(self.repo, "The project", {
            "app.py": "one\n", "docs/old.txt": "old\n", "kept.log": "kept\n", ".gitignore": "*.log\n"})
        git(self.repo, "remote", "add", "origin", f"file://{self.bare}")
        git(self.repo, "push", "-q", "origin", "main")
        self.run = tmp / "run"
        (self.run / "host").mkdir(parents=True)
        self.settings(repo=str(self.repo), base=self.base)
        # What Bernstein works on: the files as given (without one the project ignores), in a
        # repository of its own.
        self.copy = tmp / "copy"
        self.copy.mkdir()
        git(self.copy, "init", "-q", "-b", "haskap")
        commit(self.copy, "start", {})
        self.start = commit(self.copy, "the working copy as given", {
            "app.py": "one\n", "docs/old.txt": "old\n", ".gitignore": "*.log\n", "earlier.txt": "before\n"})
        self.out = tmp / "out"
        self.out.mkdir()

    def settings(self, **doc) -> None:
        (self.run / "host" / "run.json").write_text(json.dumps(doc), encoding="utf-8")

    # Returns: The sender's context, whose person answers with ``answers``, in turn.
    def ctx(self) -> senders.Context:
        def answer(question, choices):
            self.asked.append((question, choices))
            return {"answered": True, "choice": self.answers.pop(0)}

        return senders.Context(SimpleNamespace(id="bernstein"), ask=answer, broker_path="", tmp=self.tmp,
                               folder=self.tmp / "scratch" / "senders", emit=self.events.append,
                               record=self.run / "way-out.jsonl", places=(self.out,))

    # The run's request for a pull request of what its copy holds now, with ``more`` in it.
    def ask(self, **more) -> dict:
        ctx = self.ctx()
        git(self.copy, "bundle", "create", "-q", str(self.out / "b"), "haskap")
        word = pull_request.allow(ctx.folder)
        return pull_request.handle({"pass": word, "bundle": str(self.out / "b"), "start": self.start,
                                    "title": "Add two files", "body": "## Summary\n\nFor @ana.\n\n---\n*Generated by Bernstein*", **more}, ctx)

    # Whether nothing at all came to GitHub.
    def untouched(self) -> bool:
        return git(self.bare, "for-each-ref", "--format=%(refname)") == "refs/heads/main" and not self.hub.pulls


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# Two agents' branches, merged as Bernstein merges them.
def _work(w: World) -> None:
    for name in ("two", "three"):
        git(w.copy, "checkout", "-q", "-b", f"agent/{name}", w.start)
        commit(w.copy, f"Write {name}\n\nIt was missing.\n\nCo-Authored-By: Bot <b@x>", {
            f"{name}.txt": f"{name}\n", ".sdd/state.json": "{}\n"})
        git(w.copy, "checkout", "-q", "haskap")
        git(w.copy, "merge", "-q", "--no-ff", "-m", f"Merge {name}", f"agent/{name}")
    commit(w.copy, "Tidy", {"app.py": "one\ntwo\n", "docs/old.txt": None})
    commit(w.copy, "Its own state", {".sdd/state.json": "{1}\n"})


def test_on_a_yes_each_commit_is_yours_and_the_pull_request_is_open(world):
    _work(world)
    got = world.ask()
    assert got["sent"], got
    (pr,) = world.hub.pulls
    assert got["text"] == pr["html_url"]
    head = "bernstein/add-two-files"
    assert (pr["head"]["ref"], pr["base"]["ref"], pr["title"], pr["draft"]) == (head, "main", "Add two files", False)
    assert "Summary" in pr["body"] and "@ana" not in pr["body"]
    assert "Generated" not in pr["body"] and "---" not in pr["body"]
    # Every commit is the person's, with its own words, on the commit the run started from.
    log = git(world.bare, "log", "--format=%an <%ae>|%cn <%ce>|%s", f"main..{head}").splitlines()
    assert {ln.split("|")[0] for ln in log} == {ln.split("|")[1] for ln in log} == {ME}
    assert sorted(ln.split("|")[2] for ln in log) == ["Merge three", "Merge two", "Tidy", "Write three", "Write two"]
    said = git(world.bare, "log", "--format=%B", f"main..{head}")
    assert "It was missing." in said and "Co-Authored" not in said and "haskap" not in said.lower()
    # What it holds: Bernstein's work alone, and all else of the project as it was.
    assert git(world.bare, "ls-tree", "-r", "--name-only", head).split() == [
        ".gitignore", "app.py", "kept.log", "three.txt", "two.txt"]
    assert git(world.bare, "show", f"{head}:app.py") == "one\ntwo"
    # What was shown is what was sent.
    ((question, choices),) = world.asked
    for words in (FULL, f"Branch: {head} (new), into main", "Title: Add two files", f"By: {ME}", "For @ana.",
                  "- Write two\n  \n  It was missing.", "+three", "-old", "earlier.txt", "not checked"):
        assert words in question, (words, question)
    assert choices == ["Do it", "Don't do it"] and "octo" in question and ".sdd" not in question
    assert world.events[0]["hosts"]["github.com"] == 1
    assert git(world.repo, "branch", "--format=%(refname:short)") == "main"
    assert not list(Path("/tmp").glob("haskap-pull-*/given.bundle"))


def test_on_a_no_nothing_is_sent(world):
    _work(world)
    world.answers = [1]
    got = world.ask()
    assert not got["sent"] and "chose not to" in got["text"] and world.untouched()
    assert not [c for c in world.hub.calls if c[0] != "GET"]


# The way in is the orchestrating program's alone, once.
def test_nothing_else_can_ask(world):
    _work(world)
    ctx = world.ctx()
    git(world.copy, "bundle", "create", "-q", str(world.out / "b"), "haskap")
    req = {"bundle": str(world.out / "b"), "start": world.start, "title": "T", "body": "B"}
    # A run that was not asked for one; then a command that does not know the word.
    assert "not Bernstein's own" in pull_request.handle({**req, "pass": ""}, ctx)["text"]
    word = pull_request.allow(ctx.folder)
    for wrong in ("", "x", word[:-1], word + "x"):
        assert "not Bernstein's own" in pull_request.handle({**req, "pass": wrong}, ctx)["text"]
    assert "not Bernstein's own" in pull_request.handle(
        {**req, "pass": word}, SimpleNamespace(folder=world.tmp / "another"))["text"]
    assert not world.asked and world.untouched()
    world.answers = [1]
    assert "chose not to" in pull_request.handle({**req, "pass": word}, ctx)["text"]
    assert "not Bernstein's own" in pull_request.handle({**req, "pass": word}, ctx)["text"]
    assert len(world.asked) == 1 and world.untouched()


@pytest.mark.parametrize("where", ["taken-away", "merged", "message", "title", "text", "file", "nul"])
def test_a_key_anywhere_stops_it_before_you_are_asked(world, where):
    _work(world)
    more, words = {}, "in the commit"
    if where == "taken-away":
        commit(world.copy, "Try it", {"conf.py": f'key = "{KEY}"\n'})
        commit(world.copy, "Clean up", {"conf.py": "key = None\n"})
        words = 'conf.py in the commit "Try it"'
    elif where == "merged":
        git(world.copy, "checkout", "-q", "-b", "agent/x", world.start)
        commit(world.copy, "Try it", {"conf.py": f'key = "{KEY}"\n'})
        commit(world.copy, "Clean up", {"conf.py": None})
        git(world.copy, "checkout", "-q", "haskap")
        git(world.copy, "merge", "-q", "--no-ff", "-m", "Merge x", "agent/x")
    elif where == "message":
        commit(world.copy, f"Use {KEY}", {"conf.py": "x\n"})
        words = "the message of a commit"
    elif where == "nul":
        commit(world.copy, "Settings", {"tool.js": f"// \0\nid = '{KEY}'\n"})
        words = "tool.js in the commit"
    elif where == "file":
        commit(world.copy, "Settings", {".env": "A=1\n"})
        words = ".env in the commit"
    else:
        more, words = {"title" if where == "title" else "body": f"With {KEY}"}, f"the {where}"
    got = world.ask(**more)
    assert not got["sent"] and "password or key" in got["text"] and words in got["text"], got
    assert KEY not in got["text"] and not world.asked and world.untouched()


def test_what_cannot_be_opened_says_why(world, monkeypatch):
    assert "nothing was changed" in world.ask()["text"]
    _work(world)
    # Not from where the run began; not a commit; no file of the run's.
    stray = git(world.copy, "commit-tree", "-m", "x", git(world.copy, "rev-parse", "HEAD^{tree}"))
    for start in (stray, "main", ""):
        assert "do not go on from" in world.ask(start=start)["text"]
    assert "not a file of this run" in world.ask(bundle=str(world.repo / "app.py"))["text"]
    (world.out / "bad").write_text("no bundle", encoding="utf-8")
    assert "could not be read" in world.ask(bundle=str(world.out / "bad"))["text"]
    world.hub.can_push = False
    assert "may not push to" in world.ask()["text"]
    world.hub.can_push = True
    # A commit GitHub has not; a project from elsewhere; none; GitHub not connected.
    ahead = commit(world.repo, "Mine", {"mine.txt": "x\n"})
    world.settings(repo=str(world.repo), base=ahead)
    assert "push it there first" in world.ask()["text"]
    world.settings(repo=str(world.copy), base=world.start)
    assert "no GitHub repository" in world.ask()["text"]
    world.settings(repo="", base="")
    assert "not on a Git project" in world.ask()["text"]
    world.settings(repo=str(world.repo), base=world.base)
    monkeypatch.setattr(auth, "load_token", lambda: (None, "none"))
    assert "not connected" in world.ask()["text"]
    assert not world.asked and world.untouched()


# A branch of that name is never written over: another is chosen, and one that comes while the person
# reads stops it.
def test_no_branch_is_written_over(world, monkeypatch):
    _work(world)
    git(world.bare, "branch", "bernstein/add-two-files", "main")
    got = world.ask()
    assert got["sent"] and world.hub.pulls[0]["head"]["ref"] == "bernstein/add-two-files-2"
    world.answers = [0]
    ask = world.ctx

    def meanwhile():
        ctx = ask()
        said = ctx._ask

        def answer(question, choices):
            git(world.bare, "branch", "bernstein/add-two-files-3", "main")
            return said(question, choices)

        ctx._ask = answer
        return ctx

    monkeypatch.setattr(world, "ctx", meanwhile)
    got = world.ask()
    assert not got["sent"] and len(world.hub.pulls) == 1, got
    assert git(world.bare, "rev-parse", "bernstein/add-two-files-3") == world.base


# Characters that would hide or turn around what is sent are written out; a long change is shown whole.
def test_the_whole_change_is_shown_as_it_is(world):
    commit(world.copy, "Write", {"a.txt": "safe \u202e evil\n", "b.js": "// \0\ngo\u00ad()\n", "long.txt": "word\n" * 2000})
    world.answers = [2, 2, 2, 1]
    assert not world.ask()["sent"]
    shown = "".join(q.split(":\n\n", 1)[1] for q, _ in world.asked)
    assert "safe <U+202E> evil" in shown and "+// <U+0000>\n+go<U+00AD>()" in shown and shown.count("+word\n") > 1500
    assert "part 4 of" in world.asked[3][0] and world.untouched()


# In its terminal it is a `run --auto-pr` the person typed that asks for one, not a goal that names it.
def test_a_run_typed_in_its_terminal_asks_for_one(monkeypatch):
    monkeypatch.syspath_prepend(str(whole.ADAPTER / "shim"))
    monkeypatch.syspath_prepend(str(whole.ADAPTER.parent / "_shared" / "injail"))
    import haskap_bernstein_pull as pull

    assert pull.typed([{"command": "status"}, {"command": "run --auto-pr --goal 'Two files'"}])
    assert not pull.typed([{"command": "run --goal 'What does --auto-pr do?'"}]) and not pull.typed([])


# What a command of an agent's could try: the same request, without the word that lets it ask.
TRY = """
import json, socket
s = socket.socket(socket.AF_UNIX)
try:
    s.connect("/run/haskap-ask.sock")
    s.sendall(json.dumps({"op": "send", "sender": "bernstein-pull-request", "title": "Mine", "body": "",
                          "bundle": "x", "start": "x"}).encode() + b"\\n")
    said = s.makefile().readline()
except OSError as exc:
    said = repr(exc)
open(sys.argv[1] + ".tried", "w").write(said)
"""


# A real run: its manager's two tasks are done by two agents, merged, and the pull request holds them once
# the person says yes; on a no the same work is in the working copy alone.
@whole.jailed
@pytest.mark.parametrize("answer", [0, 1])
def test_a_run_asks_you_and_opens_it(tmp_path, monkeypatch, answer):
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(whole, "PROBE", whole.PROBE + TRY)
    w = World(tmp_path, monkeypatch)
    git(tmp_path, "clone", "-q", str(w.repo), str(tmp_path / "ws"))
    checker, stop = whole.Checker(), threading.Event()
    checker.run_dir = w.run
    threading.Thread(target=agent_runs._person, args=(checker, [answer], stop), daemon=True).start()
    try:
        outcome, _ = whole.run(tmp_path, "agent: codex\noptions: --auto-pr\nWrite two files.\n", checker=checker)
    finally:
        stop.set()
    record = json.loads((tmp_path / "out" / "orchestration.json").read_text(encoding="utf-8"))
    assert outcome.status == "completed", (outcome.detail, record)
    (question,) = checker.questions
    for words in (f"Repository: {FULL}", "Branch: bernstein/2-tasks-completed", "Bernstein: 2 tasks completed",
                  "- Write one", "+one", "+two", ME, "README.md, probe.py"):
        assert words in question["question"], (words, question["question"])
    ws = tmp_path / "ws"
    assert (ws / "one.txt").read_text(encoding="utf-8") == "one\n"
    for x in ("one", "two"):
        # No command found what lets the run ask, and none could ask without it.
        assert (ws / f"{x}.found").read_text(encoding="utf-8") == "[]"
        assert "not Bernstein's own" in (ws / f"{x}.found.tried").read_text(encoding="utf-8")
    assert not list((tmp_path / "out").glob(".*"))
    if answer:
        assert w.untouched() and "chose not to" in outcome.detail and not record["pull_request"]["sent"]
        return
    (pr,) = w.hub.pulls
    assert pr["html_url"] in outcome.detail and pr["title"] == "Bernstein: 2 tasks completed"
    log = git(w.bare, "log", "--format=%an <%ae>|%cn <%ce>", f"main..{pr['head']['ref']}").splitlines()
    assert set(log) == {f"{ME}|{ME}"}
    names = git(w.bare, "ls-tree", "-r", "--name-only", pr["head"]["ref"]).split()
    assert {"one.txt", "two.txt", "kept.log"} <= set(names) and "probe.py" not in names, names
