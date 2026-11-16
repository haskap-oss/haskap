# tests/github/test_git_offer_and_words.py
# Purpose: Checks that what the Git stages offer is what they carry out, and that every view of
#   a run says its Git state in the same words: an existing branch this run published is offered
#   only for the commit it holds (a no-op re-publish), never for another commit that would be
#   refused as diverged; a draft's merge refusal points to Haskap's own Mark ready for review;
#   mark ready and merge refuse a sentence that is not theirs; resume is refused while GitHub is
#   disconnected; and the record, the status, the Graph, the workflow view and Activity name each
#   state alike.
# Used by: pytest (scripts/run_tests.py collects it).
# Real git throughout: a bare repository stands in for GitHub's git side and FakeGitHub
#   (tests/support/github_world.py) for its API.

from __future__ import annotations

import pytest

from harness.github import publish as pub
from harness.github import stages
from harness.github.record import publication_state, working_words
from tests.support.github_world import FULL, TOKEN, git

BRANCH = "haskap/fix-total-1"
MESSAGE = "fix: total() no longer adds one\n\nRemoves the stray +1 from total()."
NOW = 1_760_000_000


# Returns: an authorization request for operation op on the world's candidate, overridden by kw.
def _req(w, op, **kw):
    d = pub.candidate_diff(pub.candidate_of(w["run_dir"], w["where"]))
    req = {"operation": op, "confirm": True, "repo": FULL, "base": "main",
           "head_branch": BRANCH, "branch_mode": "new", "candidate_commit": d["tip"],
           "candidate_tree": d["tree"], "commit_message": MESSAGE, "pr_title": "fix: total()",
           "pr_body": "Removes the stray +1.", "draft": True}
    req.update(kw)
    return req


# Records an authorization for op (stages.authorize) as the connected account.
# Returns: the authorization.
def _auth(w, op, now=NOW, **kw):
    return stages.authorize(w["run_dir"], _req(w, op, **kw), where=w["where"],
                            git_base=w["git_base"], viewer=w["client"].viewer(), now=now)


# Carries out authorization a (stages.execute) against the world's stand-in.
# Returns: the status afterwards.
def _run(w, a):
    return stages.execute(w["run_dir"], a["auth_id"], where=w["where"], token=TOKEN,
                          client=w["client"], git_base=w["git_base"])


# Returns: (validate_branch's answer for name as an existing branch, the plan's row for name).
def _offer(w, name):
    v = stages.validate_branch(w["run_dir"], name, "existing", where=w["where"],
                               client=w["client"], git_base=w["git_base"])
    rows = stages.plan(w["run_dir"], where=w["where"], client=w["client"],
                       git_base=w["git_base"])["branches"]
    return v, next(r for r in rows if r["name"] == name)


# Returns: the number of authorizations the world's run has recorded.
def _authorizations(w):
    return sum(r["event"] == "authorized" for r in stages.read_publication(w["run_dir"].name))


# A branch holding the commit this run published and prepared last is offered as an existing
# branch, and publishing to it again is a no-op: the pull request opens from it and nothing is
# pushed over it.
def test_a_branch_at_this_runs_own_commit_is_a_no_op_re_publish(world):
    w = world
    pushed = _auth(w, "push_branch")
    _run(w, pushed)
    mine = pushed["final_commit"]
    v, row = _offer(w, BRANCH)
    assert v["ok"] and v["eligible"] and row["eligible"], (v, row)
    opened = _auth(w, "open_pr", branch_mode="existing", expected_remote_head=mine,
                   final_commit=mine, now=NOW + 60)
    _run(w, opened)
    assert git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}") == mine
    [pr] = w["fake"].pulls
    assert pr["head"]["ref"] == BRANCH and pr["head"]["sha"] == mine
    last_push = [r for r in stages.read_publication(w["run_dir"].name) if r["event"] == "pushed"][-1]
    assert last_push["reused"] is True and last_push["auth_id"] == opened["auth_id"]


# Once another commit is prepared (a new message), the branch holding this run's earlier commit
# is not a fast-forward target for it: it is not offered, and an authorization naming it is
# refused as diverged before anything is recorded, bound to the new commit or not. The branch
# keeps its commit.
def test_a_branch_at_an_earlier_commit_of_this_run_is_neither_offered_nor_authorized(world):
    w = world
    pushed = _auth(w, "push_branch")
    _run(w, pushed)
    earlier = pushed["final_commit"]
    other = "fix: total() sums exactly\n\nA second wording."
    prepared = _auth(w, "prepare_commit", head_branch="", commit_message=other, now=NOW + 60)
    _run(w, prepared)
    assert prepared["final_commit"] != earlier
    v, row = _offer(w, BRANCH)
    assert not v["ok"] and not v["eligible"] and "this run published" in v["why_not"], v
    assert not row["eligible"] and "this run published" in row["why_not"], row
    before = _authorizations(w)
    for kw in ({"final_commit": prepared["final_commit"], "commit_message": other},
               {"commit_message": other}, {}):
        with pytest.raises(pub.PublishRefused) as refused:
            _auth(w, "open_pr", branch_mode="existing", expected_remote_head=earlier,
                  now=NOW + 120, **kw)
        assert refused.value.kind == "branch_diverged", kw
        assert "not a fast-forward" in str(refused.value), str(refused.value)
    assert _authorizations(w) == before, "a refused request records nothing"
    assert git(w["bare"], "rev-parse", f"refs/heads/{BRANCH}") == earlier
    assert w["fake"].pulls == []


