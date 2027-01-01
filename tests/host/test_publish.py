# tests/host/test_publish.py
# Purpose: Checks publishing a host run's approved change to GitHub (harness.host.publish)
#   against the local GitHub stand-in (tests/support/github_world.FakeGitHub over a bare
#   repository; nothing reaches a real remote): the approved branch is pushed as a final
#   commit by the connected account, holding exactly the checked tree on the run's base; the
#   pull request's description says what was asked, which entries did the work with their
#   pinned versions and credit, what Haskap's checks found and the cost, with no @mention
#   left live; it is marked ready and merged only when every precondition holds; a branch
#   holding other work is never overwritten, a moved base needs the person's acceptance of
#   exactly that head, a repeated request does nothing twice, a project with no GitHub
#   origin publishes nothing, and an automatic approval mode never publishes (a GitHub
#   project's change is left for the person to approve).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import registry
from harness.github.client import GitHubClient
from harness.github.publishing import PublishRefused
from harness.host import apply, publish
from harness.record import events
from tests.host.host_world import CATALOG, FIXED, World
from tests.host.test_host_checks import SETTINGS, _fix, _wf
from tests.host.test_host_jail import _bwrap_works
from tests.support.github_world import FULL, TOKEN, FakeGitHub

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="the sandbox the tests run in cannot start here")

ACCOUNT = "Octo <4242+octo@users.noreply.github.com>"


def _git(repo, *args, check=True) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=check, capture_output=True,
                          text=True).stdout.strip()


# A catalog whose host agent has its pinned upstream (the stand-in's has none).
def _with_credit(monkeypatch):
    m = CATALOG["claude-code"].manifest
    pinned = SimpleNamespace(id="claude-code", manifest=SimpleNamespace(
        **vars(m), upstream=SimpleNamespace(repo="https://github.com/anthropics/claude-code",
                                            licence="Proprietary", tag="2.1.296", commit="")))
    monkeypatch.setattr(registry, "get", lambda eid, base=None: pinned
                        if eid == "claude-code" else CATALOG.get(eid))


# A host run whose approved change is on the branch haskap/host-test of a repository cloned
# from the stand-in GitHub (origin <git base>/acme/widgets.git), or with origin=None, of one
# with no origin.
# Returns: (World, {"bare", "git_base", "fake", "client"}).
def _world(tmp_path, monkeypatch, origin=True):
    w = World(tmp_path, monkeypatch, git=True)
    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    git_base = f"file://{gh}"
    if origin:
        _git(w.repo, "remote", "add", "origin", f"{git_base}/{FULL}.git")
        _git(w.repo, "push", "-q", "origin", "main")
    _with_credit(monkeypatch)
    w.script = {"claude-code": _fix}
    w.host(_wf(), **SETTINGS).start()
    status = w.host(_wf(), **SETTINGS).resume({"decision": "approve"})
    assert status["outcome"] == "completed" and status["applied"]["ok"], status
    fake = FakeGitHub(bare)
    client = GitHubClient(TOKEN, api="https://api.test", transport=fake)
    return w, {"bare": bare, "git_base": git_base, "fake": fake, "client": client}


def _act(w, g, action, **kw):
    v = publish.view(w.run_dir, git_base=g["git_base"])
    req = {"action": action, "confirm": True, "commit": v["commit"], **kw}
    if action == "open_pr":
        req.setdefault("title", v["draft"]["title"])
        req.setdefault("body", v["draft"]["body"])
    return publish.act(w.run_dir, req, client=g["client"], token=TOKEN,
                       git_base=g["git_base"])


