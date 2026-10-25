# tests/github/test_approval_matrix.py
# Purpose: Checks that approval acts on exactly the candidate the run's checks and its
#   integrity validation bound: every consumer refuses, for every way the binding can break.
# Used by: pytest (scripts/run_tests.py collects it).
# Two candidates, against real git (a bare repository standing in for GitHub, the REST
#   stand-in answering from its refs): one built in the run (its reviews' scrub_verified
#   records name the commit) and one taken up from the lineage run that built it
#   (candidate_taken_up). Each mutation is applied to the records or to the working copy's
#   git. Then publishing (the Approve tab's open_pr authorization through harness.github.stages,
#   the only publishing path) refuses with the mutation's kind, records no approval, pushes
#   nothing and opens no pull request; candidate_of (through which the stages read the
#   candidate) refuses the same for a record mutation,
#   while a git mutation is caught where the branch is read; the run page, its standing and the Graph's approval card do
#   not offer approval for a record mutation and say why; and reassess.gate_now agrees for
#   the check mutations the gate counted as passed. The control row publishes. The records
#   are synthetic.

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.github import publish as pub
from harness.github.record import read_publication
from harness.record import events, reassess
from harness.workflow import definition as wf
from tests.github.test_taken_up_candidate_publish import BRANCH as TAKEN_BRANCH
from tests.github.test_taken_up_candidate_publish import lineage_world
from tests.support import audit_fixture as af
from tests.support.github_world import FULL, _publish, git

GUARD_MISSING = {"invariant": "pathguard-not-enforced", "detail": "builder: no guard record"}
UNMETERED = {"invariant": "unmetered-spend", "detail": "40,000 tokens charged to no span"}
ROLE = "browser_acceptance"


# Per test, parametrized indirectly with "built" or "taken_up": one dict shape for both
#   candidates (its run, copy, branch, commit, tree, the gate's round and candidate id). For
#   "built" it adds the reviews' scrub_verified records to the github_world run; for
#   "taken_up" it builds lineage_world.
@pytest.fixture
def cand(request, tmp_path):
    if request.param == "built":
        w = request.getfixturevalue("world")
        run = w["run_dir"]
        tree = git(w["copy"], "rev-parse", f"{w['tip']}^{{tree}}")
        rows = _rows(run)
        gi = next(i for i, e in enumerate(rows) if e["event"] == "gate")
        rows[gi:gi] = [{**events.ScrubVerified(
            ticket_id="T-1", round=1, candidate_id="candidate-a", role=r, files_scrubbed=0,
            tokens_checked=4, verified=True, paths_in_scope=1, paths_out_of_scope=0,
            commit=w["tip"], tree=tree).to_record(run.name), "ts": rows[gi]["ts"]}
            for r in ("security_reviewer", "architecture_reviewer")]
        _rewrite(run, rows)
        return {**w, "kind": "built", "commit": w["tip"], "tree": tree, "round": 1,
                "branch": w["wt"].branch, "cid": "candidate-a"}
    w = lineage_world(tmp_path)
    return {**w, "kind": "taken_up", "tip": w["commit"], "round": 7, "branch": TAKEN_BRANCH,
            "cid": "candidate-a-b7"}


# Returns: the records of run's audit log.
def _rows(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# Writes rows as run's audit log without postrun_result records and, with validate, records
#   a fresh integrity validation.
def _rewrite(run: Path, rows: list[dict], *, validate: bool = True) -> None:
    kept = [e for e in rows if e["event"] != "postrun_result"]
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in kept))
    if validate:
        af.validated(run)


# Inserts evs before the gate record. With finding, the gate counts the required browser
#   check as passed; with required, the run's saved workflow requires it.
def _before_gate(c, *evs, finding: bool = False, required: bool = False) -> None:
    run = c["run_dir"]
    rows = _rows(run)
    gi = next(i for i, e in enumerate(rows) if e["event"] == "gate")
    if finding:
        rows[gi]["findings"].insert(0, {"check": f"required_check:{ROLE}", "passed": True,
                                        "detail": f"{ROLE}: passed"})
    if required:
        start = next(e for e in rows if e["event"] == "run_start")
        start["workflow_sha256"] = wf.save(run, {"version": wf.CURRENT, "parameters": {
            "stack": ["implement", "browser-validation"], "agents": {}},
            "slots": [{"id": "browser-acceptance", "role": "browser_acceptance",
                       "authority": "blocking", "profile": "browser-acceptance@1"}]})
    rows[gi:gi] = [{**e.to_record(run.name), "ts": rows[gi]["ts"]} for e in evs]
    _rewrite(run, rows)


# Returns: a blocking browser_acceptance SpecialistChecked record for the candidate (round,
#   revision, candidate id and outcome overridable).
def _check(c, *, revision=None, rnd=None, cid="candidate-a", outcome="passed"):
    return events.SpecialistChecked(
        ticket_id="T-1", round=c["round"] if rnd is None else rnd, stage="acceptance", role=ROLE,
        profile="browser-acceptance@1", revision=c["commit"] if revision is None else revision,
        outcome=outcome, authority="blocking", blocking=False, summary=outcome, candidate_id=cid)