# A draft pull request is not merged, and the refusal points to Haskap's own Mark ready for
# review (not only to GitHub).
def test_a_drafts_merge_refusal_points_to_mark_ready(world):
    w = world
    a = _auth(w, "open_pr")
    _run(w, a)
    st = stages.status(w["run_dir"].name, client=w["client"])
    [ready] = [p for p in st["merge"]["preconditions"] if p["name"] == "ready"]
    assert ready["ok"] is False and "Mark ready for review on the Approve tab" in ready["why"]
    merge = _auth(w, "merge_pr", pr_number=1, final_commit=a["final_commit"], merge_method="merge")
    with pytest.raises(pub.PublishRefused) as refused:
        _run(w, merge)
    assert refused.value.kind == "pr_draft" and "Mark ready for review" in str(refused.value)
    assert "on GitHub first" not in str(refused.value) and w["fake"].merges == []


# Mark ready and merge each have the server's own sentence; a request echoing another sentence
# or another digest is refused before anything is recorded, and the right one is accepted.
@pytest.mark.parametrize("op", ["mark_ready", "merge_pr"])
def test_mark_ready_and_merge_refuse_a_sentence_that_is_not_theirs(world, op):
    w = world
    a = _auth(w, "open_pr")
    _run(w, a)
    req = _req(w, op, pr_number=1, final_commit=a["final_commit"],
               **({"merge_method": "squash"} if op == "merge_pr" else {}))
    shown = stages.check_request(w["run_dir"], req, where=w["where"], git_base=w["git_base"],
                                 viewer=w["client"].viewer())
    assert shown["sentence"].startswith("Mark draft PR #1" if op == "mark_ready" else "Merge pull request #1")
    before = _authorizations(w)
    for bad in ({"sentence": "Mark draft PR #1 ready for review on GitHub. Nothing is merged."},
                {"sentence": shown["sentence"], "sentence_sha256": "0" * 64}):
        with pytest.raises(pub.PublishRefused) as refused:
            stages.authorize(w["run_dir"], {**req, **bad}, where=w["where"],
                             git_base=w["git_base"], viewer=w["client"].viewer())
        assert refused.value.kind == "approval_mismatch", bad
    assert _authorizations(w) == before
    ok = stages.authorize(w["run_dir"], {**req, "sentence": shown["sentence"],
                                         "sentence_sha256": shown["sentence_sha256"]},
                          where=w["where"], git_base=w["git_base"], viewer=w["client"].viewer())
    assert ok["sentence"] == shown["sentence"] and _authorizations(w) == before + 1


# What a publication in progress is doing is said from its record's operation, so the words
# are the same after a reload: each operation its own, a ready-for-review pull request not a
# draft one.
def test_the_in_progress_words_are_the_records_operation():
    said = {op: working_words({"operation": op, **({"draft": d} if d is not None else {})})
            for op, d in (("prepare_commit", None), ("push_branch", None), ("mark_ready", None),
                          ("merge_pr", None), ("open_pr", True))}
    assert said == {"prepare_commit": "Preparing the approved commit…",
                    "push_branch": "Pushing the approved commit…",
                    "mark_ready": "Marking the pull request ready for review…",
                    "merge_pr": "Merging the pull request…",
                    "open_pr": "Opening the draft pull request…"}
    assert working_words({"operation": "open_pr", "draft": False}) == "Opening the pull request…"
    records = [{"event": "authorized", "auth_id": "a1", "operation": "mark_ready",
                "ts": "2000-01-01T00:00:00+00:00"},
               {"event": "step", "auth_id": "a1", "step": "check_pr", "state": "start"}]
    pub_now = publication_state(records, lock_present=True)
    assert pub_now["state"] == "in_progress" and pub_now["words"] == said["mark_ready"]
    ready = [{"event": "authorized", "auth_id": "a2", "operation": "open_pr", "draft": False,
              "ts": "2000-01-01T00:00:00+00:00"}]
    assert publication_state(ready, lock_present=True)["words"] == "Opening the pull request…"


