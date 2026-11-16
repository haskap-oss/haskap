# tests/github/test_github_publish.py
# Purpose: Checks the draft pull request path end to end against real git: approving (an open_pr
#   authorization carried out by the Git stages) pushes a final commit of exactly the reviewed
#   tree and opens one draft pull request, and every unsafe case is refused with nothing pushed.
# Used by: pytest (scripts/run_tests.py collects it); tests/security/test_host_boundary.py
#   imports from it.
# A bare repository stands in for GitHub's git side and a fake REST transport for its API,
#   answering from the bare repository's actual refs, so "the branch was pushed" and "the
#   base is on main" are git facts. The candidate is made the way a build makes one (a
#   worktree in a working copy, capture_diff, commit_all), so the diff digest the run
#   records and the one publishing recomputes come from the real code. The risks covered:
#   approving one diff and pushing another, approving past a failed check, a pull request
#   whose base carries unreviewed commits, a second click opening a second pull request or
#   overwriting a branch, the token reaching an argv, an error or the record, and a
#   repository that refuses draft pull requests.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.github import publish as pub
from harness.github.auth import git_auth_env, redact, save_token, token_path
from harness.github.client import GitHubClient, GitHubError
from harness.github.clones import ensure_clone
from harness.github.record import publication_state, read_publication
from harness.github.remote import git_url, parse, repo_of
from harness.record import events
from harness.runtime.git_ops import commit_all, create_worktree
from tests.support import audit_fixture as af
from tests.support.github_world import (
    FULL,
    TOKEN,
    FakeGitHub,
    _ident,
    _publish,
    git,
    reviewed,
)
from tests.support.probes import capture_diff

# The publication events that say what happened (not the authorization or its steps).
OUTCOMES = ("approved", "pushed", "pr_opened", "failed")


# Returns: the names of the world run's publication records that are OUTCOMES, in order.
def _events(w):
    return [r["event"] for r in read_publication(w["run_dir"].name) if r["event"] in OUTCOMES]


# Asserts that refs/heads/<branch> in the stand-in is a final commit of the world candidate's
#   tree whose only parent is the run's base, and returns it.
def _final_on(w, branch="haskap/run-1"):
    head = git(w["bare"], "rev-parse", f"refs/heads/{branch}")
    assert git(w["bare"], "rev-parse", f"{head}^{{tree}}") == git(
        w["copy"], "rev-parse", f"{w['tip']}^{{tree}}")
    assert git(w["bare"], "rev-list", "--parents", "-n", "1", head).split()[1:] == [w["base_sha"]]
    return head


# --------------------------------------------------------------------------
# The path that should work
# --------------------------------------------------------------------------

# Checks that the diff publish recomputes in the copy (git diff base tip) matches the one
#   the build recorded in its worktree (git diff --cached base), with the candidate's files
#   and patch.
def test_the_diff_the_run_recorded_is_the_diff_publish_recomputes(world):
    c = pub.candidate_of(world["run_dir"], world["where"])
    d = pub.candidate_diff(c)
    assert d["matches_run"] is True
    assert d["tip"] == world["tip"]
    assert [f["path"] for f in d["files"]] == ["src/app.py"]
    assert "-    return sum(xs) + 1" in d["patch"]


# Checks that approving pushes a final commit of the candidate's tree on the run's base to
#   haskap/run-1, opens one draft pull request to main with exactly the approved title and
#   body, and records approved (by the connected account), pushed and pr_opened.
def test_approving_pushes_the_candidate_and_opens_one_draft_pr(world):
    state = _publish(world)
    assert state["state"] == "published" and state["pr_number"] == 1
    final = _final_on(world)
    [pr] = world["fake"].pulls
    assert pr["draft"] is True and pr["base"]["ref"] == "main"
    assert pr["head"]["ref"] == "haskap/run-1" and pr["head"]["sha"] == final
    assert (pr["title"], pr["body"]) == ("total() adds one", "Summary")
    assert _events(world) == ["approved", "pushed", "pr_opened"]
    [approved] = [r for r in read_publication("run-1") if r["event"] == "approved"]
    assert approved["approver"] == "octo" and approved["candidate_commit"] == world["tip"]


