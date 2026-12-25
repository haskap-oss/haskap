# tests/ui/test_go_back_server.py
# Purpose: Checks "Go back to here" as the run page's server answers it (harness.ui.go_back), against real
#   host runs: `harness host` itself runs in this process, around stand-in entries (tests/host/host_world.py)
#   and the local GitHub stand-in (tests/support/github_world). What is offered, what going back would keep
#   and do again, the words about its spending and its pull request, the new run in the conversation and the
#   old one as it was; one started once, however often it is pressed; what a run whose change is on a pull
#   request already does with it (open, merged, and a round that fixes one: never a pushed branch rewritten);
#   and every refusal.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_go_back_ui.py uses its Page.

from __future__ import annotations

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from harness.cli import main
from harness.entries import registry
from harness.github import auth
from harness.github.client import GitHubClient
from harness.host import publish
from harness.host import workflow as hw
from harness.ui import go_back, host_runs, run_finish
from tests.host.host_world import FIXED, MODEL, TEST_COMMAND, World, act
from tests.host.test_host_jail import _bwrap_works
from tests.host.test_publish import _with_credit
from tests.support.github_world import FULL, TOKEN, FakeGitHub

needs_sandbox = pytest.mark.skipif(not _bwrap_works(), reason="the sandbox the tests run in cannot start here")
NO = {"id": "no", "type": "end", "outcome": "external_blocker"}


# Returns: A plan: code, then docs, then Haskap's checks (with ``checked``) and the person's decision.
def plan(checked: bool = True) -> dict:
    ends = [("code", "docs"), ("docs", "check" if checked else "ask")]
    return {"format": hw.FORMAT, "name": "Fix greet", "start": "code", "nodes": [
        {"id": "code", "type": "agent", "agent": "claude-code", "task": "Fix greet.", "title": "Fix the greeting"},
        {"id": "docs", "type": "agent", "agent": "claude-code", "task": "Say it in the README.",
         "label": "Write what changed in the README. Keep it short."},
        *([{"id": "check", "type": "check", "of": ["code", "docs"], "kinds": ["files"]}] if checked else []),
        {"id": "ask", "type": "person", "question": "Is this what you asked for?", "of": ["code", "docs"]}, NO],
        "edges": [e for a, b in ends for e in ({"from": a, "to": b, "when": ["completed"]}, {"from": a, "to": "no"})]
        + ([{"from": "check", "to": "ask", "when": ["passed"]}, {"from": "check", "to": "no"}] if checked else [])
        + [{"from": "ask", "to": "end", "when": ["accept"]}, {"from": "ask", "to": "no"}]}


class _Proc:
    def __init__(self, code: int) -> None:
        self.pid, self.returncode = 4242, code

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


