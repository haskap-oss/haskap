# tests/github/test_git_recovery_words.py
# Purpose: Checks the server's words and next steps after a Git operation fails: the reason line
#   quoted from a refused push, the recovery a refused feature branch is given, one next-step
#   vocabulary (resume or approve_again) for every view, a refused push never carried out or
#   approved again as it was, the approval sentence naming a whole edited message and a branch
#   already pushed, and the merge preconditions saying one cause once.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The stage scenarios run real git against a disposable bare repository with FakeGitHub
# (tests/support/github_world.py) standing in for GitHub's API.

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.github import publish as pub
from harness.github import stages
from harness.github.record import publication_state
from harness.ui import reader
from tests.support.github_world import FULL, TOKEN

BRANCH = "haskap/fix-total-1"
NOW = 1_760_000_000


# Returns: an authorization request for op on the world's candidate, overridden by kw.
def _req(w, op, **kw):
    d = pub.candidate_diff(pub.candidate_of(w["run_dir"], w["where"]))
    return {"operation": op, "confirm": True, "repo": FULL, "base": "main", "head_branch": BRANCH,
            "branch_mode": "new", "candidate_commit": d["tip"], "candidate_tree": d["tree"],
            "commit_message": "fix: total() no longer adds one", "pr_title": "fix total",
            "pr_body": "Summary", "draft": True, **kw}


# Records an authorization for op as the connected account.
def _auth(w, op, **kw):
    return stages.authorize(w["run_dir"], _req(w, op, **kw), where=w["where"],
                            git_base=w["git_base"], viewer=w["client"].viewer(), now=NOW)


# Carries out authorization a against the stand-in.
def _run(w, a):
    return stages.execute(w["run_dir"], a["auth_id"], where=w["where"], token=TOKEN,
                          client=w["client"], git_base=w["git_base"])


# A failed `git push --porcelain` as git reports it, with stderr err and stdout out.
def _out(err, out):
    return SimpleNamespace(stderr=err, stdout=out, returncode=1)


GH006 = _out("remote: error: GH006: Protected branch update failed for refs/heads/x.\n"
             "error: failed to push some refs to 'https://github.com/acme/widgets.git'\n",
             "To https://github.com/acme/widgets.git\n!\tabc:refs/heads/x\t[remote rejected] "
             "(protected branch hook declined)\nDone\n")
HIDDEN = _out("error: failed to push some refs to '/tmp/bare.git'\n",
              "To /tmp/bare.git\n!\tabc:refs/heads/x\t[remote rejected] (deny updating a hidden "
              "ref)\nDone\n")
HOOK = _out("remote: Pushes to this branch are blocked by policy WIP-7\n"
            "error: failed to push some refs to '/tmp/bare.git'\n",
            "To /tmp/bare.git\n!\tabc:refs/heads/x\t[remote rejected] (pre-receive hook "
            "declined)\nDone\n")


# The reason quoted is the line that states the refusal (GitHub's GH006, the refused ref's
# reason with the hook's own message), never git's closing "Done" or its generic error line.
@pytest.mark.parametrize("out, kind, reason", [
    (GH006, "protected", "GH006: Protected branch update failed for refs/heads/x."),
    (HIDDEN, "protected", "[remote rejected] (deny updating a hidden ref)"),
    (HOOK, "push_rejected", ("[remote rejected] (pre-receive hook declined): Pushes to this "
                             "branch are blocked by policy WIP-7")),
])
def test_a_refused_push_quotes_the_line_that_says_why(out, kind, reason):
    refused = stages._push_failed(out, "x", None)
    assert refused.kind == kind and str(refused).endswith(": " + reason), str(refused)
    assert "Done" not in str(refused) and "failed to push some refs" not in str(refused)
    # A refused feature branch: another branch or action, not "a feature branch".
    assert "another branch" in refused.recovery and "feature branch" not in refused.recovery
    # The default branch (a direct commit): the branch and pull request path.
    assert "feature branch and open a pull request" in stages._push_failed(
        out, "main", None, default=True).recovery


# One vocabulary: a retryable failure of a recorded authorization resumes it; a refused push, a
# taken name and an unaccepted criterion are a new approval; a record with no authorization to
# resume is approved again; the page's phase action is the record's next step. (A failure to
# resume follows a step its authorization started: one that never started expires.)
@pytest.mark.parametrize("records, step", [
    ([{"event": "authorized", "auth_id": "a1", "operation": "open_pr"},
      {"event": "step", "auth_id": "a1", "step": "open_pr", "phase": "start"},
      {"event": "failed", "auth_id": "a1", "kind": "pr_create_failed"}], "resume"),
    ([{"event": "authorized", "auth_id": "a1", "operation": "open_pr"},
      {"event": "step", "auth_id": "a1", "step": "open_pr", "phase": "start"},
      {"event": "failed", "auth_id": "a1", "kind": "rate_limit"}], "resume"),
    *[([{"event": "authorized", "auth_id": "a1", "operation": "push_branch"},
        {"event": "failed", "auth_id": "a1", "kind": k}], "approve_again")
      for k in ("protected", "push_rejected", "branch_diverged", "branch_taken", "incomplete")],
    # A failure with no authorization: a record an unsupported development version made,
    # never retried.
    ([{"event": "failed", "kind": "network"}], "run_again"),
    ([{"event": "failed", "kind": "drift"}], "run_again"),
])
def test_every_failure_has_one_next_step_in_one_vocabulary(records, step):
    state = publication_state(records)
    assert state["next_step"] == step, state
    assert reader.phase_of("awaiting_approval", running=False, publication=state)["action"] == step