# Checks that approving the same decision again is the same authorization, already done: no
#   second authorization, commit, push or pull request, and nothing more is sent to GitHub.
def test_a_second_approval_reuses_the_branch_and_the_pr(world):
    _publish(world)
    sent = [c for c in world["fake"].calls if c[0] != "GET"]
    state = _publish(world)
    assert state["state"] == "published" and len(world["fake"].pulls) == 1
    assert [c for c in world["fake"].calls if c[0] != "GET"] == sent
    assert _events(world) == ["approved", "pushed", "pr_opened"]
    assert len([r for r in read_publication("run-1") if r["event"] == "authorized"]) == 1


# Checks through a git wrapper first on PATH that no git call receives the token in its
#   arguments, that the push gets it only base64-encoded in an extra header scoped to
#   github.com, and that the publication record holds neither form.
def test_the_token_never_reaches_an_argv_the_record_or_an_error(world, monkeypatch, tmp_path):
    import shutil

    from harness.github.record import PUBLICATION, record_dir

    log = tmp_path / "git-calls.jsonl"
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "git").write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps([sys.argv[1:], dict(os.environ)]) + '\\n')\n"
        f"os.execv({shutil.which('git')!r}, ['git', *sys.argv[1:]])\n")
    (shim / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}:{__import__('os').environ['PATH']}")
    _publish(world)
    seen = [json.loads(x) for x in log.read_text().splitlines()]
    pushes = [(argv, env) for argv, env in seen if "push" in argv]
    assert pushes, "the push went through the harness's git"
    for argv, _env in seen:
        assert not any(TOKEN in part for part in argv), argv
    argv, env = pushes[0]
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert TOKEN not in env["GIT_CONFIG_VALUE_0"], "base64 in a header, not the raw token"
    record = (record_dir("run-1") / PUBLICATION).read_text()
    assert TOKEN not in record
    assert git_auth_env(TOKEN)["GIT_CONFIG_VALUE_0"].split()[-1] not in record


# --------------------------------------------------------------------------
# Refusals: nothing is pushed
# --------------------------------------------------------------------------

# Asserts that publishing the world run with kw is refused with kind and a recovery, that
#   nothing was approved or pushed (a refusal when authorizing records nothing; one when it is
#   carried out records a failure that pushed nothing), and that no branch or pull request
#   exists.
# Returns: the PublishRefused exception.
def _refused(w, kind, **kw):
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(w, **kw)
    assert exc.value.kind == kind, (exc.value.kind, str(exc.value))
    assert exc.value.recovery
    assert [e for e in _events(w) if e != "failed"] == []
    for r in read_publication(w["run_dir"].name):
        if r["event"] == "failed":
            assert r["pushed_nothing"] is True and r["kind"] == kind
    assert git(w["bare"], "rev-parse", "--verify", "--quiet", "refs/heads/haskap/run-1",
               check=False) == ""
    assert w["fake"].pulls == []
    return exc.value


# Checks that approving a tip other than the candidate's head, or none, is refused as
#   candidate_changed.
def test_approving_a_commit_other_than_the_head_is_refused(world):
    _refused(world, "candidate_changed", tip="0" * 40)
    _refused(world, "candidate_changed", tip="")


# Checks that a candidate branch that moved after review (the working copy is reused by
#   later runs) is refused as tree_mismatch: the record names the commit the review examined.
def test_a_candidate_changed_after_review_is_refused(world):
    wt = world["wt"]
    (wt.path / "src" / "app.py").write_text("def total(xs):\n    return 0\n")
    git(wt.path, "commit", "-qam", "tampered")
    new_tip = git(world["copy"], "rev-parse", wt.branch)
    _refused(world, "tree_mismatch", tip=new_tip)