# Returns: a verified architecture_reviewer ScrubVerified record for the candidate naming
#   commit and tree.
def _scrub(c, commit: str, tree: str) -> events.ScrubVerified:
    return events.ScrubVerified(ticket_id="T-1", round=c["round"], candidate_id=c["cid"],
                                role="architecture_reviewer", files_scrubbed=0, tokens_checked=4,
                                verified=True, paths_in_scope=1, paths_out_of_scope=0,
                                commit=commit, tree=tree)


# Changes the validation's gated_candidate record as changed says; old=True keeps only the
#   fields an earlier build recorded (no commit or tree).
def _bound(c, **changed) -> None:
    run = c["run_dir"]
    rows = _rows(run)
    post = next(e for e in rows if e["event"] == "postrun_result")
    g = post["gated_candidate"]
    post["gated_candidate"] = ({k: g[k] for k in ("branch", "diff_sha256", "base_sha")}
                               if changed.get("old") else {**g, **changed})
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in rows))


# Records the integrity validation again with violations.
def _revalidate(c, violations) -> None:
    _rewrite(c["run_dir"], _rows(c["run_dir"]), validate=False)
    af.validated(c["run_dir"], violations)


# Removes the validation and writes an ended heartbeat from a few seconds ago, so integrity
#   validation is pending.
def _pending(c) -> None:
    run = c["run_dir"]
    _rewrite(run, _rows(run), validate=False)
    ts = datetime.fromtimestamp(time.time() - 3, UTC).isoformat()
    (run / "heartbeat.json").write_text(json.dumps({"run_id": run.name, "ts": ts, "ended": True}))


# Makes the run's saved workflow require the browser check, then saves it with slots that
#   cannot be read, so which checks it requires is unknown (never read as "none required").
def _unreadable_definition(c) -> None:
    _before_gate(c, required=True)
    run = c["run_dir"]
    saved = wf.load_saved(run)
    saved["slots"] = "browser-acceptance"
    (run / "workflow.json").unlink()
    rows = _rows(run)
    next(e for e in rows if e["event"] == "run_start")["workflow_sha256"] = wf.save(run, saved)
    _rewrite(run, rows)


# Records another candidate_taken_up with a different diff after the validation, so the
#   candidate read now is not the one it bound. Applies to taken-up candidates only: a built
#   candidate's identity is recorded by its build and gate, which end before any validation.
def _changed_after_validation(c) -> None:
    run = c["run_dir"]
    taken = next(e for e in _rows(run) if e["event"] == "candidate_taken_up")
    af.write(run, events.CandidateTakenUp(**{
        k: v for k, v in {**taken, "diff_sha256": "9" * 64}.items()
        if k in events.CandidateTakenUp.model_fields and k != "ts"}))


# Moves the candidate's branch to a new commit with the same tree (same diff) on the base.
# Returns: the new commit.
def _moved(c) -> str:
    head = git(c["copy"], "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", c["tree"],
               "-p", c["base_sha"], "-m", "not the commit the checks examined")
    git(c["copy"], "update-ref", f"refs/heads/{c['branch']}", head)
    return head


# Returns: a new commit on the base with the base's tree, for an approval that names another
#   commit.
def _other(c) -> str:
    return git(c["copy"], "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree",
               git(c["copy"], "rev-parse", f"{c['base_sha']}^{{tree}}"), "-p", c["base_sha"],
               "-m", "another candidate")


