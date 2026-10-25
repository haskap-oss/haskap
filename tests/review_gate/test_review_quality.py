# tests/review_gate/test_review_quality.py
# Purpose: Checks the review contract (harness.decide.review_quality and
#   harness.review.blind): which answers count as a review (clauses W, S2, S3, S4),
#   that an invalid answer is kept and retried once on the same model, and that a pass
#   failing twice is incomplete and a block failing twice leaves its slot missing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The contract decides whether an answer can count as a review, not whether the review
# is right. Placeholder answers such as "Test." are the cases it exists for.

from __future__ import annotations

import asyncio
import json

import pytest

from harness.decide.gate import resolve_consensus, reviewer_findings
from harness.decide.review_quality import MIN_CONTENT_WORDS, change_of, invalid_reasons
from harness.models import EvidenceRecord, Exposure, ReviewVerdict, Role, Verdict
from harness.review.blind import InvalidReview, PartialReview, review_branch
from tests.support.reviews import substantive

PATCH = """\
--- a/src/paginate.py
+++ b/src/paginate.py
@@ -1,2 +1,2 @@
 def total_pages(items, per_page):
-    return len(items) // per_page
+    return -(-len(items) // per_page)
"""
CHANGE = change_of(PATCH, ["src/paginate.py"])
GOOD_PASS = ("total_pages now rounds up with ceiling division, so three items at two per "
             "page gives two pages; the new regression test covers exactly that case.")
GOOD_BLOCK = ("total_pages divides by per_page without guarding zero, so an empty page size "
              "raises ZeroDivisionError where the old code did too but callers now rely on it.")


LOOKED = Exposure(tool_calls=1, files_viewed=("/snapshot/candidate-a/src/paginate.py",))


# Returns invalid_reasons for the paginate change with defaults of a good pass that
# looked at the changed file; arguments and `kw` replace them.
def _reasons(verdict="pass", reasoning=GOOD_PASS, checked=("src/paginate.py",),
             exposure=LOOKED, **kw):
    return invalid_reasons(verdict=verdict, reasoning=reasoning, checked=checked,
                           change=CHANGE, exposure=exposure, **kw)


# Returns the clause code of each reason ("W", "S2", ...).
def _clauses(reasons):
    return [r.split(": ")[1] for r in reasons]


# --- Concrete examples: what counts, what does not, and why -------------------
#
# Each row is (verdict, statement, checked, exposure, clauses failed). The
# contract decides whether an answer can count as a review; none of these
# rows says anything about whether the review is right.

EXAMPLES = [
    # A short, precise defect statement is a complete block.
    ("block", "total_pages divides by zero when per_page is 0", (), None, []),
    # A precise block that does not use the file's name is still a block:
    # invalidating it could only relabel a real objection.
    ("block", "Division by zero when the page size is zero.", (), None, []),
    # Vague, but not a placeholder: a block. It costs a round; it approves nothing.
    ("block", "This could break edge cases; reconsider the arithmetic carefully.", (), None,
     []),
    # Placeholders are not reviews, whatever the verdict.
    ("block", "Test.", (), None, ["W"]),
    ("block", "test", (), None, ["W"]),
    ("block", "Broken.", (), None, ["W"]),
    ("pass", "LGTM", ("src/paginate.py",), LOOKED, ["W", "S2"]),
    ("pass", "Looks good to me.", ("src/paginate.py",), LOOKED, ["W", "S2"]),
    # Long and fluent, about nothing in particular: not about this change.
    ("pass", ("I carefully reviewed the whole change and everything is correct and well "
              "structured, with sensible naming throughout."), ("everything",), LOOKED,
     ["S2"]),
    # About the change, but names nothing it checked.
    ("pass", GOOD_PASS, (), LOOKED, ["S3"]),
    # About the change and complete as stated, but nothing shows it looked.
    ("pass", GOOD_PASS, ("src/paginate.py",), Exposure(tool_calls=0), ["S4"]),
    # Activity, but not inspection of the change.
    ("pass", GOOD_PASS, ("src/paginate.py",),
     Exposure(tool_calls=2, commands_observed=2, observed_commands=("ls", "pytest -q")),
     ["S4"]),
    # No record of tool activity at all: never taken as activity.
    ("pass", GOOD_PASS, ("src/paginate.py",), None, ["S4"]),
    # Opened the changed file, or ran a command naming it or a changed name.
    ("pass", GOOD_PASS, ("src/paginate.py",), LOOKED, []),
    ("pass", GOOD_PASS, ("src/paginate.py",),
     Exposure(tool_calls=1, commands_observed=1, observed_commands=("cat src/paginate.py",)),
     []),
    ("pass", GOOD_PASS, ("src/paginate.py",),
     Exposure(tool_calls=1, commands_observed=1,
              observed_commands=("grep -rn per_page src",)), []),
]