# Checks that a run whose gate failed a check other than human approval is refused as
#   not_approvable, naming the check.
def test_approval_cannot_override_a_failed_check(world):
    run_dir = world["tmp"] / "runs" / "run-2"
    af.write(run_dir, af.run_start(),
             events.WorkingCopy(path=str(world["copy"]), origin=str(world["clone"]),
                                base_sha=world["base_sha"], reused=False),
             af.build(branch=world["wt"].branch),
             events.Gate(ticket_id="T-1", round=1, branch=world["wt"].branch, passed=False,
                         failures=["human_approval", "secrets_scan"], findings=[]),
             af.outcome("awaiting_approval"), af.run_end())
    with pytest.raises(pub.PublishRefused) as exc:
        _publish({**world, "run_dir": run_dir})
    assert exc.value.kind == "not_approvable" and "secrets_scan" in str(exc.value)


# Checks that escalated or interrupted runs have no approvable candidate.
@pytest.mark.parametrize("status", ["escalated_gate", "escalated_round_cap", "interrupted"])
def test_only_a_run_every_check_accepted_can_be_approved(world, status):
    run_dir = world["tmp"] / "runs" / f"run-{status}"
    af.finished(run_dir, status)
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(run_dir, world["where"])
    assert exc.value.kind == "not_approvable"


# Checks that a candidate built on a local commit GitHub does not have is refused as
#   base_missing.
def test_a_base_github_does_not_have_is_refused(world):
    clone, copy = world["clone"], world["copy"]
    _ident(clone)
    (clone / "local.txt").write_text("x")
    git(clone, "add", "-A"); git(clone, "commit", "-qm", "local only")
    local_base = git(clone, "rev-parse", "HEAD")
    git(copy, "fetch", "-q", "origin")
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                         branch="harness/run-3/def0123456", base_ref=local_base)
    _ident(wt.path)
    (wt.path / "src" / "app.py").write_text("def total(xs):\n    return sum(xs)\n")
    diff = capture_diff(worktree=wt)
    commit_all(worktree=wt, message="c")
    run_dir = world["tmp"] / "runs" / "run-3"
    af.write(run_dir, af.run_start(),
             events.WorkingCopy(path=str(copy), origin=str(clone), base_sha=local_base, reused=True),
             af.build(branch=wt.branch, diff_sha256=diff.sha256),
             reviewed(copy, git(copy, "rev-parse", wt.branch)),
             events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                         failures=["human_approval"], findings=[]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(run_dir)
    with pytest.raises(pub.PublishRefused) as exc:
        _publish({**world, "run_dir": run_dir}, tip=git(copy, "rev-parse", wt.branch))
    assert exc.value.kind == "base_missing"


# Checks that a candidate built on a commit GitHub has only on another branch is refused as
#   base_elsewhere and nothing is pushed.
def test_a_base_on_github_but_not_on_the_default_branch_is_refused(world):
    clone, copy, seed = world["clone"], world["copy"], world["tmp"] / "seed"
    git(seed, "checkout", "-qb", "feature")
    (seed / "feature.txt").write_text("elsewhere")
    git(seed, "add", "-A"); git(seed, "commit", "-qm", "feature work")
    git(seed, "push", "-q", "origin", "feature")
    side = git(seed, "rev-parse", "HEAD")
    git(clone, "fetch", "-q", "origin", "feature")
    git(copy, "fetch", "-q", "origin")
    git(copy, "fetch", "-q", str(clone), "refs/remotes/origin/feature:refs/remotes/side")
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                         branch="harness/run-4/abc4567890", base_ref=side)
    _ident(wt.path)
    (wt.path / "src" / "app.py").write_text("def total(xs):\n    return sum(xs)\n")
    diff = capture_diff(worktree=wt)
    commit_all(worktree=wt, message="c")
    run_dir = world["tmp"] / "runs" / "run-4"
    af.write(run_dir, af.run_start(),
             events.WorkingCopy(path=str(copy), origin=str(clone), base_sha=side, reused=True),
             af.build(branch=wt.branch, diff_sha256=diff.sha256),
             reviewed(copy, git(copy, "rev-parse", wt.branch)),
             events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                         failures=["human_approval"], findings=[]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(run_dir)
    with pytest.raises(pub.PublishRefused) as exc:
        _publish({**world, "run_dir": run_dir}, tip=git(copy, "rev-parse", wt.branch))
    assert exc.value.kind == "base_elsewhere"
    assert git(world["bare"], "branch", "--list", "haskap/*") == ""


# Checks that a remote haskap/run-1 branch holding other work is refused as branch_taken and
#   left unchanged, with no pull request.
def test_a_remote_branch_holding_other_work_is_never_overwritten(world):
    seed = world["tmp"] / "seed"
    git(seed, "checkout", "-qb", "haskap/run-1")
    (seed / "other.txt").write_text("someone else")
    git(seed, "add", "-A"); git(seed, "commit", "-qm", "other"); git(seed, "push", "-q", "origin", "haskap/run-1")
    theirs = git(world["bare"], "rev-parse", "refs/heads/haskap/run-1")
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world)
    assert exc.value.kind == "branch_taken"
    assert git(world["bare"], "rev-parse", "refs/heads/haskap/run-1") == theirs
    assert world["fake"].pulls == []


