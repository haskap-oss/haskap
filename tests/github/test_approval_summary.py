# tests/github/test_approval_summary.py
# Purpose: Checks the structured approval summary (harness.github.stages.summary_of) the Approve tab
#   shows instead of the long sentence: one action and one sentence per operation, the repository
#   and branches, the changes, merge never included but in its own authorization, the technical
#   details bound to the authorization; and that the server-side checks behind it are unchanged:
#   a stale, mismatched or unaccepted approval is refused and records nothing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Authorizations are checked and recorded through the real stages on the published-run world
# (tests/support/github_world.py: a bare repository and FakeGitHub stand in for GitHub); the
# preview through the real UI server over it.

from __future__ import annotations

import pytest

from harness.github import publish as pub
from harness.github import stages
from harness.runtime.git_ops import commit_all
from tests.support.completeness_world import make_incomplete
from tests.support.github_world import (
    FULL,
    TOKEN,
    _execute,
    approve_body,
    git,
    post,
    viewer_of,
)

BRANCH = "haskap/total-one-1"


# Returns: an authorization request for operation op on the world's candidate, overridden by kw.
def _req(w, op, **kw):
    tip = w["tip"]
    req = {"operation": op, "confirm": True, "repo": FULL, "base": "main", "head_branch": BRANCH,
           "branch_mode": "new", "candidate_commit": tip,
           "candidate_tree": git(w["copy"], "rev-parse", f"{tip}^{{tree}}"),
           "commit_message": "fix: total() adds one", "pr_title": "Fix total()",
           "pr_body": "Summary", "draft": True}
    return {**req, **kw}


# Returns: the authorization check_request would record for op (nothing is recorded).
def _checked(w, op, **kw):
    return stages.check_request(w["run_dir"], _req(w, op, **kw), where=w["where"],
                                git_base=w["git_base"], viewer=viewer_of(w["fake"]))


# Records the authorization for op. Returns: it.
def _auth(w, op, **kw):
    return stages.authorize(w["run_dir"], _req(w, op, **kw), where=w["where"],
                            git_base=w["git_base"], viewer=viewer_of(w["fake"]))


# Returns: the publication record's events.
def _events(w):
    return [r["event"] for r in stages.read_publication(w["run_dir"].name)]


# Checks each operation's summary: its action, its one sentence, its button (never "Confirm"),
# what it publishes from and into, and that merge is not included; a local commit pushes
# nothing, Commit and push opens no pull request, a draft and a ready pull request differ only
# in what they open, and a direct commit needs the stronger confirmation and names no From
# branch (it publishes to the base itself, never "From main into main").
@pytest.mark.parametrize(("op", "kw", "action", "label", "consequence", "button", "frm"), [
    ("prepare_commit", {"head_branch": ""}, "prepare_commit", "Prepare commit",
     "Creates a local commit. Nothing is pushed to GitHub.", "Prepare commit", ""),
    ("push_branch", {}, "push_branch", "Commit and push",
     "Publishes the approved commit to the selected branch. No pull request is created.",
     "Approve and push branch", BRANCH),
    ("open_pr", {}, "draft_pr", "Open draft pull request",
     "Pushes the approved commit and opens a draft pull request. Nothing is merged.",
     "Approve and open draft PR", BRANCH),
    ("open_pr", {"draft": False}, "ready_pr", "Open pull request for review",
     "Pushes the approved commit and opens a pull request ready for review. Nothing is merged.",
     "Approve and open PR for review", BRANCH),
    ("direct_commit", {"confirm_direct": True}, "direct_commit", "Commit directly to main",
     "Publishes the approved commit directly to main.", "Approve and commit to main", ""),
])
def test_each_action_has_its_own_summary(world, op, kw, action, label, consequence, button, frm):
    a = _checked(world, op, **kw)
    s = stages.summary_of(a)
    assert (s["action"], s["action_label"], s["consequence"], s["button"]) == (
        action, label, consequence, button), s
    assert "Confirm" not in s["button"]
    assert s["repository"] == FULL and s["into_branch"] == "main" and s["from_branch"] == frm
    assert s["changes"] == {"files": 1} and s["merge"] == "Not included"
    assert s["strong_confirmation"] is (op == "direct_commit")
    assert (s["pr"] is not None) is (action in ("draft_pr", "ready_pr"))
    if s["pr"]:
        assert s["pr"] == {"title": "Fix total()", "draft": action == "draft_pr"}
    assert "authorized" not in _events(world)


# Checks that a direct commit is refused without its own confirmation, whatever the summary says.
def test_a_direct_commit_still_needs_its_own_confirmation(world):
    with pytest.raises(pub.PublishRefused) as refused:
        _auth(world, "direct_commit")
    assert refused.value.kind == "not_authorized" and "authorized" not in _events(world)