# mutation -> (apply(c) -> tip to approve or None, kind refused, words, reassessed?)
# kind None: the control, published. "git" rows leave the record as it was.
MUTATIONS = {
    "control": (lambda c: None, None, "", False),
    "branch_moved": (_moved, "tree_mismatch", "", "git"),
    "approval_names_another_commit": (_other, "candidate_changed", "", "git"),
    "review_of_another_commit": (
        lambda c: _before_gate(c, _scrub(c, "e" * 40, "f" * 40)), "not_approvable",
        "", False),
    "review_of_another_tree": (
        lambda c: _before_gate(c, _scrub(c, c["commit"], "d" * 40)), "not_approvable",
        "examined another tree", False),
    "required_check_missing": (
        lambda c: _before_gate(c, required=True), "not_approvable",
        "no result on this candidate", False),
    "required_check_of_no_revision": (
        lambda c: _before_gate(c, _check(c, revision=""), finding=True, required=True),
        "not_approvable", "no named revision", True),
    "required_check_of_another_revision": (
        lambda c: _before_gate(c, _check(c, revision="c" * 40), finding=True, required=True),
        "not_approvable", "another revision", True),
    "superseded_rounds_pass": (
        lambda c: _before_gate(c, _check(c, rnd=c["round"] - 1), finding=True, required=True),
        "not_approvable", "no result on this candidate", False),
    "another_candidates_pass": (
        lambda c: _before_gate(c, _check(c, cid="candidate-b"), finding=True, required=True),
        "not_approvable", "no result on this candidate", True),
    "required_check_failed": (
        lambda c: _before_gate(c, _check(c, outcome="failed"), required=True),
        "not_approvable", "failed", False),
    "integrity_failed": (
        lambda c: _revalidate(c, [UNMETERED]),
        "integrity_failed", "", False),
    "integrity_indeterminate": (
        lambda c: _revalidate(c, [GUARD_MISSING]),
        "integrity_indeterminate", "", False),
    "integrity_pending": (_pending, "integrity_pending", "", False),
    "definition_unreadable": (_unreadable_definition, "not_approvable",
                              "does not say which checks it requires", False),
    "recorded_after_validation": (_changed_after_validation, "integrity_indeterminate",
                                  "not the one", False),
    "validated_before_commit_binding": (
        lambda c: _bound(c, old=True), "integrity_indeterminate", "unsupported development version", False),
    "validated_another_commit": (
        lambda c: _bound(c, commit="9" * 40), "integrity_indeterminate", "not the one", False),
    "validated_another_tree": (
        lambda c: _bound(c, tree="9" * 40), "integrity_indeterminate", "not the one", False),
}


# Asserts that the stand-in has no haskap/ branch and no pull request and that no approval
#   is recorded.
def _nothing_pushed(c) -> None:
    assert git(c["bare"], "branch", "--list", "haskap/*") == ""
    assert c["fake"].pulls == []
    assert not [r for r in read_publication(c["run_dir"].name) if r["event"] == "approved"]


# Checks, for each candidate kind and mutation, that the control publishes a final commit of
#   the bound tree on the run's base and that every other mutation is refused with its kind and
#   words by the staged publishing path (nothing pushed); for a record mutation also that candidate_of refuses it, that the run
#   page, standing and Graph offer no approval and say why, and that reassessing the gate
#   agrees for the check mutations.
@pytest.mark.parametrize("cand, mutation", [
    (kind, m) for kind in ("built", "taken_up") for m in MUTATIONS
    if (kind, m) != ("built", "recorded_after_validation")], indirect=["cand"])
def test_no_consumer_approves_a_candidate_its_record_does_not_bind(cand, mutation):
    from harness.ui import reader, run_graph, standing

    c = cand
    apply, kind, words, how = MUTATIONS[mutation]
    tip = apply(c) or c["commit"]
    if kind is None:
        assert pub.candidate_of(c["run_dir"], c["where"]).commit == c["commit"]
        assert _publish(c, tip=tip)["state"] == "published"
        # The final commit pushed holds the bound candidate's tree, on the run's base.
        head = f"refs/heads/haskap/{c['run_dir'].name}"
        assert git(c["bare"], "rev-parse", f"{head}^{{tree}}") == c["tree"]
        assert git(c["bare"], "rev-parse", f"{head}^") == c["base_sha"]
        return

    # Publishing: the Approve tab's open_pr authorization, carried out.
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(c, tip=tip)
    assert exc.value.kind == kind and words in str(exc.value), (exc.value.kind, str(exc.value))
    _nothing_pushed(c)
    if how == "git":
        # The record still binds its commit; the branch read now does not hold it.
        got = pub.candidate_of(c["run_dir"], c["where"])
        assert got.commit == c["commit"]
        assert pub.candidate_diff(got)["matches_run"] is (mutation != "branch_moved")
        return
    with pytest.raises(pub.PublishRefused) as again:
        pub.candidate_of(c["run_dir"], c["where"])
    assert again.value.kind == kind
    if kind.startswith("integrity_") and mutation != "recorded_after_validation":
        # Nothing overrides it; the code stays readable, as the run recorded it.
        assert kind == "integrity_pending" or "approval cannot" in exc.value.recovery
        assert pub.candidate_diff(pub.gated_candidate(c["run_dir"], c["where"]))["matches_run"]

    # The run page, its standing and the Graph's approval card.
    view = reader.live_view(c["run_dir"], destination=FULL)
    assert view["eligibility"]["state"] != "eligible", view["eligibility"]
    assert view["phase"]["action"] != "approve", view["phase"]
    assert view["standing"]["approval"]["state"] not in standing.SUCCESS_APPROVAL
    graph = run_graph.build(c["run_dir"], destination=FULL)
    assert graph["standing"]["approval"]["state"] == view["standing"]["approval"]["state"]
    if kind == "not_approvable" and not how:
        assert view["eligibility"]["state"] == "not_bound"
        assert words in view["eligibility"]["next"], view["eligibility"]["next"]

    # A required check counted passed by the gate, read again.
    changed = (reassess.gate_now(c["run_dir"]) or {}).get("changed") or ()
    assert bool(changed) is bool(how), changed