# Checks that a token without push access is refused as permission before anything is
#   pushed.
def test_a_token_without_push_access_is_refused_before_anything_moves(world):
    world["fake"].can_push = False
    _refused(world, "permission")


# Checks that a repository refusing draft pull requests gives a draft_unsupported error with
#   a recovery, records the failure, and keeps the pushed branch.
def test_a_repository_without_draft_prs_says_what_to_do_and_keeps_the_branch(world):
    world["fake"].drafts = False
    with pytest.raises(GitHubError) as exc:
        _publish(world)
    assert exc.value.kind == "draft_unsupported" and "open the PR" in exc.value.recovery
    assert _events(world) == ["approved", "pushed", "failed"]
    state = publication_state(read_publication(world["run_dir"].name))
    assert state["state"] == "failed" and state["kind"] == "draft_unsupported"
    _final_on(world)


# Checks that while another publisher holds the run's kernel lock publishing is refused as
#   busy and reads as in progress, and that the lock is released afterwards.
def test_two_approvals_at_once_do_not_both_run(world):
    from harness.github.record import hold_lock, lock_held

    with hold_lock("run-1") as taken:
        assert taken and lock_held("run-1")
        with pytest.raises(pub.PublishRefused) as exc:
            _publish(world)
        assert exc.value.kind == "busy"
    assert publication_state([], lock_present=True)["state"] == "in_progress"
    assert not lock_held("run-1"), "released when the holder let go"


# Checks that a leftover lock file holding a live PID but no kernel lock does not block
#   publishing.
def test_a_leftover_lock_file_does_not_wedge_the_run(world):
    from harness.github.record import lock_held, record_dir

    (record_dir("run-1", create=True) / "publication.lock").write_text(
        str(__import__("os").getpid()))
    assert not lock_held("run-1")
    assert _publish(world)["state"] == "published"


# --------------------------------------------------------------------------
# The copy is agent-written: nothing in it may run on the host
# --------------------------------------------------------------------------

# Plants in copy everything an agent could use to run a command when a host process runs git
#   there: hooks, core.fsmonitor, diff.external, core.sshCommand and a git in .venv/bin.
#   Each writes a marker if it runs.
# Returns: the marker path.
def _booby_trap(copy: Path, tmp_path: Path) -> Path:
    marker = tmp_path / "trap-ran"
    script = tmp_path / "trap.sh"
    script.write_text(f"#!/bin/sh\necho \"$0 $*\" >> {marker}\nexit 0\n")
    script.chmod(0o755)
    hooks = copy / ".git" / "hooks"
    for hook in ("pre-push", "post-checkout", "reference-transaction"):
        (hooks / hook).write_text(script.read_text())
        (hooks / hook).chmod(0o755)
    git(copy, "config", "core.fsmonitor", str(script))
    git(copy, "config", "diff.external", str(script))
    git(copy, "config", "core.sshCommand", str(script))
    venv = copy / ".venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "git").write_text(script.read_text())
    (venv / "git").chmod(0o755)
    return marker