# A GitHub stand-in, a repository cloned from it and a run of plan() on it, started as Haskap starts one and
#   waiting for the person's decision; every `harness host` this window starts runs in this process.
class Page(World):

    def __init__(self, tmp_path, monkeypatch, *, state=None) -> None:
        from harness.runtime import child_reaper

        super().__init__(tmp_path / "world", monkeypatch, git=True)
        self.tries = 0
        self.script = {"claude-code": self.works}
        gh = tmp_path / "gh"
        self.bare = gh / f"{FULL}.git"
        self.bare.parent.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        self.git(self.repo, "remote", "add", "origin", f"file://{gh}/{FULL}.git")
        self.git(self.repo, "push", "-q", "origin", "main")
        _with_credit(monkeypatch)
        for k in ("graph", "pack"):
            monkeypatch.setattr(registry.get("claude-code").manifest, k, None, raising=False)
        self.fake = FakeGitHub(self.bare)
        self.client = GitHubClient(TOKEN, api="https://api.test", transport=self.fake)
        self.argv: list[list[str]] = []
        self.state = state or SimpleNamespace(popen=None)
        if state is None:
            monkeypatch.setattr(run_finish, "AUTO", False)
        self.runs = tmp_path / "host-runs"
        for k, x in (("host_runs_root", self.runs), ("github_git", f"file://{gh}"), ("host_spawn", self.spawn),
                     ("_client", lambda: self.client)):
            monkeypatch.setattr(self.state, k, x, raising=False)
        monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
        monkeypatch.setattr(auth, "load_token", lambda: (TOKEN, "file"))

    # Each try at the greeting is another one; the README's step writes the README.
    def works(self, _n) -> dict:
        if "README" in self.calls[-1]["task"]:
            return act(workspace={"README.md": "greet says more\n"})
        self.tries += 1
        return act(workspace={"app.py": FIXED + f"\n\n# try {self.tries}\n", "tests/test_try.py":
                              f"import app\n\n\ndef test_try_{self.tries}():\n    assert '# try {self.tries}' in "
                              "open(app.__file__).read()\n"})

    @staticmethod
    def git(repo, *args) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
                              ).stdout.strip()

    def spawn(self, argv, *, stdout=None, **_kw) -> _Proc:
        import contextlib
        import os

        self.argv.append(list(argv))
        with os.fdopen(os.dup(stdout), "w") as out, contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return _Proc(main(argv[argv.index("harness.cli") + 1:]))

    # Starts ``wf`` as run ``rid`` of the window, for conversation ``cid``.
    def begin(self, rid: str = "host-one", wf: dict | None = None, *, cid: str = "", extra=(), **record) -> dict:
        ui = host_runs._ui_dir(self.state, rid)
        started = {"run_id": rid, "works_on": "project", "model": MODEL, "max_usd": 5, **record}
        if cid:
            started["plan"] = {"conversation": cid, "task_version": 1, "title": "Fix greet"}
        host_runs._write(ui / "workflow.json", wf or plan())
        code, out = host_runs.launch(self.state, rid, started, model=MODEL, usd=5, goal="Fix greet",
                                     repo=str(self.repo), test_command=TEST_COMMAND, extra=tuple(extra))
        assert code == 202, out
        return self.view(rid)

    def view(self, rid: str) -> dict:
        code, v = host_runs.view(self.state, rid)
        assert code == 200, v
        return v

    # Goes back in ``rid``. Returns: the new run's id.
    def back(self, rid: str, step: str, **body) -> str:
        code, out = go_back.start(self.state, rid, {"step": step, **body})
        assert code == 202, out
        return out["run_id"]

    def decide(self, rid: str, decision: str = "approve") -> dict:
        code, out = host_runs.decide(self.state, rid, {"decision": decision, "note": "Shorter."})
        assert code == 202, out
        return self.view(rid)

    # Approves ``rid`` on its card and has its pull request opened.
    def approve(self, rid: str) -> dict:
        assert run_finish.approve(self.state, rid)[0] == 202
        run_finish.advance(self.state, rid)
        assert not run_finish._intent(self.state, rid).get("error"), run_finish._intent(self.state, rid)
        return self.view(rid)

    # Opens a pull request for host-one and starts host-two, the round that fixes it. Returns: the commit it had.
    def fixing(self) -> str:
        self.begin()
        self.approve("host-one")
        head = self.fake.pulls[0]["head"]["sha"]
        commit = json.loads((self.runs / "host-one" / "host" / "applied.json").read_text())["commit"]
        follow = {"run_id": "host-one", "repo": FULL, "branch": "haskap/host-one", "number": 1,
                  "url": "https://github.test/acme/widgets/pull/1", "head_sha": head, "base_branch": "main"}
        self.begin("host-two", follow_up=follow, start_ref=commit, fixes={"number": 1, "kind": "check", "name": "lint"},
                   extra=("--start-ref", commit, "--follow-up", json.dumps(follow)))
        return head

    def app(self, rid: str) -> str:
        return (self.runs / rid / "host" / "workspace" / "app.py").read_text()


@pytest.fixture
def page(tmp_path, monkeypatch) -> Page:
    return Page(tmp_path, monkeypatch)


def test_what_it_offers_and_says_before_it_starts(page):
    v = page.begin(wf=plan(checked=False))
    assert v["state"] == "waiting" and v["back"]["steps"] == {"code": [1], "docs": [1]}, v["back"]
    assert v["back"]["from"] is None and v["back"]["attempts"] == []
    code, g = host_runs.run_graph(page.state, "host-one")
    assert code == 200 and {n["back"] for n in g["nodes"] if n.get("back")} == {"code", "docs"}
    code, out = go_back.look(page.state, "host-one", "docs")
    assert code == 200, out
    assert out["step"] == {"id": "docs", "name": "Write what changed in the README"}
    assert out["kept"] == ["Fix the greeting"] and out["again"] == ["Write what changed in the README"]
    assert out["note"] and out["visits"][0]["n"] == 1 and out["visits"][0]["at"] and out["wider"] == []
    assert any("spending limit of $5.00" in x for x in out["good"])
    assert any("still waits for your decision" in x for x in out["good"])