# Checks that merge is a separate authorization: only the merge_pr summary includes a merge,
# named by GitHub's words for its method, on the pull request this run opened.
def test_merge_is_its_own_authorization_and_summary(world):
    a = _auth(world, "open_pr", draft=False)
    _execute(world, a)
    pr = stages.recorded_pr(stages.read_publication(world["run_dir"].name))
    m = stages.check_request(world["run_dir"], {
        "operation": "merge_pr", "confirm": True, "repo": FULL, "base": "main",
        "pr_number": pr["number"], "final_commit": pr["head_sha"], "merge_method": "squash"},
        where=world["where"], git_base=world["git_base"], viewer=viewer_of(world["fake"]))
    s = stages.summary_of(m)
    assert s["action"] == "merge_pr" and s["merge"] == "Squash and merge"
    assert s["consequence"] == f"Merges pull request #{pr['number']} into main."
    assert s["technical"]["final_commit"] == pr["head_sha"]
    assert stages.summary_of(a)["merge"] == "Not included"


# Checks the technical details: the reviewed candidate's commit and tree, the final commit the
# authorization binds (the same as the sentence names, made from that tree on the run's base by
# the connected account), the identity, and the sentence with its digest, all from the
# authorization itself; recorded, the authorization says the same.
def test_the_technical_details_are_the_authorizations_own(world):
    a = _auth(world, "open_pr")
    t = stages.summary_of(a)["technical"]
    tree = git(world["copy"], "rev-parse", f"{world['tip']}^{{tree}}")
    assert t["candidate_commit"] == world["tip"] and t["reviewed_tree"] == tree
    assert t["run_base_commit"] == world["base_sha"] == t["final_parent"]
    assert t["final_commit"] == a["final_commit"] == stages.predicted_commit(
        tree, world["base_sha"], stages.commit_message_of(a["commit_message"]), a["identity"],
        a["commit_epoch"])
    assert a["final_commit"][:12] in t["sentence"] and t["sentence"] == stages.describe(a)
    assert t["sentence_sha256"] == stages.sentence_sha256(t["sentence"])
    assert t["author"] == t["committer"] == a["commit_author"] and t["github_login"] == "octo"
    assert t["repository"] == FULL and t["head_branch"] == BRANCH and t["base_branch"] == "main"
    assert t["auth_id"] == a["auth_id"] and t["authorized_by"] == "owner"
    recorded = stages.find_authorization(stages.read_publication(world["run_dir"].name),
                                         a["auth_id"])
    assert stages.summary_of(recorded)["technical"] == t


# Checks the preview the Approve tab reads: the summary with the details only the server knows
# (the internal candidate branch, the base branch's head on GitHub now, the integrity
# validation) beside the sentence it binds.
def test_the_preview_carries_the_summary_and_technical_details(ui):
    w = ui["world"]
    post(ui, "/api/github/connect", {"token": TOKEN})
    _, p = ui["state"].git_preview("run-1", approve_body(ui, "run-1", w["tip"]))
    assert p["ok"], p
    s, t = p["summary"], p["summary"]["technical"]
    assert s["action"] == "draft_pr" and s["from_branch"] == "haskap/run-1"
    assert t["candidate_branch"] == w["wt"].branch
    assert t["current_base_head"] == git(w["bare"], "rev-parse", "main")
    assert t["integrity"] and t["final_commit"] == p["final_commit"]
    assert t["sentence"] == p["sentence"] and t["sentence_sha256"] == p["sentence_sha256"]


# Checks the server-side refusals behind the summary, each recording nothing: words that differ
# from the server's (or their digest), a candidate changed after the preview, an incomplete
# candidate without the acknowledgment or with another list, and a repository the run does not
# publish to.
def test_stale_or_mismatched_approvals_are_refused(world):
    w = world
    make_incomplete(w["run_dir"])
    seen = _checked(w, "open_pr", accept_incomplete="AC4")
    for kw, kind in (({"sentence": seen["sentence"] + " "}, "approval_mismatch"),
                     ({"sentence_sha256": "0" * 64}, "approval_mismatch"),
                     ({"accept_incomplete": ""}, "incomplete"),
                     ({"accept_incomplete": "AC3,AC4"}, "incomplete"),
                     ({"repo": "acme/other"}, "destination")):
        with pytest.raises(pub.PublishRefused) as refused:
            _auth(w, "open_pr", **{"accept_incomplete": "AC4", **kw})
        assert refused.value.kind == kind, (kw, refused.value.kind, str(refused.value))
    assert "authorized" not in _events(w)
    # The candidate moves after the preview: the words the person read are refused.
    (w["wt"].path / "src" / "app.py").write_text("def total(xs):\n    return sum(list(xs))\n")
    commit_all(worktree=w["wt"], message="later")
    with pytest.raises(pub.PublishRefused) as refused:
        stages.authorize(w["run_dir"], {**_req(w, "open_pr", accept_incomplete="AC4"),
                                        "sentence": seen["sentence"]},
                         where=w["where"], git_base=w["git_base"], viewer=viewer_of(w["fake"]))
    assert refused.value.kind in ("candidate_changed", "tree_mismatch"), str(refused.value)
    assert "authorized" not in _events(w)