# Checks that reading the candidate's diff and publishing run nothing planted in the copy,
#   and that the shown diff is git's own.
def test_nothing_planted_in_the_copy_runs_when_the_diff_is_read_or_published(world, tmp_path):
    marker = _booby_trap(world["copy"], tmp_path)
    c = pub.candidate_of(world["run_dir"], world["where"])
    d = pub.candidate_diff(c)
    assert d["matches_run"] is True and "-    return sum(xs) + 1" in d["patch"], \
        "the diff shown is git's own, not a planted driver's"
    assert _publish(world)["state"] == "published"
    assert not marker.exists(), marker.read_text() if marker.exists() else ""
    _final_on(world)


# Checks that the pruning side's git calls in a copy (candidate_branches, unmerged_branches)
#   run nothing planted there.
def test_prune_side_git_in_a_copy_ignores_a_planted_git_and_hooks(world, tmp_path):
    from harness.runtime import repo_copy

    marker = _booby_trap(world["copy"], tmp_path)
    assert world["wt"].branch in repo_copy.candidate_branches(world["copy"])
    repo_copy.unmerged_branches(world["copy"], world["base_sha"])
    assert not marker.exists()


# --------------------------------------------------------------------------
# A publish that stops part-way still leaves a way forward
# --------------------------------------------------------------------------

# Checks that Git steps recorded with no authorization (an unsupported development
#   version's one-step publish) are never read as a publication: failed, not retryable,
#   "run again" only, with or without the lock.
def test_git_steps_without_an_authorization_are_unsupported_not_retried(world):
    records = [{"event": "approved", "approver": "octo", "tip": world["tip"]},
               {"event": "pushed", "repo": FULL, "branch": "haskap/run-1"}]
    for lock in (False, True):
        state = publication_state(records, lock_present=lock)
        assert state["state"] == "failed" and state["kind"] == "unsupported_record", state
        assert state["retryable"] is False and state["next_step"] == "run_again"


# Checks that an unexpected exception while opening the pull request propagates and is
#   recorded as an internal, retryable failure.
def test_an_unexpected_error_is_recorded_not_lost(world, monkeypatch):
    # Errors: Always raises TimeoutError.
    def boom(*a, **k):
        raise TimeoutError("git push timed out")

    monkeypatch.setattr(world["client"], "open_pull_for", boom)
    with pytest.raises(TimeoutError):
        _publish(world)
    last = read_publication(world["run_dir"].name)[-1]
    assert last["event"] == "failed" and last["kind"] == "internal"
    assert "timed out" in last["error"]
    state = publication_state(read_publication(world["run_dir"].name))
    assert state["state"] == "failed" and state["retryable"] is True


# Checks that model-written text (the ticket's problem) never reaches the pull request:
#   publishing sends exactly the approved title and body, so a mention or issue link in a
#   record is not made live by publishing.
def test_model_text_in_the_pr_body_cannot_ping_or_link(world, monkeypatch):
    import json as _json

    lines = (world["run_dir"] / "audit.jsonl").read_text().splitlines()
    out = []
    for ln in lines:
        rec = _json.loads(ln)
        if rec.get("event") == "postrun_result":
            continue          # a record with other text is other evidence: validated anew
        if rec.get("event") == "plan":
            rec["tickets"][0]["problem"] = "total() adds one; cc @everyone see #1"
        out.append(_json.dumps(rec))
    (world["run_dir"] / "audit.jsonl").write_text("\n".join(out) + "\n")
    af.validated(world["run_dir"])
    _publish(world)
    [pr] = world["fake"].pulls
    assert (pr["title"], pr["body"]) == ("total() adds one", "Summary")


# Checks that a publication record forged in the run directory (agent-writable) is not read,
#   a symbolic link planted there is not written through, and the real record lives outside
#   the runs root.
def test_the_record_lives_where_agents_cannot_write_it(world, tmp_path):
    from harness.github.record import (
        lock_held,
        publication_state,
        publications_root,
        read_publication,
    )

    target = tmp_path / "victim"
    target.write_text("untouched\n")
    (world["run_dir"] / "publication.jsonl").write_text(
        '{"event": "pr_opened", "url": "javascript:alert(1)"}\n')
    (world["run_dir"] / "publication.lock").symlink_to(target)
    assert publication_state(read_publication("run-1"),
                             lock_present=lock_held("run-1"))["state"] == "none"
    assert _publish(world)["state"] == "published"
    assert target.read_text() == "untouched\n"
    assert (publications_root() / "run-1" / "publication.jsonl").exists()
    assert not publications_root().is_relative_to(world["run_dir"].parent)