# A push GitHub refused is never sent again as it was: the same push approved again (bound to
# the commit it prepared) is refused before anything is recorded, carrying out the refused
# authorization again is refused with nothing written, the suggestion skips the refused name, and
# another branch is approved and published.
def test_a_refused_push_is_not_sent_again_and_another_branch_is_suggested(world):
    w = world
    w["fake"].refuse_pushes_to(BRANCH)
    a = _auth(w, "open_pr")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, a)
    assert refused.value.kind == "protected"
    events = len(stages.read_publication(w["run_dir"].name))
    for again in ({}, {"final_commit": a["final_commit"]},
                  {"final_commit": a["final_commit"], "operation": "push_branch"}):
        with pytest.raises(pub.PublishRefused) as same:
            _auth(w, again.pop("operation", "open_pr"), **again)
        assert same.value.kind == "already_refused" and "another branch" in same.value.recovery
    with pytest.raises(pub.PublishRefused) as rerun:
        _run(w, a)
    assert rerun.value.kind == "already_refused"
    assert len(stages.read_publication(w["run_dir"].name)) == events, "nothing recorded"
    plan = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    assert plan["suggested_branch"] != BRANCH
    b = _auth(w, "open_pr", head_branch=plan["suggested_branch"], final_commit=a["final_commit"])
    _run(w, b)
    [pr] = w["fake"].pulls
    assert pr["head"]["ref"] == plan["suggested_branch"] and pr["head"]["sha"] == a["final_commit"]


# The sentence names the whole message (its lines and subject) when it has a body, the
# subject alone when that is all of it; a pull request from a branch already holding the approved
# commit says it is already pushed and nothing is pushed.
def test_the_sentence_names_the_whole_message_and_a_branch_already_pushed():
    a = {"operation": "open_pr", "repo": FULL, "base": "main", "head_branch": BRANCH,
         "branch_mode": "new", "final_commit": "f" * 40, "candidate_tree": "e" * 40,
         "candidate_commit": "c" * 40, "commit_message": "fix: total\n\nBody line one.\nTwo.\n",
         "pr_title": "fix total", "draft": True}
    said = stages.describe(a)
    assert 'with the full commit message shown above (4 lines, beginning "fix: total")' in said
    assert 'with the message "fix: total"' in stages.describe({**a, "commit_message": "fix: total"})
    reused = stages.describe({**a, "branch_mode": "existing", "expected_remote_head": "f" * 40})
    assert reused.startswith(f"Open a draft pull request from {BRANCH} (already pushed) into main")
    assert "Nothing is pushed and nothing is merged." in reused and "push it to" not in reused
    moved = stages.describe({**a, "branch_mode": "existing", "expected_remote_head": "d" * 40})
    assert "push it to the existing branch (now at dddddddddddd)" in moved


# GitHub's "blocked" for a pending required check is said once, by the check; with the
# checks and reviews met, a blocked merge is still listed as GitHub's rule.
def test_a_blocked_merge_is_said_once_by_its_cause():
    pr = {"state": "open", "merged": False, "draft": False, "mergeable": True,
          "mergeable_state": "blocked", "head": {"sha": "a" * 40}}
    pending = {"state": "pending", "required": ["ci"], "missing_required": ["ci"]}
    rows = stages.preconditions(pr, "a" * 40, "", {}, pending, {"state": "none"})
    assert [r["name"] for r in rows if r["ok"] is not True] == ["checks"], rows
    passed = {"state": "success", "required": ["ci"]}
    rows = stages.preconditions(pr, "a" * 40, "", {}, passed, {"state": "none"})
    assert [r["name"] for r in rows if r["ok"] is not True] == ["rules"], rows


# A commit already prepared is pushed as that commit, never "created" again; without one the
# sentence says it is created.
def test_a_prepared_commit_is_pushed_not_created_again():
    a = {"operation": "push_branch", "repo": FULL, "base": "main", "head_branch": BRANCH,
         "branch_mode": "new", "final_commit": "f" * 40, "candidate_tree": "e" * 40,
         "candidate_commit": "c" * 40, "commit_message": "fix: total", "pr_title": "t",
         "draft": True}
    assert stages.describe(a).startswith("Create commit ffffffffffff")
    bound = {**a, "bound_final": "f" * 40}
    assert stages.describe(bound).startswith(
        f"Push the prepared commit ffffffffffff (tree eeeeeeeeeeee, the tree of the reviewed "
        f"candidate cccccccccccc) with the message \"fix: total\" to the new branch {BRANCH}")
    assert stages.describe({**bound, "operation": "open_pr"}).startswith("Push the prepared commit")
    assert stages.describe({**bound, "operation": "direct_commit"}).startswith(
        "Push the prepared commit ffffffffffff")
    assert stages.describe({**bound, "operation": "prepare_commit"}).startswith(
        "Keep the prepared commit ffffffffffff")


# A refusal never starts with a branch or repository name, so a page that starts the sentence
# with a capital letter cannot change a name's case.
def test_a_refusal_does_not_start_with_a_name():
    refused = stages._push_failed(SimpleNamespace(
        stderr="! [rejected] x -> x (non-fast-forward)\n", stdout="", returncode=1),
        "feature/total-fix", None)
    assert str(refused).startswith("the branch feature/total-fix on GitHub"), str(refused)