# Checks each EXAMPLES row: the clauses an answer fails for its verdict, statement,
# checked files and exposure.
@pytest.mark.parametrize("verdict,statement,checked,exposure,failed", EXAMPLES)
def test_the_contract_on_concrete_examples(verdict, statement, checked, exposure, failed):
    assert _clauses(_reasons(verdict, statement, checked, exposure)) == failed


# Checks that reasons are labelled incomplete (the text) or unobserved (the trace).
def test_each_reason_says_which_kind_of_failure_it_is():
    reasons = _reasons("pass", "LGTM", (), None)
    assert [r.split(":")[0] for r in reasons] == ["incomplete"] * 3 + ["unobserved"]


# Checks that keywords and builtins from the diff are not identifiers of the change,
# while its own names are.
def test_keywords_and_builtins_from_the_diff_do_not_count_as_naming_it():
    change = change_of("+    return len(items)\n", ["x/y.py"])
    assert "return" not in change.identifiers and "len" not in change.identifiers
    assert "items" in change.identifiers


# Checks that the function named in a hunk header counts as an identifier of the
# change.
def test_the_function_a_hunk_sits_in_counts_as_naming_the_change():
    assert "total_pages" in CHANGE.identifiers


# Checks that MIN_CONTENT_WORDS is 3: three content words pass the W clause, two do
# not.
def test_the_placeholder_floor_is_the_documented_one():
    assert MIN_CONTENT_WORDS == 3
    assert _clauses(_reasons("block", "wrong result returned", (), None)) == []
    assert _clauses(_reasons("block", "wrong result", (), None)) == ["W"]


# Checks that a block's claim or findings can make up its statement.
def test_a_blocks_claim_and_findings_count_toward_its_statement():
    assert _reasons("block", "Broken.", (), None, claim=GOOD_BLOCK) == ()
    assert _reasons("block", "Broken.", (), None, findings=[GOOD_BLOCK]) == ()