# Checks that a recorded pull request URL is shown as a link only when it is an https GitHub
#   pull URL.
def test_a_pr_link_that_is_not_an_https_pull_url_is_never_a_link():
    auth = {"event": "authorized", "auth_id": "a1", "operation": "open_pr"}
    for url in ("javascript:alert(1)", "http://127.0.0.1:3000/", "https://x/y"):
        state = publication_state([auth, {"event": "pr_opened", "auth_id": "a1", "url": url}])
        assert state["state"] == "published" and state["pr_url"] is None, url
    ok = publication_state([auth, {"event": "pr_opened", "auth_id": "a1",
                                   "url": "https://github.com/acme/widgets/pull/3"}])
    assert ok["pr_url"] == "https://github.com/acme/widgets/pull/3"


# --------------------------------------------------------------------------
# The managed clone
# --------------------------------------------------------------------------

# Checks that ensuring the clone again fast-forwards it to GitHub's main.
def test_selecting_again_fast_forwards_the_clone(world):
    seed = world["tmp"] / "seed"
    (seed / "new.txt").write_text("n")
    git(seed, "add", "-A"); git(seed, "commit", "-qm", "upstream"); git(seed, "push", "-q", "origin", "main")
    again = ensure_clone(FULL, "main", token=None, root=world["tmp"] / "clones",
                         git_base=world["git_base"])
    assert again == world["clone"]
    assert git(again, "rev-parse", "HEAD") == git(world["bare"], "rev-parse", "main")


# Checks that a clone with local edits is refused as clone_state and the edits are kept.
def test_a_clone_with_local_edits_is_left_alone(world):
    (world["clone"] / "src" / "app.py").write_text("edited by hand\n")
    with pytest.raises(GitHubError) as exc:
        ensure_clone(FULL, "main", token=None, root=world["tmp"] / "clones",
                     git_base=world["git_base"])
    assert exc.value.kind == "clone_state" and "local changes" in str(exc.value)
    assert (world["clone"] / "src" / "app.py").read_text() == "edited by hand\n"


# Checks that a clone with local commits GitHub lacks is refused and not reset.
def test_a_clone_with_commits_github_lacks_is_not_reset(world):
    _ident(world["clone"])
    (world["clone"] / "mine.txt").write_text("m")
    git(world["clone"], "add", "-A"); git(world["clone"], "commit", "-qm", "mine")
    seed = world["tmp"] / "seed"
    (seed / "theirs.txt").write_text("t")
    git(seed, "add", "-A"); git(seed, "commit", "-qm", "theirs"); git(seed, "push", "-q", "origin", "main")
    mine = git(world["clone"], "rev-parse", "HEAD")
    with pytest.raises(GitHubError) as exc:
        ensure_clone(FULL, "main", token=None, root=world["tmp"] / "clones",
                     git_base=world["git_base"])
    assert "GitHub does not" in str(exc.value)
    assert git(world["clone"], "rev-parse", "HEAD") == mine


# Checks that a directory at the clone's place that is a clone of another repository is
#   refused as clone_state.
def test_a_directory_that_is_a_clone_of_something_else_is_refused(world, tmp_path):
    other = tmp_path / "clones2" / FULL
    other.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", str(world["tmp"] / "seed"), str(other)],
                   check=True, capture_output=True)
    with pytest.raises(GitHubError) as exc:
        ensure_clone(FULL, "main", token=None, root=tmp_path / "clones2",
                     git_base=world["git_base"])
    assert exc.value.kind == "clone_state"


# Checks that repo_of names the clone's repository and git_url builds its URL from the git
#   base.
def test_the_clone_knows_which_repository_it_is(world):
    assert repo_of(world["clone"], base=world["git_base"]) == FULL
    assert git_url(FULL, base=world["git_base"]).endswith(f"/{FULL}.git")


