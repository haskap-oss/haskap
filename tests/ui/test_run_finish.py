# tests/ui/test_run_finish.py
# Purpose: Checks how a run ends in its conversation (harness.ui.run_finish) against real host
#   runs (tests/host/host_world.py) and the local GitHub stand-in (tests/support/github_world:
#   a bare repository answered by FakeGitHub; nothing reaches a real remote and no model is
#   called): the finish card's states in order (Done, approving, the pull request open with its
#   checks running, Ready, merged), Approve opening the pull request ready for review and
#   Settings turning that off, the watch reading checks, reviews and mergeability with backoff,
#   a failing check's Fix it round pushing to the same branch of the same pull request, a review
#   asking for changes, a merge conflict, a standing "merge it when it's green" honoured (and
#   nothing merged without one), nothing posted to GitHub without a press, and the other
#   scenarios' facts (the decision before a step, the spending limit's estimate, a plan's usage
#   limit, a step that failed, a step sent back and fixed).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.github import auth
from harness.github.client import GitHubClient
from harness.host import graph, publish
from harness.record.audit import AuditLog
from harness.ui import host_runs, run_finish
from tests.host.host_world import World, act
from tests.host.test_host_checks import SETTINGS, _fix, _wf
from tests.host.test_host_jail import _bwrap_works
from tests.host.test_publish import _with_credit
from tests.support.github_world import FULL, TOKEN, FakeGitHub

needs_sandbox = pytest.mark.skipif(not _bwrap_works(),
                                   reason="the sandbox the tests run in cannot start here")
CID = "planner-0123456789abcdef"
# The second round's change: greet keeps its fix and gains a docstring.
FIXED_TWICE = "def greet():\n    \"\"\"Say hello.\"\"\"\n    return 'hello, world'\n"
DOC_TEST = ("from app import greet\n\n\ndef test_doc():\n"
            "    assert greet.__doc__ == 'Say hello.'\n")


def _git(repo, *args, check=True) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=check, capture_output=True,
                          text=True).stdout.strip()


class _Proc:
    def __init__(self, argv):
        self.argv, self.pid, self.returncode = argv, 4242, 0

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


# The fix-greet workflow with its decision's way back, as Haskap's own workflows have it: Ask
# for changes takes it back to its step, twice at most.
def _wf_revisable() -> dict:
    wf = _wf()
    at = next(k for k, e in enumerate(wf["edges"]) if e == {"from": "approve", "to": "no"})
    wf["edges"].insert(at, {"from": "approve", "to": "code", "when": ["revise"], "max": 2})
    return wf


# A host run of the fix-greet workflow waiting for the person's decision, on a repository
# cloned from the stand-in GitHub; a UI state over its runs folder whose `harness host` is the
# world's own host (a resume with a decision drives the same run in this process). With
# ``state`` (a real UI's, for the browser tests), that state is set up so, and the watcher
# runs by itself.
# Returns: (World, {"bare", "git_base", "fake", "client", "state", "seen"}).
def _waiting(tmp_path, monkeypatch, *, conversation: str = "", state=None):
    from harness.runtime import child_reaper

    if state is None:
        monkeypatch.setattr(run_finish, "AUTO", False)
    w = World(tmp_path, monkeypatch, git=True)
    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    git_base = f"file://{gh}"
    _git(w.repo, "remote", "add", "origin", f"{git_base}/{FULL}.git")
    _git(w.repo, "push", "-q", "origin", "main")
    _with_credit(monkeypatch)
    w.script = {"claude-code": _fix}
    status = w.host(_wf_revisable(), **SETTINGS).start()
    assert status["status"] == "waiting", status
    graph.write_json(w.run_dir / "host" / "run.json", {"repo": str(w.repo), "max_usd": 5,
                                                      "goal": "Fix greet", "model": "a/b"})
    fake = FakeGitHub(bare)
    client = GitHubClient(TOKEN, api="https://api.test", transport=fake)
    seen: list[list[str]] = []
    worlds = {w.run_id: w}

    def spawn(argv, **_kw):
        seen.append(list(argv))
        what = argv[argv.index("host") + 1]
        if what == "resume":
            rid = argv[argv.index("resume") + 1]
            dec = argv[argv.index("--decision") + 1] if "--decision" in argv else None
            note = argv[argv.index("--note") + 1] if "--note" in argv else ""
            got = worlds[rid]
            got.host(got.wf, **got.settings).resume({"decision": dec, "note": note} if dec
                                                    else None)
        return _Proc(argv)

    w.wf, w.settings = _wf_revisable(), SETTINGS
    if state is None:
        state = SimpleNamespace(popen=None)
    for k, x in (("host_runs_root", w.root), ("github_git", git_base), ("host_spawn", spawn),
                 ("_client", lambda: client), ("worlds", worlds)):
        monkeypatch.setattr(state, k, x, raising=False)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(auth, "load_token", lambda: (TOKEN, "file"))
    started = {"run_id": w.run_id, "works_on": "project", "model": "a/b", "max_usd": 5}
    if conversation:
        started["plan"] = {"conversation": conversation, "task_version": 1, "title": "Fix greet"}
    host_runs._write(host_runs._ui_dir(state, w.run_id) / "started.json", started)
    return w, {"bare": bare, "git_base": git_base, "fake": fake, "client": client,
               "state": state, "seen": seen}