# Checks that a replayed review's activity is read from the origin run's spans by
# conversation id, and that no recorded activity counts as none.
def test_a_replayed_reviews_activity_is_what_the_resumed_run_recorded(tmp_path):
    from harness.agents.sdk_stages import recorded_activity
    from harness.review.exposure import derive_exposure

    run = tmp_path / "run-o"
    run.mkdir()
    rows = [{"tool_name": "terminal", "tool_input": json.dumps({"command": "cat src/paginate.py"}),
             "tool_output": "def total_pages", "outcome": "ok", "conversation_id": "c1"},
            {"tool_name": "terminal", "tool_input": json.dumps({"command": "ls"}),
             "tool_output": "x", "outcome": "ok", "conversation_id": "other"}]
    (run / "spans.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    found = recorded_activity(tmp_path, "run-o", "c1")
    assert len(found) == 1
    exposure = derive_exposure(found)
    assert _reasons(exposure=exposure) == ()
    assert recorded_activity(tmp_path, "run-o", "c2") == []
    assert _clauses(_reasons(exposure=derive_exposure([]))) == ["S4"]


# --- One retry, then incomplete or missing -----------------------------------


# Returns a scripted reviewer that gives each role the next of `answers` ((verdict,
# text) pairs, the last repeated), and the list of calls it received.
def _script(answers):
    calls: list[dict] = []

    # Scripted reviewer: records the call and returns its next verdict.
    async def reviewer(packet, spec, role, snapshot, candidate, round_no, *, retry_note=""):
        n = sum(1 for c in calls if c["role"] == role)
        calls.append({"role": role, "note": retry_note, "model": spec.model})
        verdict, text = answers[min(n, len(answers) - 1)]
        return ReviewVerdict(
            role=role, verdict=Verdict(verdict), model=spec.model, family="x",
            reasoning=text, checked=tuple(packet.diff.files) if verdict == "pass" else (),
            exposure=Exposure(tool_calls=1, files_viewed=tuple(packet.diff.files)),
            presented_sha256=packet.diff.sha256,
            evidence=EvidenceRecord(claim="", test_path="", command="", observed="",
                                    test_source="") if verdict == "block" else None)
    return reviewer, calls


# Prepares a review_branch run with the scripted reviewer.
# Returns: (run function, calls, recorded invalid reviews, substitutions).
def _review(ticket, build, config, answers):
    reviewer, calls = _script(answers)
    recorded: list[dict] = []
    subs: list[dict] = []

    # Runs review_branch for round 1. Returns: its verdicts.
    def run():
        return asyncio.run(review_branch(
            ticket=ticket, build=build, config=config, reviewer=reviewer, round_no=1,
            snapshot_for=lambda *_: build.worktree_path, on_invalid=recorded.append,
            on_substitution=subs.append))
    return run, calls, recorded, subs


# Checks that a valid answer is asked once per slot with no retry or invalid reasons.
def test_a_review_is_asked_once(ticket, build, config):
    good = substantive(type("P", (), {"diff": build.diff})())["reasoning"]
    run, calls, recorded, _ = _review(ticket, build, config, [("pass", good)])
    verdicts = run()
    assert len(calls) == len(verdicts) == 2 and not recorded
    assert all(v.retry_reasons == () and v.invalid == () for v in verdicts)


# Checks that a placeholder answer is recorded whole and retried once per slot with
# the NOT ACCEPTED note, the good retry is the verdict, and no fallback model is asked.
def test_an_invalid_answer_is_kept_whole_and_retried_once(ticket, build, config):
    good = substantive(type("P", (), {"diff": build.diff})())["reasoning"]
    run, calls, recorded, subs = _review(ticket, build, config, [("pass", "Test."), ("pass", good)])
    verdicts = run()
    assert len(calls) == 4, "each slot: the rejected answer and one retry"
    assert all(v.reasoning == good and v.retry_reasons for v in verdicts)
    retried = [c for c in calls if c["note"]]
    assert len(retried) == 2 and all("NOT ACCEPTED AS A REVIEW" in c["note"] for c in retried)
    assert {r["outcome"] for r in recorded} == {"retried"}
    assert all(r["attempt"] == 1 and r["response"]["reasoning"] == "Test." for r in recorded)
    assert not subs, "a rejected answer is not a model failure; no fallback model is asked"


# Checks that each slot's retry uses the same model.
def test_the_retry_is_the_same_model(ticket, build, config):
    good = substantive(type("P", (), {"diff": build.diff})())["reasoning"]
    run, calls, _, _ = _review(ticket, build, config, [("pass", "test"), ("pass", good)])
    run()
    for role in {c["role"] for c in calls}:
        assert len({c["model"] for c in calls if c["role"] == role}) == 1


# Checks that a pass invalid on both attempts is recorded incomplete, the consensus
# does not approve (incomplete passes, no blocking roles), and the
# test_change_analysis finding fails with a detail.
def test_a_pass_that_fails_twice_is_incomplete_never_an_approval(ticket, build, config):
    run, calls, recorded, _ = _review(ticket, build, config, [("pass", "test")])
    verdicts = run()
    assert len(calls) == 4
    assert all(v.invalid for v in verdicts)
    assert [r["outcome"] for r in recorded].count("incomplete") == 2
    consensus = resolve_consensus(branch=build.branch, verdicts=verdicts)
    assert consensus.approved is False and consensus.blocking_roles == ()
    assert set(consensus.incomplete_pass_roles) == {v.role for v in verdicts}
    findings = {f.check: f for f in reviewer_findings(consensus)}
    assert findings["test_change_analysis"].detail
    assert findings["test_change_analysis"].passed is False


# Checks that a block invalid on both attempts raises PartialReview with the slots
# missing, no fallback, and the consensus fails reviewer coverage.
def test_a_block_that_fails_twice_leaves_the_slot_missing(ticket, build, config):
    run, calls, recorded, subs = _review(ticket, build, config, [("block", "Test.")])
    with pytest.raises(PartialReview) as err:
        run()
    assert all(isinstance(e, InvalidReview) for e in err.value.exceptions)
    assert len(calls) == 4, "twice per slot, and no walk down the fallback chain"
    assert not subs
    assert [r["outcome"] for r in recorded].count("missing") == 2
    consensus = resolve_consensus(branch=build.branch, verdicts=err.value.verdicts,
                                  expected=err.value.expected,
                                  missing_roles=err.value.missing_roles)
    assert consensus.approved is False
    coverage = next(f for f in reviewer_findings(consensus)
                    if f.check == "reviewer_coverage")
    assert coverage.passed is False


# Checks that a BudgetExceeded raised on the retry call propagates out of review_branch.
def test_a_spent_budget_on_the_retry_stops_the_run(ticket, build, config):
    from harness.record.budget import BudgetExceeded

    # Stand-in reviewer: a placeholder pass first, BudgetExceeded on the retry.
    async def reviewer(packet, spec, role, snapshot, candidate, round_no, *, retry_note=""):
        if retry_note:
            raise BudgetExceeded("stage 'review'", 2.0, 1.0, "USD", stage="review")
        return ReviewVerdict(role=role, verdict=Verdict.PASS, model=spec.model, family="x",
                             reasoning="test", presented_sha256=packet.diff.sha256)

    with pytest.raises(BaseException) as err:
        asyncio.run(review_branch(ticket=ticket, build=build, config=config,
                                  reviewer=reviewer, round_no=1,
                                  snapshot_for=lambda *_: build.worktree_path))
    from harness.record.budget import find_budget_error
    assert find_budget_error(err.value) is not None


# Checks that a pass carrying `invalid` reasons is counted as an incomplete pass by
# the consensus.
def test_the_gate_refuses_an_invalid_pass_it_is_handed(build):
    v = ReviewVerdict(role=Role.SECURITY_REVIEWER, verdict=Verdict.PASS, model="m",
                      family="x", reasoning=GOOD_PASS, diff_sha256=build.diff.sha256,
                      invalid=("S4: its tool calls show no changed file viewed",))
    consensus = resolve_consensus(branch="b", verdicts=[v, v.model_copy(
        update={"role": Role.ARCHITECTURE_REVIEWER, "invalid": ()})])
    assert consensus.incomplete_pass_roles == (Role.SECURITY_REVIEWER,)


# --- The record --------------------------------------------------------------


# Checks through run_ticket that the audit log records each rejected answer
# (review_invalid, attempt 1, retried) and the verdicts carry the retry's text and
# reasons.
def test_the_audit_log_keeps_the_rejected_answer_and_the_retry_outcome(config, ticket, tmp_path):
    from harness.models import (
        Approach,
        BuildResult,
        Diff,
        SuiteResults,
        SynthesisDecision,
    )
    from harness.pipeline import Stages, run_ticket
    from harness.record.audit import AuditLog

    diff = Diff(patch=PATCH, files=("src/paginate.py",), lines_changed=2)

    # Stand-in build with the paginate diff, verified.
    async def build(ticket, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id=f"b-{approach.id}", approach_id=approach.id,
            branch=f"harness/run/{approach.id}-{round_no}",
            model="openai/gpt-5.6-terra", family="openai", diff=diff,
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path=str(tmp_path), candidate_id=f"candidate-{approach.id}",
            base_ref="abc", commit_sha="def", efficacy_outcome="verified")

    reviewer, _calls = _script([("pass", "test"), ("pass", GOOD_PASS)])

    # Stand-in synthesizer selecting the first build.
    async def synth(t, builds, outcomes, round_no):
        return SynthesisDecision(action="select", selected_branches=(builds[0].branch,),
                                 rationale="correct")

    # Stand-in escalation returning a text naming the reason.
    async def escalate(reason, ctx):
        return f"escalation: {reason}"

    audit = AuditLog(tmp_path, "run-q")
    asyncio.run(run_ticket(
        ticket=ticket, approaches=[Approach(id="A1", summary="s", tradeoffs="t")],
        config=config, audit=audit, human_approved=True,
        stages=Stages(build=build, review=reviewer, synthesize=synth, escalate=escalate,
                      snapshot_for=lambda *_: tmp_path)))
    entries = [json.loads(x) for x in audit.path.read_text().splitlines()]
    invalid = [e for e in entries if e["event"] == "review_invalid"]
    assert invalid and all(e["attempt"] == 1 and e["outcome"] == "retried" for e in invalid)
    assert all(e["response"]["reasoning"] == "test" and e["reasons"] for e in invalid)
    verdicts = [e for e in entries if e["event"] == "verdict"]
    assert verdicts and all(v["reasoning"] == GOOD_PASS and v["retry_reasons"] for v in verdicts)