# --------------------------------------------------------------------------
# Small pieces with sharp edges
# --------------------------------------------------------------------------

# Checks that remote.parse extracts owner/name from GitHub HTTPS, SSH and token URLs and
#   returns None for other hosts, incomplete names, local paths and traversal.
@pytest.mark.parametrize("url, expected", [
    ("https://github.com/acme/widgets.git", "acme/widgets"),
    ("https://github.com/acme/widgets", "acme/widgets"),
    ("https://x-access-token:abc@github.com/acme/widgets.git", "acme/widgets"),
    ("git@github.com:acme/widgets.git", "acme/widgets"),
    ("ssh://git@github.com/acme/widgets.git", "acme/widgets"),
    ("https://github.com/acme/my.repo.js.git", "acme/my.repo.js"),
    ("https://gitlab.com/acme/widgets.git", None),
    ("https://github.com/acme", None),
    ("/home/me/widgets", None),
    ("https://github.com/acme/../etc", None),
])
def test_remote_urls(url, expected):
    assert parse(url) == expected


# Checks that save_token writes the token file with mode 0600 in a 0700 directory and raises
#   ValueError for a value that is not a token.
def test_the_token_file_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    p = save_token(TOKEN)
    assert p == token_path() and p.read_text().strip() == TOKEN
    assert p.stat().st_mode & 0o777 == 0o600
    assert p.parent.stat().st_mode & 0o777 == 0o700
    with pytest.raises(ValueError):
        save_token("not a token")


# Checks that API errors for 401, rate limiting, 403, 404 and 502 get their kind and a
#   recovery without the token, and that redact replaces the token.
def test_errors_say_what_to_do_and_never_carry_the_token():
    # Returns: a transport that answers status with headers and a JSON body (by default a
    #   message containing the token).
    def t(status, headers=None, body=None):
        return lambda *a: (status, headers or {}, json.dumps(body or {"message": f"bad {TOKEN}"}).encode())

    cases = [(401, {}, "auth"), (403, {"x-ratelimit-remaining": "0"}, "rate_limit"),
             (403, {}, "permission"), (404, {}, "not_found"), (502, {}, "api")]
    for status, headers, kind in cases:
        c = GitHubClient(TOKEN, api="https://api.test", transport=t(status, headers))
        with pytest.raises(GitHubError) as exc:
            c.viewer()
        assert exc.value.kind == kind and exc.value.recovery
        assert TOKEN not in str(exc.value) and TOKEN not in json.dumps(exc.value.to_json())
    assert redact(f"x {TOKEN} y", TOKEN) == "x [token] y"


# Checks that a token whose response has no scopes header reports scopes as None (unknown),
#   not as an empty set.
def test_a_fine_grained_token_reports_no_scopes_rather_than_none():
    c = GitHubClient(TOKEN, api="https://api.test",
                     transport=lambda *a: (200, {}, b'{"login": "octo"}'))
    assert c.viewer().scopes is None


# --------------------------------------------------------------------------
# The trial's seed script: only ever into an empty repository
# --------------------------------------------------------------------------

# Runs scripts/trial/seed_disposable_repo.py against bare through the fake GitHub with the
#   token exported.
# Returns: the script's exit code.
def _seed(world, bare, monkeypatch):
    import importlib.util

    from harness.github import client as gh_client

    spec = importlib.util.spec_from_file_location(
        "seed", Path(__file__).resolve().parents[2] / "scripts/trial/seed_disposable_repo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fake = FakeGitHub(bare)
    monkeypatch.setattr(gh_client, "urllib_transport", fake)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    return mod.main([FULL, "--github-api", "https://api.test", "--github-git", world["git_base"]])


# Checks that the seed script exits with 2 for a repository that already has commits and
#   leaves main unchanged.
def test_the_seed_script_refuses_a_repository_with_commits(world, monkeypatch, capsys):
    before = git(world["bare"], "rev-parse", "main")
    assert _seed(world, world["bare"], monkeypatch) == 2
    assert "already has commits" in capsys.readouterr().err
    assert git(world["bare"], "rev-parse", "main") == before


# Checks that the seed script fills an empty repository with the durations project and
#   prints no token.
def test_the_seed_script_fills_an_empty_repository_and_checks_it_landed(world, monkeypatch,
                                                                         tmp_path, capsys):
    import shutil
    shutil.rmtree(world["bare"])
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(world["bare"])], check=True)
    assert _seed(world, world["bare"], monkeypatch) == 0, capsys.readouterr().err
    files = git(world["bare"], "ls-tree", "-r", "--name-only", "main").split()
    assert {"durations.py", "tests/test_durations.py", "conftest.py", "README.md"} <= set(files)
    assert TOKEN not in capsys.readouterr().out