def _view(g, rid):
    code, v = host_runs.view(g["state"], rid)
    assert code == 200, v
    return v


# Posts nothing: every call the stand-in GitHub got was a read.
def _only_reads(fake) -> bool:
    return all(m == "GET" or (m == "POST" and p == "/graphql") for m, p in fake.calls)


def _open(w, g):
    assert run_finish.approve(g["state"], w.run_id)[0] == 202
    assert run_finish.advance(g["state"], w.run_id) is True
    (pr,) = g["fake"].pulls
    return pr


# GitHub shows a pull request as ready some seconds before it lists its checks: one pushed a moment ago
# with none is still being checked; a repository with no checks at all is ready soon after.
@needs_sandbox
def test_one_just_pushed_is_not_ready_before_its_checks_are_listed(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    _open(w, g)
    now = time.time()
    watch = run_finish.poll(g["state"], w.run_id, now=now)
    assert watch["phase"] == "pending" and _view(g, w.run_id)["finish"]["stage"] == "open", watch
    assert run_finish.poll(g["state"], w.run_id, now=now + run_finish.CHECKS_APPEAR + 1)["phase"] == "ready"


@needs_sandbox
def test_the_finish_card_changes_in_place_from_done_to_merged(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    v = _view(g, w.run_id)
    f = v["finish"]
    assert v["decision"] == {"kind": "finish"}
    assert f["stage"] == "done" and f["open_pr"] is True, f
    assert f["changed"] == {"files": 1, "added": 1, "removed": 1}, f
    assert "Tests" in f["checks"] and f["checks"].endswith("passed."), f
    assert f["review"].startswith("Reviewer") or f["review"] == "", f
    # Nothing is posted before Approve.
    assert not g["fake"].pulls and _only_reads(g["fake"])
    pr = _open(w, g)
    # Approve opens it ready for review, with the drafted words.
    assert not pr["draft"] and pr["head"]["ref"] == "haskap/host-test"
    assert "## What was asked" in pr["body"]
    v = _view(g, w.run_id)
    assert v["finish"]["stage"] == "open" and v["finish"]["pr"]["number"] == 1, v["finish"]
    final = publish.journal(w.run_dir)[-1]["head_sha"]
    # GitHub's checks running: pending, then passing: Ready.
    g["fake"].check_runs[final] = [{"name": "ci / test", "status": "in_progress"},
                                   {"name": "ci / lint", "status": "completed",
                                    "conclusion": "success"}]
    calls = len(g["fake"].calls)
    watch = run_finish.poll(g["state"], w.run_id, now=time.time())
    assert watch["phase"] == "pending" and watch["checks"] == {"total": 2, "done": 1,
                                                              "failed": []}, watch
    assert all(m == "GET" for m, _p in g["fake"].calls[calls:])
    v = _view(g, w.run_id)
    assert v["finish"]["stage"] == "open" and v["finish"]["pr"]["checks"] == {"total": 2,
                                                                              "done": 1}
    g["fake"].check_runs[final][0].update(status="completed", conclusion="success")
    watch = run_finish.poll(g["state"], w.run_id, now=time.time())
    assert watch["phase"] == "ready" and watch["all_ok"], watch
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "ready"
    # The Ready card offers the methods the repository allows (the first one first, none used
    # there yet) and the message a merge carries: with no model connected, the plain one (what
    # was asked, the file changed), with the pull request's number; the branch's commit has it.
    assert f["pr"]["methods"] == ["merge", "squash", "rebase"] and f["pr"]["method"] == "merge"
    title = f["pr"]["message"]["title"]
    assert title.endswith(" (#1)") and "Haskap" not in title, f["pr"]["message"]
    assert "app.py" in f["pr"]["message"]["body"]
    said = subprocess.run(["git", "-C", str(g["bare"]), "log", "-1", "--format=%s", final],
                          check=True, capture_output=True, text=True).stdout.strip()
    assert f"{said} (#1)" == title
    # Ready, nothing asked: the watch never merges by itself.
    assert not g["fake"].merges
    assert run_finish.merge(g["state"], w.run_id, {"method": "octopus"})[0] == 400
    assert run_finish.merge(g["state"], w.run_id, {"method": "squash", "title": " "})[0] == 400
    code, out = run_finish.merge(g["state"], w.run_id, {"method": "squash",
                                                        "title": "Greet properly",
                                                        "message": "Callers get text."})
    assert code == 200, out
    (m,) = g["fake"].merges
    assert m["head"] == final and m["method"] == "squash"
    assert (m["title"], m["message"]) == ("Greet properly", "Callers get text.")
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "merged" and f["pr"]["merged_by"] == "you", f
    # The method chosen is offered first next time on this repository; the settings keep it.
    assert run_finish.remembered_method(FULL) == "squash"
    assert run_finish.save_settings({"open_pr": True})[0] == 200
    assert run_finish.remembered_method(FULL) == "squash"
    # Nothing is read once it is merged.
    assert run_finish.advance(g["state"], w.run_id, now=time.time() + 10_000) is False


@needs_sandbox
def test_approve_keeps_the_change_on_its_branch_when_settings_say_so(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    assert run_finish.save_settings({"open_pr": False})[0] == 200
    assert run_finish.settings() == {"open_pr": False}
    assert run_finish.approve(g["state"], w.run_id) == (202, {"ok": True, "open_pr": False})
    run_finish.advance(g["state"], w.run_id)
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "kept" and f["branch"] == "haskap/host-test", f
    # A key in what was asked is in none of what others read, which the card says.
    assert f["taken_out"] is False
    asked = w.run_dir / "host" / "run.json"
    asked.write_text(json.dumps({**json.loads(asked.read_text()), "goal": "Use ghp_" + "aB3d" * 9}), encoding="utf-8")
    assert _view(g, w.run_id)["finish"]["taken_out"] is True
    assert not g["fake"].pulls and _only_reads(g["fake"])
    assert run_finish.save_settings({"open_pr": "yes"})[0] == 400


@needs_sandbox
def test_the_watch_backs_off_and_waits_longer_on_errors(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    _open(w, g)
    final = publish.journal(w.run_dir)[-1]["head_sha"]
    g["fake"].check_runs[final] = [{"name": "ci", "status": "queued"}]
    now = time.time()
    first = run_finish.poll(g["state"], w.run_id, now=now)
    second = run_finish.poll(g["state"], w.run_id, now=now + 20)
    third = run_finish.poll(g["state"], w.run_id, now=now + 50)
    # (Opened, it was pending already: each read that finds it so waits longer.)
    assert first["interval"] == pytest.approx(run_finish.FIRST_POLL * 1.5)
    assert second["interval"] == pytest.approx(run_finish.FIRST_POLL * 1.5 ** 2)
    assert third["interval"] > second["interval"] and third["next_at"] == now + 50 + third[
        "interval"]
    # Not due yet: nothing is read.
    calls = len(g["fake"].calls)
    run_finish.advance(g["state"], w.run_id, now=now + 51)
    assert len(g["fake"].calls) == calls
    g["fake"].fail_next("GET", "/pulls/1", network=True)
    bad = run_finish.poll(g["state"], w.run_id, now=now + 200)
    assert bad["errors"] == 1 and bad["interval"] == run_finish.FIRST_POLL * 2 and bad["error"]
    assert bad["phase"] == "pending"


# The second round of a Fix it: a host run of the same workflow in the same runs folder,
# started from argv's --start-ref with argv's --follow-up as its settings (as `harness host run`
# makes it), whose writing step adds greet's docstring.
def _second_round(w, g, argv, tmp_path):
    import copy

    from harness.host import cli as host_cli
    from harness.runtime import host_git

    rid = argv[argv.index("--run-id") + 1]
    start = argv[argv.index("--start-ref") + 1]
    follow = json.loads(argv[argv.index("--follow-up") + 1])
    r = copy.copy(w)
    r.run_id, r.run_dir = rid, w.root / rid
    r.audit = AuditLog(w.root, rid)
    r.workspace = r.run_dir / "host" / "workspace"
    r.workspace.parent.mkdir(parents=True)
    host_cli.working_copy(w.repo, r.workspace)
    assert host_git.run(r.workspace, "checkout", "-q", "--detach", start).returncode == 0
    r.base = host_git.out(r.workspace, "rev-parse", "HEAD").strip()
    if follow.get("merge_base"):
        # (As `harness host run` lays it: the base merged in, the conflicts marked.)
        assert host_cli._merge_base_in(r.workspace, w.root, follow)
        assert "<<<<<<<" in (r.workspace / "app.py").read_text(encoding="utf-8")
    task = json.loads((host_runs._ui_dir(g["state"], rid) / "workflow.json").read_text(encoding="utf-8"))
    r.wf = _wf_revisable()
    r.wf["nodes"][0]["task"] = next(n["task"] for n in task["nodes"] if n["id"] == "code")
    r.settings = {k: v for k, v in SETTINGS.items() if k not in ("fail_to_pass", "protected")}
    # (The stand-in entry run is the first world's: it follows its script.) The fix and a test
    # of it, which Haskap's checks need of a change.
    w.script = {"claude-code": lambda _n: act(workspace={"app.py": FIXED_TWICE,
                                                         "tests/test_doc.py": DOC_TEST})}
    graph.write_json(r.run_dir / "host" / "run.json", {"repo": str(w.repo), "follow_up": follow,
                                                       "goal": "Fix #1"})
    status = r.host(r.wf, **r.settings).start()
    assert status["status"] == "waiting", status
    g["state"].worlds[rid] = r
    return r, follow


@needs_sandbox
def test_a_failing_check_and_fix_it_push_to_the_same_pull_request(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    _open(w, g)
    final = publish.journal(w.run_dir)[-1]["head_sha"]
    g["fake"].check_runs[final] = [
        {"name": "ci / lint", "status": "completed", "conclusion": "failure",
         "details_url": "https://github.test/acme/widgets/runs/7",
         "output": {"title": "line too long", "summary": "app.py:2: E501 line too long"}},
        {"name": "ci / test", "status": "completed", "conclusion": "success"}]
    watch = run_finish.poll(g["state"], w.run_id, now=time.time())
    assert watch["phase"] == "failed", watch
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "failed" and f["pr"]["failed"]["name"] == "ci / lint", f
    assert f["pr"]["failed"]["url"].endswith("/runs/7")
    posted = [c for c in g["fake"].calls if c[0] != "GET" and c[1] != "/graphql"]
    code, out = run_finish.fix(g["state"], w.run_id)
    assert code == 202, out
    # Fix it reads GitHub and starts a round; it posts nothing.
    assert [c for c in g["fake"].calls if c[0] != "GET" and c[1] != "/graphql"] == posted
    argv = g["seen"][-1]
    assert argv[argv.index("host") + 1] == "run"
    applied = json.loads((w.run_dir / "host" / "applied.json").read_text(encoding="utf-8"))
    assert argv[argv.index("--start-ref") + 1] == applied["commit"]
    follow = json.loads(argv[argv.index("--follow-up") + 1])
    assert follow["number"] == 1 and follow["branch"] == "haskap/host-test"
    assert follow["head_sha"] == final and follow["base_branch"] == "main"
    task = (host_runs._ui_dir(g["state"], out["run_id"]) / "workflow.json").read_text(encoding="utf-8")
    assert "ci / lint" in task and "E501 line too long" in task and "From Haskap" in task
    assert _view(g, w.run_id)["finish"]["stage"] == "fixing"
    # The second round, approved: its fix goes to the same branch, the same pull request.
    r, _follow = _second_round(w, g, argv, tmp_path)
    started = host_runs._ui_dir(g["state"], r.run_id) / "started.json"
    host_runs._write(started, {**json.loads(started.read_text(encoding="utf-8")), "run_id": r.run_id,
                               "works_on": "project", "follow_up": follow})
    f = _view(g, r.run_id)["finish"]
    # Its Done card says it is the fix for #1, and what it fixes there.
    assert f["stage"] == "done" and f["fixes"] == {"number": 1, "kind": "check",
                                                    "name": "ci / lint", "who": "", "n": 0}, f
    # GitHub shows the pull request at its old head for a while after the push: said when it takes too
    # long, and a retry goes on from there.
    monkeypatch.setattr(publish, "HEAD_WAITS", (0, 0))
    g["fake"].head_lag = 4
    assert run_finish.approve(g["state"], r.run_id)[0] == 202
    run_finish.advance(g["state"], r.run_id)
    assert "yet" in run_finish._intent(g["state"], r.run_id)["error"]
    code, out = run_finish.act(g["state"], r.run_id, {"action": "retry_open"})
    assert code == 200 and g["fake"].head_lag == 0, out
    assert len(g["fake"].pulls) == 1, g["fake"].pulls
    new = _git(g["bare"], "rev-parse", "refs/heads/haskap/host-test")
    assert new != final and _git(g["bare"], "rev-parse", f"{new}^") == final
    assert _git(g["bare"], "show", f"{new}:app.py") + "\n" == FIXED_TWICE
    assert g["fake"].pulls[0]["head"]["sha"] == new
    rec = publish.journal(r.run_dir)[-1]
    assert rec["event"] == "pr_opened" and rec["number"] == 1 and rec["follow_up"]
    f = _view(g, r.run_id)["finish"]
    assert f["stage"] == "open" and f["pr"]["follow_up"] and f["pr"]["number"] == 1, f
    # The first run's watch has handed over: it reads nothing more.
    assert run_finish.advance(g["state"], w.run_id, now=time.time() + 10_000) is False


@needs_sandbox
def test_a_follow_up_never_overwrites_a_branch_that_moved(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    _open(w, g)
    final = publish.journal(w.run_dir)[-1]["head_sha"]
    g["fake"].check_runs[final] = [{"name": "ci", "status": "completed",
                                    "conclusion": "failure"}]
    run_finish.poll(g["state"], w.run_id, now=time.time())
    code, out = run_finish.fix(g["state"], w.run_id)
    assert code == 202, out
    r, _ = _second_round(w, g, g["seen"][-1], tmp_path)
    # Someone pushes to the branch meanwhile.
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(g["bare"]), str(other))
    _git(other, "checkout", "-q", "haskap/host-test")
    (other / "NOTES.md").write_text("mine\n", encoding="utf-8")
    _git(other, "add", "NOTES.md")
    _git(other, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "mine")
    _git(other, "push", "-q", "origin", "haskap/host-test")
    moved = _git(g["bare"], "rev-parse", "refs/heads/haskap/host-test")
    host_runs._write(host_runs._ui_dir(g["state"], r.run_id) / "started.json",
                     {"run_id": r.run_id, "works_on": "project"})
    assert run_finish.approve(g["state"], r.run_id)[0] == 202
    run_finish.advance(g["state"], r.run_id)
    assert _git(g["bare"], "rev-parse", "refs/heads/haskap/host-test") == moved
    f = _view(g, r.run_id)["finish"]
    assert f["stage"] == "not_opened" and "no longer at" in f["why"], f


@needs_sandbox
def test_a_review_asking_for_changes_and_a_merge_conflict(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    _open(w, g)
    final = publish.journal(w.run_dir)[-1]["head_sha"]
    g["fake"].check_runs[final] = [{"name": "ci", "status": "completed",
                                    "conclusion": "success"}]
    g["fake"].reviews[1] = [{"user": {"login": "maria"}, "state": "CHANGES_REQUESTED",
                             "body": "Please add a docstring to greet.",
                             "html_url": "https://github.test/acme/widgets/pull/1#review-9"}]
    watch = run_finish.poll(g["state"], w.run_id, now=time.time())
    assert watch["phase"] == "changes", watch
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "changes" and f["pr"]["changes"]["who"] == "maria", f
    assert f["pr"]["changes"]["url"].endswith("#review-9")
    code, out = run_finish.fix(g["state"], w.run_id)
    assert code == 202, out
    task = (host_runs._ui_dir(g["state"], out["run_id"]) / "workflow.json").read_text(encoding="utf-8")
    assert "Please add a docstring to greet." in task and "@maria" in task
    # A merge conflict: main changed the same line meanwhile.
    w2, g2 = _waiting(tmp_path / "two", monkeypatch)
    _open(w2, g2)
    other = tmp_path / "two" / "other"
    _git(tmp_path, "clone", "-q", str(g2["bare"]), str(other))
    (other / "app.py").write_text("def greet():\n    return 'howdy'\n", encoding="utf-8")
    _git(other, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qam", "howdy")
    _git(other, "push", "-q", "origin", "main")
    watch = run_finish.poll(g2["state"], w2.run_id, now=time.time())
    assert watch["phase"] == "conflict", watch
    assert _view(g2, w2.run_id)["finish"]["stage"] == "conflict"
    code, out = run_finish.fix(g2["state"], w2.run_id)
    assert code == 202, out
    task = (host_runs._ui_dir(g2["state"], out["run_id"]) / "workflow.json").read_text(encoding="utf-8")
    assert "conflicts with main" in task and "conflict markers" in task
    argv = g2["seen"][-1]
    follow = json.loads(argv[argv.index("--follow-up") + 1])
    main = _git(g2["bare"], "rev-parse", "refs/heads/main")
    assert follow["merge_base"] == main, follow
    # The second round starts from the head with main merged in, the conflict marked; resolved
    # and approved, its fix is a merge of main pushed to the same pull request.
    r, _ = _second_round(w2, g2, argv, tmp_path / "two")
    host_runs._write(host_runs._ui_dir(g2["state"], r.run_id) / "started.json",
                     {"run_id": r.run_id, "works_on": "project"})
    assert run_finish.approve(g2["state"], r.run_id)[0] == 202
    run_finish.advance(g2["state"], r.run_id)
    new = _git(g2["bare"], "rev-parse", "refs/heads/haskap/host-test")
    parents = _git(g2["bare"], "rev-list", "--parents", "-n", "1", new).split()[1:]
    old = publish.journal(w2.run_dir)[-1]["head_sha"]
    assert parents == [old, main], parents
    assert len(g2["fake"].pulls) == 1
    watch = run_finish.poll(g2["state"], r.run_id, now=time.time())
    assert watch["phase"] != "conflict" and watch["mergeable"] is True, watch


# Ask for changes is offered, and taken, only where the workflow goes back to its steps with
# rounds left; a workflow without that way back (imported, or edited without it) would end the
# run, so the decision is refused and the card leaves the button out.
def test_ask_for_changes_only_where_the_workflow_takes_it(tmp_path, monkeypatch):
    wf = _wf_revisable()
    assert host_runs.revisable(wf, tmp_path, "approve")
    assert not host_runs.revisable(_wf(), tmp_path, "approve")
    assert not host_runs.revisable(wf, tmp_path, "check") and not host_runs.revisable(wf, tmp_path, "")
    (tmp_path / "audit.jsonl").write_text("".join(
        json.dumps({"event": "host_step", "node": "approve", "node_type": "person",
                    "outcome": "revise"}) + "\n" for _ in range(2)), encoding="utf-8")
    assert not host_runs.revisable(wf, tmp_path, "approve")      # its two rounds used


@needs_sandbox
def test_a_run_without_a_way_back_refuses_ask_for_changes(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    assert _view(g, w.run_id)["can"]["revise"] is True
    graph.write_json(w.run_dir / "host" / "workflow.json", _wf())
    v = _view(g, w.run_id)
    assert v["can"]["decide"] and v["can"]["revise"] is False
    code, out = host_runs.decide(g["state"], w.run_id, {"decision": "revise", "note": "shorter"})
    assert code == 409 and "can’t take changes" in out["error"], out
    assert _view(g, w.run_id)["state"] == "waiting"


# A comment thread on a line, as GitHub's GraphQL lists it.
def _thread(tid, body, line=2, resolved=False):
    url = f"https://github.test/acme/widgets/pull/1#discussion_{tid}"
    return {"id": tid, "isResolved": resolved, "isOutdated": False, "path": "app.py", "line": line,
            "originalLine": line, "comments": {"nodes": [{"databaseId": 1, "url": url, "body": body,
                                                          "createdAt": "2026-12-07T10:00:00Z",
                                                          "author": {"login": "maria"}}]}}


# What GitHub says reaches the card whole: every failed check (the first three named, all
# counted); a review asking for changes with no words of its own, by its first comment on a line;
# open comments on a pull request that can be merged (it stays Ready, and Fix it takes them).
@needs_sandbox
def test_every_failed_check_and_the_comments_on_lines_reach_the_card(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    _open(w, g)
    final = publish.journal(w.run_dir)[-1]["head_sha"]
    ok = {"status": "completed", "conclusion": "success"}
    g["fake"].check_runs[final] = [{"name": "ci / test", **ok}, {"name": "ci / lint", **ok}]
    # Ready, a comment on a line and one resolved: said, and it stays Ready.
    g["fake"].review_threads[1] = [_thread("T1", "Should this read config.toml?"),
                                   _thread("T2", "Done.", resolved=True)]
    watch = run_finish.poll(g["state"], w.run_id, now=time.time())
    assert watch["phase"] == "ready", watch
    p = _view(g, w.run_id)["finish"]["pr"]
    assert p["comments_count"] == 1 and p["comments"] == [
        {"who": "maria", "path": "app.py", "line": 2, "body": "Should this read config.toml?",
         "url": "https://github.test/acme/widgets/pull/1#discussion_T1"}], p
    # Changes asked for with no words: the card has the comment to quote.
    g["fake"].reviews[1] = [{"user": {"login": "maria"}, "state": "CHANGES_REQUESTED", "body": "",
                             "html_url": "https://github.test/acme/widgets/pull/1#review-3"}]
    g["fake"].review_threads[1].append(_thread("T3", "And a docstring, please.", line=1))
    watch = run_finish.poll(g["state"], w.run_id, now=time.time())
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "changes" and f["pr"]["changes"]["body"] == "", f
    assert f["pr"]["comments_count"] == 2 and f["pr"]["comments"][0]["body"].startswith("Should")
    # Two checks fail: both named, both counted.
    g["fake"].reviews[1], g["fake"].review_threads[1] = [], []
    g["fake"].check_runs[final] = [
        {"name": "ci / test", "status": "completed", "conclusion": "failure",
         "output": {"title": "2 tests failed"}},
        {"name": "ci / lint", "status": "completed", "conclusion": "failure",
         "output": {"title": "a line is too long in app.py"}}]
    run_finish.poll(g["state"], w.run_id, now=time.time())
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "failed" and f["pr"]["failed_count"] == 2, f
    assert [(c["name"], c["summary"]) for c in f["pr"]["failed_list"]] == [
        ("ci / test", "2 tests failed"), ("ci / lint", "a line is too long in app.py")]
    # Fix it from Ready with only a comment on a line: a round with that comment quoted.
    g["fake"].check_runs[final] = [{"name": "ci", **ok}]
    g["fake"].review_threads[1] = [_thread("T4", "Rename greet to hello?")]
    run_finish.poll(g["state"], w.run_id, now=time.time())
    assert _view(g, w.run_id)["finish"]["stage"] == "ready"
    code, out = run_finish.fix(g["state"], w.run_id)
    assert code == 202, out
    task = (host_runs._ui_dir(g["state"], out["run_id"]) / "workflow.json").read_text(encoding="utf-8")
    assert "Rename greet to hello?" in task
    started = json.loads((host_runs._ui_dir(g["state"], out["run_id"]) / "started.json").read_text(encoding="utf-8"))
    assert started["fixes"] == {"number": 1, "kind": "comments", "who": "maria", "n": 1}, started


@needs_sandbox
def test_merge_when_green_is_honoured_only_when_asked(tmp_path, monkeypatch):
    from harness.haskap_agents import ledger

    w, g = _waiting(tmp_path, monkeypatch, conversation=CID)
    _open(w, g)
    final = publish.journal(w.run_dir)[-1]["head_sha"]
    g["fake"].check_runs[final] = [{"name": "ci", "status": "completed",
                                    "conclusion": "success"}]
    # Asked for nothing: green stays green, unmerged.
    assert run_finish.poll(g["state"], w.run_id, now=time.time())["phase"] == "ready"
    assert not g["fake"].merges
    led = ledger.of(CID)
    assert led["pull_request"]["number"] == 1 and led["pull_request"]["state"] == "ready to merge"
    ledger.update(CID, {"kind": "standing", "text": "Merge it when it's green", "by": "person"})
    watch = run_finish.poll(g["state"], w.run_id, now=time.time())
    assert watch["phase"] == "merged" and watch["merged_by"] == "standing", watch
    (m,) = g["fake"].merges
    assert m["head"] == final
    f = _view(g, w.run_id)["finish"]
    assert f["stage"] == "merged" and f["pr"]["standing"] == "Merge it when it's green", f
    led = ledger.of(CID)
    assert led["pull_request"]["state"] == "merged"
    assert any("as you asked" in d["text"] for d in led["decisions"]), led["decisions"]


@needs_sandbox
def test_merge_when_green_waits_for_a_failing_check(tmp_path, monkeypatch):
    from harness.haskap_agents import ledger

    w, g = _waiting(tmp_path, monkeypatch, conversation=CID)
    ledger.update(CID, {"kind": "standing", "text": "merge it once the checks pass",
                        "by": "person"})
    _open(w, g)
    final = publish.journal(w.run_dir)[-1]["head_sha"]
    g["fake"].check_runs[final] = [{"name": "ci", "status": "completed",
                                    "conclusion": "failure"}]
    assert run_finish.poll(g["state"], w.run_id, now=time.time())["phase"] == "failed"
    g["fake"].check_runs[final] = [{"name": "ci", "status": "in_progress"}]
    assert run_finish.poll(g["state"], w.run_id, now=time.time())["phase"] == "pending"
    assert not g["fake"].merges


# ---------------------------------------------------------------- the other scenarios

def _flow(*ids):
    return [{"id": i, "type": t, "label": i, "entry": i, "model": ""} for i, t in ids]


def test_a_decision_before_a_step_is_go_on_and_the_last_one_is_the_finish():
    flow = _flow(("code", "entry"), ("ask", "person"), ("tests", "entry"), ("check", "check"),
                 ("approve", "person"))
    v = {"state": "waiting", "reason": "person", "flow": flow, "status": {"node": "ask"}}
    assert run_finish.decision_of(v) == {"kind": "step", "next": "tests"}
    v["status"] = {"node": "approve"}
    assert run_finish.decision_of(v) == {"kind": "finish"}
    assert run_finish.decision_of({**v, "state": "running"}) is None


def _folder(tmp_path, rows, wf=None):
    d = tmp_path / "run"
    (d / "host").mkdir(parents=True)
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (d / "host" / "workflow.json").write_text(json.dumps(wf or {"nodes": [], "edges": []}), encoding="utf-8")
    return d


def test_the_spending_limit_card_raises_to_what_finishing_should_cost(tmp_path):
    d = _folder(tmp_path, [{"event": "adapter_started", "state": "code"},
                           {"event": "host_step", "node": "code", "node_type": "entry",
                            "outcome": "completed"}])
    flow = _flow(("code", "entry"), ("tests", "entry"), ("approve", "person"))
    v = {"state": "paused", "reason": "budget", "max_usd": 5, "spent_usd": 5.0, "flow": flow,
         "status": {"node": "tests"},
         "estimate": {"before": {"steps": [{"node": "code", "usd": {"high": 4.0}},
                                           {"node": "tests", "usd": {"median": 1.2,
                                                                     "high": 1.5}}]}}}
    b = run_finish.budget_of(d, v)
    assert b == {"limit": 5.0, "spent": 5.0, "more": 1.5, "raise_to": 7}, b
    # No estimate: what each step cost so far.
    v["estimate"] = {}
    b = run_finish.budget_of(d, v)
    assert b["more"] == 5.0 and b["raise_to"] == 10, b
    assert run_finish.budget_of(d, {**v, "state": "running"}) is None


def test_a_plan_at_its_usage_limit_offers_its_reset_time_and_another_connection(tmp_path,
                                                                               monkeypatch):
    d = _folder(tmp_path, [])
    reset = time.time() + 3600
    limits = {"claude": {"limited": True, "reset_at": reset},
              "chatgpt": {"limited": False}}
    monkeypatch.setattr(run_finish, "_limit", lambda r: limits.get(r, {}))
    monkeypatch.setattr(run_finish, "_route_name",
                        lambda r: {"claude": "Claude Max", "chatgpt": "ChatGPT Plus"}[r])
    from harness.haskap_agents import hosting

    monkeypatch.setattr(hosting, "offered_refs",
                        lambda: ["claude/claude-opus-5-5", "chatgpt/gpt-6"])
    v = {"state": "interrupted", "model": "claude/claude-opus-5-5", "flow": [],
         "can": {"resume": True}}
    p = run_finish.plan_limit_of(d, v)
    assert p["route_name"] == "Claude Max" and p["reset_at"] == reset and p["resume"]
    assert p["other"] == {"ref": "chatgpt/gpt-6", "name": "ChatGPT Plus"}
    assert p["reset_words"]
    assert run_finish.plan_limit_of(d, {**v, "state": "ended", "outcome": "completed"}) is None
    limits["claude"] = {"limited": False}
    assert run_finish.plan_limit_of(d, v) is None


def test_a_step_sent_back_and_fixed_is_two_quiet_notes(tmp_path):
    wf = {"nodes": [], "edges": [{"from": "review", "to": "code", "when": ["revise"],
                                  "max": 2}]}
    d = _folder(tmp_path, [
        {"ts": "1", "event": "host_step", "node": "code", "node_type": "agent",
         "outcome": "completed", "next": "review"},
        {"ts": "2", "event": "host_step", "node": "review", "node_type": "agent",
         "outcome": "revise", "next": "code", "detail": "1 of 6 tests failed: test_empty"},
        {"ts": "3", "event": "host_step", "node": "code", "node_type": "agent",
         "outcome": "completed", "next": "review"},
        {"ts": "4", "event": "host_step", "node": "review", "node_type": "agent",
         "outcome": "accept", "next": "approve"}], wf)
    v = {"flow": _flow(("code", "agent"), ("review", "agent"))}
    v["flow"][0]["entry"] = "Claude Code"
    notes = run_finish.retries_of(d, v)
    assert [n["text"] for n in notes] == [
        "✗ 1 of 6 tests failed: test_empty · sent back to Claude Code (try 1 of 2)",
        "✓ Claude Code fixed it"], notes


def test_what_a_run_says_follows_its_record_as_it_grows(tmp_path):
    wf = {"nodes": [{"id": "approve", "type": "person"}],
          "edges": [{"from": "review", "to": "code", "when": ["revise"], "max": 2}]}
    d = _folder(tmp_path, [{"ts": "1", "event": "host_step", "node": "code", "node_type": "agent",
                            "outcome": "completed", "next": "review"}], wf)
    record = d / "audit.jsonl"
    v = {"state": "ended", "outcome": "external_blocker",
         "flow": _flow(("code", "agent"), ("review", "agent"), ("approve", "person"))}
    assert run_finish.retries_of(d, v) == [] and run_finish._last_decision(d) == ""

    def add(text: str) -> None:
        with record.open("a", encoding="utf-8") as f:
            f.write(text)

    line = json.dumps({"ts": "2", "event": "host_step", "node": "review", "node_type": "agent",
                       "outcome": "revise", "next": "code", "detail": "no test for an empty name"})
    add(line[:40])          # (Being written: not a record yet.)
    assert run_finish.retries_of(d, v) == []
    add(line[40:] + "\n")
    assert [n["text"] for n in run_finish.retries_of(d, v)] == [
        "✗ no test for an empty name · sent back to code (try 1 of 2)"]
    add(json.dumps({"ts": "3", "event": "host_step", "node": "code", "node_type": "agent",
                    "outcome": "failed", "detail": "make: libxml2 headers missing"}) + "\n")
    assert run_finish.failure_of(d, v)["node"] == "code"
    add(json.dumps({"ts": "4", "event": "host_step", "node": "approve", "node_type": "person",
                    "outcome": "reject"}) + "\n")
    assert run_finish._last_decision(d) == "reject" and run_finish.failure_of(d, v) is None
    # A record that cannot be read says nothing of its run.
    record.write_text("not a record\n", encoding="utf-8")
    assert run_finish.retries_of(d, v) == [] and run_finish._last_decision(d) == ""


def test_a_failed_step_is_said_plainly(tmp_path):
    d = _folder(tmp_path, [{"event": "host_step", "node": "build", "node_type": "entry",
                            "outcome": "failed", "detail": "make: libxml2 headers missing"}])
    v = {"state": "ended", "outcome": "external_blocker", "flow": _flow(("build", "entry")),
         "needs_you": {"why": ["step build failed: the build needs libxml2's headers"]}}
    f = run_finish.failure_of(d, v)
    assert f["title"] == "Build failed" and f["node"] == "build", f
    assert f["reason"] == "The build needs libxml2's headers.", f
    rejected = _folder(tmp_path / "r", [{"event": "host_step", "node": "approve",
                                         "node_type": "person", "outcome": "reject"}])
    assert run_finish.failure_of(rejected, v) is None


def test_a_note_replaces_the_one_before_it():
    wf = {"nodes": [{"id": "check-1", "type": "entry", "check": {}, "task": "scan"},
                    {"id": "code", "type": "agent", "task": "Write it."}]}
    once = run_finish.with_note(wf, "Fix the lint.")
    twice = run_finish.with_note(once, "Fix the test.")
    task = next(n for n in twice["nodes"] if n["id"] == "code")["task"]
    assert task == "Write it." + run_finish.NOTE_MARK + "Fix the test."
    assert wf["nodes"][1]["task"] == "Write it."


def test_the_finish_settings_route_and_the_merge_cue():
    from harness.haskap_agents import standing

    assert run_finish.settings() == {"open_pr": True}
    assert standing.detect("Merge it when it's green.") == ["Merge it when it's green."]
    assert run_finish.MERGE_GREEN.search("merge it once the checks pass")
    assert not run_finish.MERGE_GREEN.search("always run the tests")
    assert Path(run_finish.__file__).name == "run_finish.py"


def test_a_non_free_tools_licence_asks_confirm_or_the_free_alternative():
    from harness.haskap_agents import planner

    q, why = planner.licence_question("codeql")
    assert why == "", why
    labels = [o["label"] for o in q["options"]]
    assert labels[0] == "Yes, use CodeQL" and q["options"][0]["value"] == "allowed", labels
    alt = q["options"][-1]
    assert alt["value"].startswith("use:") and alt["label"].endswith(" instead"), alt


@needs_sandbox
def test_the_watch_goes_on_when_the_server_starts_again(tmp_path, monkeypatch):
    w, g = _waiting(tmp_path, monkeypatch)
    _open(w, g)
    monkeypatch.setattr(run_finish, "_WATCHED", {})
    run_finish.watch_all(g["state"])
    assert list(run_finish._WATCHED) == [w.run_id]
    # Merged: nothing left to watch, even after a restart.
    publish._append(w.run_dir, {"event": "merged", "number": 1})
    watch = publish.watched(w.run_dir)
    graph.write_json(w.run_dir / "host" / publish.PUBLISH / publish.WATCH, {**watch, "phase": "merged"})
    monkeypatch.setattr(run_finish, "_WATCHED", {})
    run_finish.watch_all(g["state"])
    assert run_finish._WATCHED == {}


@needs_sandbox
def test_an_approval_given_anywhere_opens_the_pull_request(tmp_path, monkeypatch):
    # (By voice, or the run page's decision: the same as Approve on the card.)
    w, g = _waiting(tmp_path, monkeypatch)
    assert host_runs.decide(g["state"], w.run_id, {"decision": "approve"})[0] == 202
    run_finish.advance(g["state"], w.run_id)
    (pr,) = g["fake"].pulls
    assert not pr["draft"]


# A watcher that an earlier test left running reads nothing of a test that turned the watcher off.
def test_a_watcher_left_running_ends_once_it_is_off(monkeypatch):
    read = []
    monkeypatch.setattr(run_finish, "TICK", 0.02)
    monkeypatch.setattr(run_finish, "_WATCHED", {"host-left": None})
    monkeypatch.setattr(run_finish, "advance", lambda _state, rid: read.append(rid) or True)
    monkeypatch.setattr(run_finish, "AUTO", False)
    left = threading.Thread(target=run_finish._loop, daemon=True)
    monkeypatch.setattr(run_finish, "_THREAD", [left])
    left.start()
    left.join(5)
    assert not left.is_alive() and read == [] and run_finish._THREAD == []