@needs_sandbox
def test_it_starts_a_run_of_its_own_once_and_the_old_one_stays(page):
    page.begin()
    was = page.app("host-one")
    new = page.back("host-one", "code", note="in French", request_id="press-1")
    code, out = go_back.start(page.state, "host-one", {"step": "code", "note": "in French", "request_id": "press-1"})
    assert code == 202 and out["repeated"] and out["run_id"] == new
    argv = page.argv[-1]
    assert argv[argv.index("host") + 1:][:2] == ["back", "host-one"] and "--note=in French" in argv
    v = page.view(new)
    assert v["state"] == "waiting" and v["can"]["decide"], v
    assert v["back"]["from"] | {"at": 0} == {"run_id": "host-one", "step": "code", "name": "Fix the greeting", "visit": 1,
                                             "note": "in French", "model": "", "at": 0, "left_out": []}
    assert v["max_usd"] == 5 and "in French" in next(n for n in json.loads(
        (page.runs / new / "host" / "workflow.json").read_text())["nodes"] if n["id"] == "code")["task"]
    assert any("Went back to" in e["text"] for e in v["events"]), v["events"]
    old = page.view("host-one")
    assert old["state"] == "waiting" and page.app("host-one") == was != page.app(new)
    assert [(a["run_id"], a["name"]) for a in old["back"]["attempts"]] == [(new, "Fix the greeting")]
    # Both can still be decided, and each has a branch of its own.
    assert page.decide(new)["outcome"] == page.decide("host-one")["outcome"] == "completed"


def test_the_conversation_has_it_as_its_next_run(page, monkeypatch):
    from harness.haskap_agents import planner

    kept = []
    monkeypatch.setattr(planner, "record_run", lambda cid, rec, **_kw: kept.append((cid, rec)))
    page.begin(wf=plan(checked=False), cid="planner-0123456789abcdef")
    new = page.back("host-one", "docs")
    ((cid, rec),) = kept
    assert cid == "planner-0123456789abcdef"
    assert (rec["run_id"], rec["again_of"], rec["went_back"], rec["task_version"]) == (
        new, "host-one", "Write what changed in the README", 1)
    assert page.tries == 1                          # (the first step was not done again)


# What the person decided before the step is the old run's to tell the conversation of.
def test_a_decision_is_told_to_haskap_once(page):
    from harness.haskap_agents import ledger

    wf = plan(checked=False)
    wf["edges"].insert(-1, {"from": "ask", "to": "code", "when": ["revise"], "max": 2})
    page.begin(wf=wf)
    page.decide("host-one", "revise")
    assert page.view("host-one")["back"]["steps"] == {"code": [1, 2], "docs": [1, 2], "ask": [1]}
    _code, out = go_back.look(page.state, "host-one", "code", 2)
    assert out["kept"] == ["Fix the greeting, time 1", "Write what changed in the README, time 1", "Your decision"], out
    new = page.back("host-one", "code", visit=2)
    assert len(ledger.run_event(page.runs / "host-one")["decisions"]) == 1
    assert ledger.run_event(page.runs / new)["decisions"] == []


def test_what_it_refuses(page, monkeypatch):
    page.begin(wf=plan(checked=False))
    assert go_back.look(page.state, "host-none", "code")[0] == 404
    code, out = go_back.look(page.state, "host-one", "ask")
    assert code == 409 and "has not finished" in out["error"]
    code, out = go_back.start(page.state, "host-one", {"step": "code", "model": "nowhere"})
    assert code == 400 and out["error"]
    page.decide("host-one")
    code, out = go_back.start(page.state, "host-one", {"step": "ask", "note": "no"})
    assert code == 400 and "takes no note" in out["error"]
    monkeypatch.setattr(go_back, "_running", lambda *a: True)
    for got in (go_back.look(page.state, "host-one", "code"), go_back.start(page.state, "host-one", {"step": "code"})):
        assert got[0] == 409 and "still working" in got[1]["error"]
    monkeypatch.undo()


def test_a_run_from_before_steps_were_kept_says_so(page):
    page.begin(wf=plan(checked=False))
    shutil.rmtree(page.runs / "host-one" / "host" / "steps")
    code, out = go_back.look(page.state, "host-one", "code")
    assert code == 409 and out["kind"] == "not_kept" and "did not keep" in out["error"]
    assert go_back.start(page.state, "host-one", {"step": "code"})[0] == 409
    assert page.view("host-one")["back"]["attempts"] == []


# Its pull request is open: it stays as it is, and the new run opens one of its own.
@needs_sandbox
def test_a_run_whose_pull_request_is_open(page):
    page.begin()
    page.approve("host-one")
    head = page.git(page.bare, "rev-parse", "refs/heads/haskap/host-one")
    _code, out = go_back.look(page.state, "host-one", "code")
    assert any("Pull request #1 stays open as it is" in x for x in out["good"]), out["good"]
    new = page.back("host-one", "code")
    v = page.approve(new)
    assert v["finish"]["pr"]["number"] == 2 and len(page.fake.pulls) == 2, v["finish"]
    assert page.git(page.bare, "rev-parse", "refs/heads/haskap/host-one") == head
    assert "# try 2" in page.git(page.bare, "show", f"refs/heads/haskap/{new}:app.py")
    assert page.view("host-one")["finish"]["stage"] == "open"