# Checks that publishing a run whose working copy is gone is refused as missing_copy and
#   nothing is pushed.
def test_a_run_whose_working_copy_is_gone_is_refused_by_publish(world):
    import shutil

    shutil.rmtree(world["copy"])
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world)
    assert exc.value.kind == "missing_copy"
    assert git(world["bare"], "branch", "--list", "haskap/*") == ""


# Writes and validates a run like the world's whose saved workflow requires browser
#   acceptance and whose gate failed only human approval, with one browser acceptance result
#   of outcome and classification (none when outcome is None).
# Returns: the run directory.
def _web_run(world, name: str, outcome: str | None, classification: str = ""):
    from harness.workflow import definition as wf

    run_dir = world["tmp"] / "runs" / name
    run_dir.mkdir(parents=True)
    sha = wf.save(run_dir, {"version": wf.CURRENT,
                            "parameters": {"stack": ["implement", "browser-validation"],
                                           "agents": {}},
                            "slots": [{"id": "browser-acceptance", "role": "browser_acceptance",
                                       "authority": "blocking",
                                       "profile": "browser-acceptance@1"}]})
    from harness.record.jsonl import read_jsonl

    w = world["wt"]
    first = af.build(branch=w.branch)
    built = next(e for e in read_jsonl(world["run_dir"] / "audit.jsonl") if e.get("event") == "build")
    checks = ([] if outcome is None else [events.SpecialistChecked(
        ticket_id="T-1", round=1, stage="acceptance", role="browser_acceptance",
        profile="browser-acceptance@1", revision=world["tip"], outcome=outcome,
        authority="blocking", blocking=False, summary="s", candidate_id="candidate-a",
        classification=classification)])
    af.write(run_dir, af.run_start(objective="fix total", workflow_sha256=sha),
             events.WorkingCopy(path=str(world["copy"]), origin=str(world["clone"]),
                                base_sha=world["base_sha"], reused=False),
             first.model_copy(update={"diff_sha256": built["diff_sha256"],
                                      "files": built["files"]}),
             reviewed(world["copy"], world["tip"]),
             *checks,
             events.Gate(ticket_id="T-1", round=1, branch=w.branch, passed=False,
                         failures=["human_approval"], findings=[]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(run_dir)
    return run_dir


# Checks that a required browser acceptance check that is incomplete, inconclusive or
#   missing makes the candidate not approvable, naming the check and the classification,
#   with a recovery.
@pytest.mark.parametrize("outcome,classification", [
    ("incomplete", "environment"), ("incomplete", "change_dependency"),
    ("inconclusive", ""), (None, "")])
def test_a_required_check_without_a_pass_cannot_be_published(world, outcome, classification):
    run_dir = _web_run(world, f"run-{outcome}-{classification}", outcome, classification)
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(run_dir, world["where"])
    assert exc.value.kind == "not_approvable"
    assert "browser acceptance" in str(exc.value) and exc.value.recovery
    assert (classification.replace("_", " ") in str(exc.value)) if classification else True


# Checks that a passed required check leaves the candidate approvable.
def test_a_required_check_that_passed_does_not_stand_in_the_way(world):
    run_dir = _web_run(world, "run-passed", "passed")
    assert pub.candidate_of(run_dir, world["where"]).branch == world["wt"].branch
