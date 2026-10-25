# tests/github/test_completeness_publish.py
# Purpose: Checks approval of a change whose acceptance criteria are not all covered: it is
#   published only with an explicit "accept as incomplete" naming exactly the uncovered
#   criteria, which is recorded with the approval; otherwise nothing is pushed.
# Used by: pytest (scripts/run_tests.py collects it).
# The first three tests approve through the Git stages directly (an open_pr authorization
#   recorded and carried out, tests.support.github_world._publish); the last goes through the
#   UI's Git authorization and the `harness publish --authorization` child it starts. GitHub is the stand-in
#   (tests/support/github_world.py); the run's records are simulated
#   (tests/support/completeness_world.py).

from __future__ import annotations

import pytest

from harness.github import publish as pub
from harness.github.record import publication_state, read_publication
from tests.support.completeness_world import make_incomplete
from tests.support.github_world import _publish, git


# Returns: the branch refs of the stand-in remote, one per line.
def _remote_branches(w) -> str:
    return git(w["bare"], "for-each-ref", "--format=%(refname)", "refs/heads/")


# Checks that publishing with no acceptance, a wrong criterion or an extra one is refused as
#   incomplete, pushes no branch, opens no pull request, and records nothing, so the approval
#   stays offered.
@pytest.mark.parametrize("accepted", ["", "AC2", "AC4,AC2"])
def test_without_accepting_exactly_the_uncovered_criteria_nothing_is_pushed(world, accepted):
    make_incomplete(world["run_dir"])
    with pytest.raises(pub.PublishRefused) as refused:
        _publish(world, accept_incomplete=accepted)
    assert refused.value.kind == "incomplete"
    assert "haskap/" not in _remote_branches(world) and world["fake"].pulls == []
    records = read_publication("run-1")
    assert records == [] and publication_state(records)["state"] == "none"


# Checks that accepting the uncovered criterion (case-insensitively) publishes, records the
#   criterion, approver and time with the approval, and that the sentence approved says the
#   criterion is accepted as not verified.
def test_accepting_the_uncovered_criteria_is_recorded_with_the_approval(world):
    make_incomplete(world["run_dir"])
    state = _publish(world, accept_incomplete="ac4")
    assert state["state"] == "published"
    records = read_publication("run-1")
    [approved] = [r for r in records if r["event"] == "approved"]
    assert approved["incomplete_accepted"] == ["AC4"]
    assert approved["approver"] == "octo" and approved["ts"]
    assert publication_state(records)["accepted_incomplete"] == ["AC4"]
    [auth] = [r for r in records if r["event"] == "authorized"]
    assert auth["accept_incomplete"] == "AC4"
    assert "You accept AC4 as not independently verified." in auth["sentence"]


# Checks that a run with every criterion covered publishes without an acceptance and records
#   none.
def test_a_run_with_every_criterion_covered_needs_no_acceptance(world):
    from tests.support.completeness_world import CRITERIA

    covered = [{**c, "status": "covered", "basis": "test"} for c in CRITERIA]
    make_incomplete(world["run_dir"], covered)
    assert _publish(world)["state"] == "published"
    [approved] = [r for r in read_publication("run-1") if r["event"] == "approved"]
    assert approved["incomplete_accepted"] == []


# Checks that the UI refuses an acceptance value that is not a list of criterion ids, records
#   a valid one in the authorization, and that the publish child it starts records it with the
#   approval.
def test_the_cli_carries_the_decision_the_approve_button_sends(ui):
    from harness.github import auth
    from tests.support.github_world import TOKEN, approve_body, git_cmd

    w = ui["world"]
    make_incomplete(w["run_dir"])
    auth.save_token(TOKEN)
    refused, code = git_cmd(ui, "run-1", approve_body(ui, "run-1", w["tip"],
                                                      accept_incomplete="AC4; rm -rf /"))
    assert code is None and refused["started"] is False and refused["kind"] == "input"
    missing, code = git_cmd(ui, "run-1", approve_body(ui, "run-1", w["tip"]))
    assert code is None and missing["kind"] == "incomplete"
    answer, code = git_cmd(ui, "run-1", approve_body(ui, "run-1", w["tip"],
                                                     accept_incomplete="AC4"))
    assert code == 0, answer
    [approved] = [r for r in read_publication("run-1") if r["event"] == "approved"]
    assert approved["incomplete_accepted"] == ["AC4"]