def test_an_approved_change_is_pushed_opened_marked_ready_and_merged(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    v = publish.view(w.run_dir, git_base=g["git_base"])
    assert v["github"] and v["repo"] == FULL and not v["why"], v
    assert v["can"] == {"push": True, "open_pr": True, "mark_ready": False, "merge": False}
    applied = v["commit"]
    tree = _git(w.repo, "rev-parse", f"{applied}^{{tree}}")

    out = _act(w, g, "push")
    final = out["record"]["final_commit"]
    bare = g["bare"]
    # The final commit: the checked tree, on the run's base, by the connected account.
    assert _git(bare, "rev-parse", "refs/heads/haskap/host-test") == final
    assert _git(bare, "rev-parse", f"{final}^{{tree}}") == tree
    assert _git(bare, "rev-parse", f"{final}^") == w.base
    assert _git(bare, "log", "-1", "--format=%an <%ae>|%cn <%ce>", final) \
        == f"{ACCOUNT}|{ACCOUNT}"
    assert _git(bare, "show", f"{final}:app.py") + "\n" == FIXED
    # The person's repository is not touched by publishing.
    assert _git(w.repo, "rev-parse", "haskap/host-test") == applied

    out = _act(w, g, "open_pr", draft=True)
    (pr,) = g["fake"].pulls
    assert pr["draft"] and pr["head"]["ref"] == "haskap/host-test" and pr["base"]["ref"] == "main"
    body = pr["body"]
    for words in ("## What was asked", "Make greet() return 'hello, world'.",
                  "## Who did the work", "[Claude-Code](https://github.com/anthropics/claude-code)",
                  "2.1.296", "Proprietary", "run unmodified",
                  "## What Haskap's checks found", "Passed: required_check:tests",
                  "security reviewer", "## Cost", "Spent $"):
        assert words in body, (words, body)
    v = publish.view(w.run_dir, git_base=g["git_base"])
    assert v["pr"]["number"] == 1 and v["pr"]["draft"] and v["can"]["mark_ready"]
    assert not v["can"]["merge"]

    # A draft is not merged.
    with pytest.raises(PublishRefused) as no:
        _act(w, g, "merge", method="squash")
    assert no.value.kind == "pr_draft"
    _act(w, g, "mark_ready")
    assert g["fake"].marked_ready == [1]
    # A failing check on GitHub is not merged past.
    g["fake"].check_runs[final] = [{"name": "ci", "status": "completed",
                                    "conclusion": "failure"}]
    with pytest.raises(PublishRefused) as no:
        _act(w, g, "merge", method="squash")
    assert no.value.kind == "checks_incomplete"
    g["fake"].check_runs[final] = [{"name": "ci", "status": "completed",
                                    "conclusion": "success"}]
    out = _act(w, g, "merge", method="squash")
    (merge,) = g["fake"].merges
    assert merge["method"] == "squash" and merge["head"] == final
    assert out["view"]["merged"]["number"] == 1
    assert not any(out["view"]["can"].values())
    published = [e for e in w.events() if isinstance(e, events.HostPublished)]
    assert [e.action for e in published] == ["push", "open_pr", "mark_ready", "merge"]
    # The branch is kept unless the person asks for it to go.
    assert _git(bare, "rev-parse", "refs/heads/haskap/host-test") == final


def test_a_repeated_request_does_nothing_twice_and_an_open_pr_is_adopted(tmp_path,
                                                                        monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    first = _act(w, g, "open_pr", request_id="r-1")
    again = _act(w, g, "open_pr", request_id="r-1")
    assert again["repeated"] and again["record"]["number"] == first["record"]["number"]
    assert len(g["fake"].pulls) == 1
    pushes = [c for c in g["fake"].calls if c[0] == "POST" and c[1].endswith("/pulls")]
    assert len(pushes) == 1
    # A new request after a lost answer adopts the open pull request, never a second one.
    third = _act(w, g, "open_pr", request_id="r-2")
    assert third["record"]["adopted"] and len(g["fake"].pulls) == 1


def test_a_branch_holding_other_work_is_never_overwritten(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    bare = g["bare"]
    other = _git(bare, "commit-tree", f"{w.base}^{{tree}}", "-p", w.base, "-m", "theirs")
    _git(bare, "update-ref", "refs/heads/haskap/host-test", other)
    with pytest.raises(PublishRefused) as no:
        _act(w, g, "push")
    assert no.value.kind == "branch_taken"
    assert _git(bare, "rev-parse", "refs/heads/haskap/host-test") == other
    # Another branch name works.
    out = _act(w, g, "push", branch="haskap/greet-fix")
    assert _git(bare, "rev-parse", "refs/heads/haskap/greet-fix") == out["record"]["final_commit"]
    fail = [r for r in publish.journal(w.run_dir) if r.get("event") == "failed"]
    assert fail and fail[0]["kind"] == "branch_taken"


def test_a_moved_base_waits_for_the_person_to_accept_exactly_that_head(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    bare = g["bare"]
    moved = _git(bare, "commit-tree", f"{w.base}^{{tree}}", "-p", w.base, "-m", "later")
    _git(bare, "update-ref", "refs/heads/main", moved)
    with pytest.raises(PublishRefused) as no:
        _act(w, g, "push")
    assert no.value.kind == "stale_base"
    assert not _git(bare, "rev-parse", "--verify", "--quiet", "refs/heads/haskap/host-test",
                    check=False)
    with pytest.raises(PublishRefused):
        _act(w, g, "push", accept_stale_base="0" * 40)
    out = _act(w, g, "push", accept_stale_base=moved)
    assert out["record"]["base_fresh"] is False and out["record"]["base_head"] == moved


def test_only_the_approved_commit_and_a_confirmed_step_publish(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    v = publish.view(w.run_dir, git_base=g["git_base"])
    with pytest.raises(PublishRefused) as no:
        publish.act(w.run_dir, {"action": "push", "commit": v["commit"]}, client=g["client"],
                    token=TOKEN, git_base=g["git_base"])
    assert no.value.kind == "input"
    with pytest.raises(PublishRefused) as no:
        _act(w, g, "push", commit="f" * 40)
    assert no.value.kind == "candidate_changed"
    # The approved branch moved in the person's repository: nothing is published.
    _git(w.repo, "update-ref", "refs/heads/haskap/host-test", w.base)
    assert "no longer at the approved commit" in publish.view(w.run_dir,
                                                              git_base=g["git_base"])["why"]
    with pytest.raises(PublishRefused) as no:
        _act(w, g, "push", commit=v["commit"])
    assert no.value.kind == "not_publishable"
    assert not g["fake"].pulls and not _git(g["bare"], "for-each-ref", "refs/heads/haskap")


def test_a_project_with_no_github_origin_publishes_nothing(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch, origin=False)
    v = publish.view(w.run_dir, git_base=g["git_base"])
    assert not v["github"] and "no GitHub origin" in v["why"]
    assert not any(v["can"].values())
    with pytest.raises(PublishRefused):
        _act(w, g, "push")
    assert not g["fake"].calls


def test_the_description_leaves_no_mention_or_reference_live(tmp_path, monkeypatch):
    w, _g = _world(tmp_path, monkeypatch)
    (w.run_dir / "host" / "run.json").write_text(
        '{"goal": "Ping @octocat and close #12 with ```fences```", "max_usd": 2}', encoding="utf-8")
    d = publish.draft(w.run_dir)
    assert "@octocat" not in d["body"] and "@\u200boctocat" in d["body"]
    assert "````text\n" in d["body"]          # a fence longer than the task's own
    assert "@octocat" not in d["title"] and "of a $2.00 spending limit" in d["body"]


# A key that stood in what was asked, in a step's own text or in the message Haskap writes is in none of what others read.
def test_no_secret_is_in_a_pull_request_or_a_commits_message(tmp_path, monkeypatch):
    from harness.host import change_message

    w, _g = _world(tmp_path, monkeypatch)
    token = "ghp_" + "aB3d" * 9
    (w.run_dir / "host" / "run.json").write_text(json.dumps(
        {"goal": f"Use {token} in the upload\nand https://ray:{'hunter2' * 2}@example.org", "max_usd": 2}), encoding="utf-8")
    d = publish.draft(w.run_dir)
    assert d["title"].startswith("Use [redacted") and "in the upload" in d["body"]
    assert "aB3d" not in json.dumps(d) and "hunter2" not in json.dumps(d)
    own = w.run_dir / "host" / "nodes" / "ship-1" / "outputs" / publish.PR_TEXT
    own.parent.mkdir(parents=True)
    own.write_text(f"# Upload with {token}\n\nIt says {token}.\n")
    looked, real = [], publish.redaction.known_secrets
    monkeypatch.setattr(publish.redaction, "known_secrets", lambda *a: looked.append(1) or real(*a))
    d = publish.draft(w.run_dir)
    # (The places that keep a secret are read once for all of it.)
    assert len(looked) == 1
    assert d["title"].startswith("Upload with [redacted") and "aB3d" not in json.dumps(d)
    assert "aB3d" not in change_message.text({"subject": f"Use {token}", "body": token})
    # (A step's own commit keeps its words: the check of the commits stops the change for a key there, harness.host.commits.)
    assert token in change_message.own_words(f"Use {token}", [], "")


def test_a_steps_own_pull_request_text_is_the_title_and_opens_the_body(tmp_path, monkeypatch):
    w, _g = _world(tmp_path, monkeypatch)
    plain = publish.draft(w.run_dir)
    assert publish.run_pr_text(w.run_dir) is None
    nodes = w.run_dir / "host" / "nodes"
    older = nodes / "build-1" / "outputs" / publish.PR_TEXT
    older.parent.mkdir(parents=True)
    older.write_text("# An older draft\n\nNot this one.\n")
    newer = nodes / "ship-1" / "outputs" / publish.PR_TEXT
    newer.parent.mkdir(parents=True)
    newer.write_text("Notes before it\n## Add  rate limits to the API\n\nWhy: @octocat asked.\n"
                     "- 42 tests\n")
    os.utime(older, (1, 1))
    assert publish.run_pr_text(w.run_dir) == (
        "Add rate limits to the API", "Notes before it\n\nWhy: @octocat asked.\n- 42 tests")
    d = publish.draft(w.run_dir)
    assert d["title"] == "Add rate limits to the API"
    assert d["body"].startswith("Notes before it") and "@\u200boctocat" in d["body"]
    # Haskap's record of the run follows it: who did the work, its checks, its cost.
    assert "## Who did the work" in d["body"] and "## Cost" in d["body"]
    assert "## What was asked" not in d["body"]
    assert d["commit_message"] == plain["commit_message"]
    # A link where the file should be is not followed; a file with no title is not used.
    newer.unlink()
    newer.symlink_to(older)
    os.utime(older, (1, 1))
    assert publish.run_pr_text(w.run_dir) == ("An older draft", "Not this one.")
    older.write_text("\n\n")
    assert publish.run_pr_text(w.run_dir) is None


@pytest.mark.parametrize("mode", ["auto_checks", "full_auto"])
def test_an_automatic_approval_mode_never_approves_a_github_projects_change(
        tmp_path, monkeypatch, mode):
    from harness.runtime import approval_settings

    monkeypatch.setattr(approval_settings, "mode_at", lambda t: mode)
    monkeypatch.setattr(apply, "risk_of", lambda run: ("R0", []))
    w = World(tmp_path, monkeypatch, git=True)
    _git(w.repo, "remote", "add", "origin", f"https://github.com/{FULL}.git")
    w.script = {"claude-code": _fix}
    status = w.host(_wf(), **SETTINGS).start()
    assert status["status"] == "waiting", status
    decided = status["approval_mode"]
    assert decided["decision"] == "asked" and "publishes to GitHub" in decided["why"]
    assert not (w.run_dir / "host" / "applied.json").exists()
    assert not (w.run_dir / "host" / "publish").exists()
    (e,) = [e for e in w.events() if isinstance(e, events.ApprovalModeApplied)]
    assert e.decision == "asked"


def test_harness_host_publish_status_says_what_can_be_done(tmp_path, monkeypatch, capsys):
    import json

    from harness.github import auth
    from harness.host import cli

    w, _g = _world(tmp_path, monkeypatch, origin=False)
    monkeypatch.setattr(auth, "load_token", lambda: (None, "none"))
    parser = __import__("argparse").ArgumentParser()
    cli.add_parser(parser.add_subparsers(dest="cmd"))
    args = parser.parse_args(["host", "publish", w.run_id, "status", "--runs-root", str(w.root)])
    assert cli.cmd_host(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["github"] is False and "no GitHub origin" in out["why"]
    args = parser.parse_args(["host", "publish", w.run_id, "push", "--runs-root", str(w.root)])
    assert cli.cmd_host(args) == 3
    assert "GitHub is not connected" in capsys.readouterr().err


# The run page asks where publishing stands every few seconds.
def test_git_is_asked_again_only_once_something_changed_and_the_answer_is_never_old(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    from harness.runtime import host_git, run_control, run_keys

    asked = []
    for name in ("run", "run_confined"):
        real = getattr(host_git, name)
        monkeypatch.setattr(host_git, name, lambda *a, _real=real, **kw: (asked.append(a), _real(*a, **kw))[1])
    monkeypatch.setattr(publish, "SETTLED_NS", -(10**18))        # (As if all was written a while ago.)

    # Returns: The view, checked against one read anew, and how often Git was started for it.
    def view():
        asked.clear()
        got = publish.view(w.run_dir, git_base=g["git_base"])
        n = len(asked)
        assert got == publish._view(w.run_dir, publish.facts(w.run_dir), g["git_base"])
        return got, n

    first, n = view()
    assert n and view() == (first, 0) and view() == (first, 0)
    first["draft"]["title"] = "written over"                     # (What is given is the caller's own.)
    host, branch = w.run_dir / "host", f"refs/heads/{first['branch']}"

    def rewrite(name, **more):
        (host / name).write_text(json.dumps({**(publish._read(host / name) or {}), **more}))

    changes = {
        "a step done": lambda: publish._append(w.run_dir, {"event": "pushed", "branch": "b", "final_commit": "1" * 40}),
        "the task": lambda: rewrite("run.json", goal="Another task."),
        "the cost": lambda: rewrite("ledger.json", usd=1.5),
        "a request": lambda: (w.run_dir / "proxy.jsonl").open("a").write('{"status": 200, "model": "x/y"}\n'),
        "the text of a step": lambda: (_made(host / "nodes" / "late-1" / "outputs") / publish.PR_TEXT).write_text("# Late\n"),
        "the branch moved": lambda: _git(w.repo, "update-ref", branch, w.base),
        "and back, packed": lambda: (_git(w.repo, "update-ref", branch, first["commit"]),
                                     _git(w.repo, "pack-refs", "--all")),
        "the branch gone": lambda: _git(w.repo, "update-ref", "-d", branch),
        "the origin": lambda: _git(w.repo, "remote", "set-url", "origin", "https://github.com/o/other.git"),
        "no origin": lambda: _git(w.repo, "remote", "remove", "origin"),
        "a key for runs": lambda: monkeypatch.setattr(run_keys, "by_value", lambda: {"hello, world": "K"}),
        "it runs again": lambda: (monkeypatch.setattr(run_control, "pid_alive", lambda pid: True),
                                  (host / "live.json").write_text('{"pid": 5}')),
        "and stops": lambda: monkeypatch.setattr(run_control, "pid_alive", lambda pid: False),
        "the checked commit": lambda: _git(Path(publish._read(host / "candidate.json")["frozen"]), "update-ref",
                                           "refs/frozen/candidate", w.base),
        "the project gone": lambda: w.repo.rename(w.repo.with_name("away"))}
    for what, change in changes.items():
        change()
        _got, n = view()
        assert n or what == "it runs again", what
        assert view()[1] == 0, what
    # A repository whose branch stands on more than Haskap looks at is asked each time.
    w.repo.with_name("away").rename(w.repo)
    _git(w.repo, "config", "include.path", "more")
    assert view()[1] and view()[1]


def _made(d: Path) -> Path:
    d.mkdir(parents=True)
    return d


# Two writes within a tick of the disk's clock look the same: an answer is kept only once all is written a while ago.
def test_what_was_just_written_is_not_taken_for_settled(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    publish._append(w.run_dir, {"event": "requested"})
    publish.view(w.run_dir, git_base=g["git_base"])
    assert not [k for k in publish._VIEWS if k[0] == str(w.run_dir)]