@needs_sandbox
def test_a_run_whose_pull_request_is_merged(page):
    page.begin()
    page.approve("host-one")
    publish._append(page.runs / "host-one", {"event": "merged", "number": 1})
    _code, out = go_back.look(page.state, "host-one", "docs")
    assert any("Pull request #1 is merged, and what it brought stays" in x for x in out["good"]), out["good"]
    assert page.view(page.back("host-one", "docs"))["state"] == "waiting"


# A round that fixes a pull request, gone back in: before it pushed, the new one takes its place; once it
# did, the new one's change goes on top of what was pushed, and its card follows the pull request.
@needs_sandbox
@pytest.mark.parametrize("pushed", [False, True])
def test_a_round_that_fixes_a_pull_request(page, pushed):
    head = page.fixing()
    if pushed:
        page.approve("host-two")
    now = page.git(page.bare, "rev-parse", "refs/heads/haskap/host-one")
    assert (now != head) is pushed
    _code, out = go_back.look(page.state, "host-two", "code")
    want = "added there as one more commit" if pushed else "its change goes to pull request #1"
    assert any(want in x for x in out["good"]), out["good"]
    new = page.back("host-two", "code")
    v = page.approve(new)
    assert v["finish"]["pr"]["number"] == 1 and len(page.fake.pulls) == 1, v["finish"]
    top = page.git(page.bare, "rev-parse", "refs/heads/haskap/host-one")
    assert page.git(page.bare, "rev-parse", f"{top}^") == now
    assert "# try 3" in page.git(page.bare, "show", f"{top}:app.py")
    f = page.view("host-two")["finish"]
    if pushed:
        assert (f["stage"], f["fix_run"], f["went_on"]) == ("fixing", new, True)


# A plan changed since, a newer version of it in the conversation and a machine that is away are each said.
def test_it_says_which_plan_it_follows_and_where_it_runs(page, monkeypatch):
    from harness.haskap_agents import plan_versions, planner
    from harness.host import cli

    page.begin(wf=plan(checked=False), cid="planner-0123456789abcdef")
    host = page.runs / "host-one" / "host"
    now = json.loads((host / "workflow.json").read_text())
    now["nodes"][1]["task"] = "Say it in the changelog."
    (host / "workflow.json").write_text(json.dumps(now))
    monkeypatch.setattr(planner, "_load", lambda *a, **kw: SimpleNamespace(doc={}))
    monkeypatch.setattr(plan_versions, "version_of", lambda doc: 3)
    settings = json.loads((host / cli.RUN_FILE).read_text())
    (host / cli.RUN_FILE).write_text(json.dumps({**settings, "machine": "ssh-attic"}))
    monkeypatch.setattr(cli, "machine_refusal", lambda mid: "it is off")
    good = go_back.look(page.state, "host-one", "docs")[1]["good"]
    assert any("the plan as it was then" in x for x in good), good
    assert any("follows version 1 of the plan" in x and "version 3" in x for x in good), good
    assert any("cannot take its steps now. The new attempt waits" in x for x in good), good
    monkeypatch.setattr(cli, "machine_refusal", lambda mid: "")
    assert any("Its steps run on" in x for x in go_back.look(page.state, "host-one", "docs")[1]["good"])


# What it says, and why it refuses, come in the person's language.
def test_it_speaks_the_persons_language(page, monkeypatch):
    from harness.runtime import language

    page.begin(wf=plan(checked=False))
    monkeypatch.setattr(language, "current", lambda: "de")
    assert any("Ausgabenlimit" in x for x in go_back.look(page.state, "host-one", "docs")[1]["good"])
    assert "nicht fertig geworden" in go_back.look(page.state, "host-one", "ask")[1]["error"]


# Started as the window starts it, in a process of its own with nothing stood in: a decision gone back to waits
# for the person again.
def test_it_starts_in_a_process_of_its_own(page, monkeypatch):
    import time

    page.begin(wf=plan(checked=False))
    page.decide("host-one", "reject")
    monkeypatch.setattr(page.state, "host_spawn", None)
    page.state.popen = subprocess.Popen
    new = page.back("host-one", "ask")
    deadline = time.monotonic() + 90
    while host_runs.working(new) and time.monotonic() < deadline:
        time.sleep(0.2)
    v = page.view(new)
    assert v["state"] == "waiting" and v["can"]["decide"], (v, (page.runs / "ui" / new / "output.log"))
    assert page.app(new) == page.app("host-one") and page.view("host-one")["outcome"] != v.get("outcome")
