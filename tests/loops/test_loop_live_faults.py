# tests/loops/test_loop_live_faults.py
# Purpose: Checks loop behaviours on the released blueprints with stand-in agents
#   that answer as real models do: abstaining builders, critiques as new input,
#   repeats, relative targets, provenance, citations, confirmations, datasets,
#   seeds, and how judge and gate failures are routed.
# Used by: pytest (scripts/run_tests.py collects it); its helpers are imported by
#   tests/loops/test_loop_closeout.py, tests/loops/test_loop_final_checks.py,
#   tests/ui/test_evidence_labels.py and tests/ui/test_milestone_due_displays.py.
#
# Each section reproduces one shape a loop must handle, for example: a design
# builder that abstains because the task asks for an experiment and a report (its
# code kept outside the repository), so it is sent back with what to commit; a
# critique's blocking issue counts as new input for the revision; repeated
# proposals after a verified best still have that best judged; and a target given
# relative to the baseline is fixed from it before any candidate is scored.

from __future__ import annotations

import json
import re

import pytest

from harness.loop import engine as le
from harness.loop import state
from harness.record.statuses import PUBLISHABLE
from tests.loops.test_loop_workflows_run import (
    FIX,
    _copy,
    _prereg,
    _repo,
    _run,
    _ticket,
)
from tests.support import loop_world as lw

QS = FIX / "quicksort-pivot"
CODE = _copy({"experiment.py": QS / "experiment.py", "analysis.py": QS / "analysis.py"})
ANALYSE = lw.write({"ANALYSIS.md": "analysis.py over the recorded results\n"})
INTERPRET = {"hypotheses": [{"id": "H1", "verdict": "supported"}], "limitations": ["one size"],
             "claims": []}
ACCEPT = json.loads((QS / "critique-accept.json").read_text())
REVISE = {"verdict": "revise", "issues": [{"id": "missing-preregistration", "severity": "blocking",
                                           "detail": "State the seeds of the replication batch."}]}
TMPDIR = ("The ticket asks for an experiment and report with no repository change. The repo is "
          "unchanged. The code is a scratch script in $TMPDIR.")


# Runs the computational-research loop on the quicksort study with the given
# design builds and critiques.
# Returns: (outcome, audit log, agents).
def _science(tmp_path, *, design, critique=(ACCEPT,)):
    repo = lw.make_repo(tmp_path, {"README.md": "Quicksort pivot study\n"})
    agents = lw.Standin(repo, builds={"design": list(design), "analyse": [ANALYSE]},
                        calls={"design": [lw.described(_prereg("nearly-sorted"), "experiment.py")],
                               "critique": list(critique), "interpret": [INTERPRET]})
    out, log = _run(tmp_path, repo, agents, "computational-research", lw.ticket(criteria=()))
    return out, log, agents


# Returns the briefs of the build requests the agents saw in `state_name`.
def _briefs(agents, state_name):
    return [r.brief for r in agents.seen if getattr(r, "state", "") == state_name
            and hasattr(r, "brief")]


# ------------------------------------------------------------------ 1. the abstaining builder

# Checks that a report loop's builders are told their code is the research record
# (not a change to ship, and they run no measurement) with the measurement, dataset
# and seed contracts, while a candidate loop's builders get the measurement
# contract and never the research-record one.
@pytest.mark.parametrize("kind", ["report", "candidate"])
def test_each_loop_kind_s_briefs_state_its_builders_contracts(tmp_path, kind):
    if kind == "candidate":
        repo = lw.make_repo(tmp_path / "opt", OPS)
        t = tmp_path / "opt" / "ticket.md"
        t.write_text(OPS_TICKET.format(target="", target_words=""))
        agents = lw.Standin(repo, builds={"propose": [{0: FAST, 1: NOOP}, {0: NOOP, 1: NOOP}]})
        _run(tmp_path / "opt", repo, agents, "measured-optimization", _ticket(t))
        briefs = _briefs(agents, "propose")
        assert briefs and all("MEASUREMENT CONTRACT" in b for b in briefs)
        assert not any("RESEARCH RECORD" in b for b in briefs)
        return
    repo = lw.make_repo(tmp_path, {"README.md": "Quicksort pivot study\n"})
    asked: list[str] = []
    ask = lw.described(_prereg("nearly-sorted"), "experiment.py")
    agents = lw.Standin(repo, builds={"design": [CODE], "analyse": [ANALYSE]},
                        calls={"design": [lambda req: asked.append(req.message) or ask(req)],
                               "critique": [ACCEPT], "interpret": [INTERPRET]})
    _run(tmp_path, repo, agents, "computational-research", lw.ticket(criteria=()))
    [design] = _briefs(agents, "design")
    assert "RESEARCH RECORD" in design and "not a repository change to ship" in design
    assert "Do not run the study or any measurement yourself" in design
    analyse = _briefs(agents, "analyse")
    assert analyse and "RESEARCH RECORD" in analyse[0]
    assert all("MEASUREMENT CONTRACT" in b for b in [design, *analyse])
    # The design call: the forms a dataset is declared in, where metrics go, and seeds.
    assert asked and "{kind: generated, generator:" in asked[0]
    assert "$HASKAP_OUT/metrics.json" in asked[0]
    assert "SEEDS:" in asked[0] and "HASKAP_SEED per run" in asked[0] and "'{seeds}'" in asked[0]


# Checks that a design builder that abstains is sent back once with what to
# commit, recorded as abstained (not a failed attempt, revision or repeat), and the
# loop then completes.
def test_an_abstaining_builder_is_sent_back_once_with_what_to_commit(tmp_path):
    out, log, agents = _science(tmp_path, design=[lw.abstaining(TMPDIR), CODE])
    briefs = _briefs(agents, "design")
    assert len(briefs) == 2
    assert "SENT BACK" not in briefs[0] and "SENT BACK" in briefs[1]
    assert "$TMPDIR" in briefs[1] and "research record" in briefs[1]
    assert len(lw.lines(log, "repair_requested")) == 1
    doc = state.latest(log.dir)
    # Not a failed design attempt, not a revision, not a repeat.
    assert [a["outcome"] for a in doc["attempts"] if a["state"] == "design"][:1] == ["abstained"]
    assert doc["bounds"]["used"].get("design_revisions", 0) == 0
    assert not [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "repeat_no_change"]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed" and out.status == "awaiting_review"


# Checks that a builder that abstains again is diagnosed and blocked without a
# critique being asked, and the status is not publishable.
def test_a_builder_that_abstains_again_stops_the_loop_without_a_critique_of_nothing(tmp_path):
    out, log, agents = _science(tmp_path, design=[lw.abstaining(TMPDIR)])
    assert ("call", "critique") not in agents.made
    path = [(d["from_state"], d["to_state"]) for d in lw.lines(log, "loop_decision")]
    assert path[:2] == [("design", "diagnose"), ("diagnose", "blocked")], path
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker" and "would not commit" in end["detail"]
    assert out.status not in PUBLISHABLE


# Checks that no outcome of a loop producing no candidate maps to a publishable
# status, whatever the gate and approval.
def test_a_report_loop_never_ends_in_a_publishable_status():
    for kind in ("completed", "negative_result", "resources_exhausted", "target_unmet",
                 "external_blocker"):
        for gate in (True, False, None):
            for approved in (True, False):
                status, _ = le.status_of(kind, produces_candidate=False, gate_passed=gate,
                                         human_approved=approved)
                assert status not in PUBLISHABLE, (kind, gate, approved, status)


# ------------------------------------------------------------------ 2. a critique is new input

# Checks that a critique's blocking issue reaches the revision's brief and gives it
# a new inputs fingerprint, so it is not a repeat.
def test_a_critique_s_blocking_issue_makes_the_revision_a_new_attempt(tmp_path):
    out, log, agents = _science(tmp_path, design=[CODE, CODE], critique=(REVISE, ACCEPT))
    assert not [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "repeat_no_change"]
    briefs = _briefs(agents, "design")
    assert len(briefs) == 2 and "State the seeds of the replication batch." in briefs[1]
    doc = state.latest(log.dir)
    fps = [a["inputs_fingerprint"] for a in doc["attempts"] if a["state"] == "design"
           and a.get("inputs_fingerprint")]
    assert len(set(fps)) == 2, doc["attempts"]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed" and out.status == "awaiting_review"


# Checks that critique feedback is compared as content: the same issue with other
# record refs and ids is the same input, and different words are new input.
def test_the_same_critique_again_is_not_new_input(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    e = le.Engine.__new__(le.Engine)
    e.doc = {"facts": {"critique": {"verdict": "revise", "issues": [
        {"severity": "blocking", "detail": "A1 failed: see rec:state/v000002.json#/attempts/0"}]}}}
    one = le.Engine._feedback(e)
    e.doc["facts"]["critique"]["issues"][0]["detail"] = "A3 failed: see rec:state/v000005.json#/attempts/2"
    assert le.Engine._feedback(e) == one
    e.doc["facts"]["critique"]["issues"][0]["detail"] = "State the seeds."
    assert le.Engine._feedback(e) != one
    del repo


# ------------------------------------------------------------------ 4. a repeat never skips the judge

# A deterministic evaluator (an operation count, not a time): the outcome does
# not depend on how loaded the machine is.
OPS = {
    "ops.py": "def cost():\n    return sum(1 for _ in range(1000))\n",
    "bench/__init__.py": "",
    "bench/evaluate.py": (
        "import json, os, sys\n"
        "sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n"
        "import ops\n"
        "json.dump({'ops': ops.cost(), 'correct': 1.0},\n"
        "          open(os.path.join(os.environ.get('HASKAP_OUT', '.'), 'metrics.json'), 'w'))\n"),
    "tests/__init__.py": "",
    "tests/test_ops.py": "import ops\n\n\ndef test_cost_is_counted():\n    assert ops.cost() > 0\n",
}
FAST = lw.write({"ops.py": "def cost():\n    return 10\n"})
NOOP = lw.write({"NOTES.md": "tried another loop shape: no faster\n"})   # proposes nothing better
OPS_TICKET = """# T-OPS: cost() in ops.py counts 1000 operations; make it cheaper.

<!-- haskap-ticket v2 -->

## Problem

cost() in ops.py counts 1000 operations; make it cheaper on the fixed evaluator.

## Expected files

- ops.py

## Protected files

- bench/evaluate.py
- bench/__init__.py
- tests/test_ops.py

## Definition of done

1. tests/test_ops.py passes. 2. bench/evaluate.py reports fewer operations.

## Acceptance criteria

- AC1: cost() stays positive on tests/test_ops.py
- AC2: the fixed evaluator reports fewer operations{target_words}

## Evaluator

- command: python bench/evaluate.py
- metric: ops
- direction: min
{target}- repeats: 3
- files: bench/evaluate.py, bench/__init__.py
- tests: tests/test_ops.py

## Notes

(none)
"""


# Runs the measured-optimization loop on the OPS world with the given proposals and
# optional target lines.
# Returns: (outcome, audit log, ticket).
def _ops(tmp_path, builds, *, target="", target_words=""):
    repo = lw.make_repo(tmp_path, OPS)
    t = tmp_path / "ticket.md"
    t.write_text(OPS_TICKET.format(target=target, target_words=target_words))
    ticket = _ticket(t)
    agents = lw.Standin(repo, builds={"propose": builds})
    out, log = _run(tmp_path, repo, agents, "measured-optimization", ticket)
    return out, log, ticket


# Checks that when later proposals repeat, the verified best is still judged, the
# loop completes without a target, and no version is scored past its repeats.
def test_repeated_proposals_after_a_verified_best_still_have_it_judged(tmp_path):
    out, log, ticket = _ops(tmp_path, [{0: FAST, 1: NOOP}, {0: NOOP, 1: NOOP}])
    findings = [x["detail"] for x in lw.lines(log, "ledger_finding")
                if x["detector"] == "repeat_no_change"]
    assert findings, "the scenario: later proposals repeat"
    # The judge ran on the best: its completeness report names it.
    best = state.latest(log.dir)["artifacts"]["best"]
    assert best["verified_by"] == "haskap:measure"
    assert [c for c in lw.lines(log, "completeness") if c["candidate_id"] == best["candidate_id"]]
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end
    assert "No target was set" in end["detail"]
    assert out.status == "awaiting_approval"
    # Nothing new was built: no version was scored twice.
    per = {}
    for m in state.latest(log.dir)["measurements"]:
        if m["purpose"] == "candidate" and m["command_id"] != "tests":
            per[m["candidate_id"]] = per.get(m["candidate_id"], 0) + 1
    assert per and max(per.values()) <= ticket.evaluator.repeats, per


# ------------------------------------------------------------------ 5. a target relative to the baseline

# Checks that target_ratio is turned into a target from the baseline before the
# first candidate measurement, kept unchanged, and decides completed or
# target_unmet.
@pytest.mark.parametrize("ratio, kind", [(5, "completed"), (1000, "target_unmet")])
def test_a_relative_target_is_fixed_from_the_baseline_before_any_candidate_is_scored(
        tmp_path, ratio, kind):
    out, log, ticket = _ops(tmp_path, [{0: FAST, 1: NOOP}, {0: NOOP, 1: NOOP}],
                            target=f"- target_ratio: {ratio}\n",
                            target_words=f", at most a {ratio}th of the baseline")
    assert ticket.evaluator.target is None and ticket.evaluator.target_ratio == ratio
    [fixed] = lw.lines(log, "loop_target_set")
    assert fixed["baseline"] == 1000 and fixed["target"] == pytest.approx(1000 / ratio)
    # Fixed before the first candidate was measured, and never moved.
    audit = [json.loads(x) for x in (log.dir / "audit.jsonl").read_text().splitlines()]
    at = next(i for i, e in enumerate(audit) if e["event"] == "loop_target_set")
    first = next(i for i, e in enumerate(audit) if e["event"] == "measurement"
                 and e["purpose"] == "candidate")
    assert at < first
    assert state.latest(log.dir)["facts"]["target"]["value"] == fixed["target"]
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == kind, end
    assert out.status == ("awaiting_approval" if kind == "completed" else "target_unmet")


# Checks that target_ratio parses and renders in the ticket, cannot be combined
# with target, and must be above 1.
def test_a_ratio_reads_and_writes_in_the_ticket_and_excludes_an_absolute_target():
    from harness.decide import ticket_doc
    from harness.models import EvaluatorSpec

    ev = ticket_doc.evaluator("- command: python b.py\n- metric: seconds\n- target_ratio: 5\n")
    assert ev.target_ratio == 5 and ev.target is None
    assert "- target_ratio: 5" in ticket_doc._evaluator_section(ev)
    with pytest.raises(ticket_doc.TicketDocError):
        ticket_doc.evaluator("- command: c\n- metric: s\n- target: 1\n- target_ratio: 5\n")
    with pytest.raises(ValueError):
        EvaluatorSpec(command="c", metric="s", target_ratio=0.5)
    assert re.search("target_ratio", ticket_doc._evaluator_section(ev))


# ------------------------------------------------------------------ 6. provenance names who answered

# Checks on the real chain path with provider stand-ins that when the Evaluator's
# primary shares the work's family and is skipped, the result names the model,
# route and family that answered, and nothing was posted to OpenAI.
def test_an_evaluation_names_the_model_that_answered_not_the_chain_s_primary(
        tmp_path, config, monkeypatch):
    import asyncio

    from harness.agents import chain as chain_mod
    from harness.loop import calls
    from harness.runtime import provider_keys
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import policy
    from tests.execution.test_chain_execution import GPT, SONNET
    from tests.support import chain_world as cw
    from tests.support import provider_standin

    apis = cw.Apis(monkeypatch)
    try:
        provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
        provider_keys.save("openai", provider_standin.GOOD["openai"])
        w = cw.ChainWorld(tmp_path, config, cw.definition({"evaluator": cw.agent(
            "evaluator", cw.entry("openai", GPT), cw.entry("anthropic", SONNET))}), monkeypatch)
        apis.default["anthropic"] = {"tool": "finish", "args": {
            "message": "critiqued", "verdict": "accept", "issues": []}}

        # Stand-in team whose every role uses the chain world's GPT spec.
        class Team:
            # Returns a stand-in role spec with the GPT model.
            def get(self, role):
                return type("S", (), {"model": w.spec(GPT)})()

        agents = calls.SdkAgents(ticket=lw.ticket(), config=w.config, config_path=cw.CONFIG,
                                 run_id=w.run_id, resumed_from="", audit=w.audit, ledger=w.ledger,
                                 tracer=w.tracer, stages=None, team=Team(), roles={})

        # Makes the evaluator call under the run's billing through the egress proxy.
        # Returns: the call result.
        async def go():
            tok = policy.BILLING.set(w.billing)
            try:
                with proxy_mod.egress(runs_root=w.root, run_id=w.run_id, ledger=w.ledger):
                    return await agents.call(calls.CallRequest(
                        agent="evaluator", role="evaluator", schema="CritiqueOut", message="m",
                        identity="i", state="critique", iteration=0, families=("openai",),
                        slot="evaluator"))
            finally:
                policy.BILLING.reset(tok)

        res = asyncio.run(go())
    finally:
        apis.close()
    assert res.output is not None and res.output.verdict == "accept", res.error
    assert apis_posts_to_openai(w) == []
    assert (res.model, res.route) == (SONNET, "anthropic"), (res.model, res.route)
    assert res.family == "anthropic"
    skipped = [t for t in w.transitions() if t.get("outcome") == "skipped"
               or (t.get("cause") or {}).get("code") == "independence"]
    assert skipped and chain_mod.CANDIDATE_FAMILIES.get() is None


# Returns the chain world's route calls that went to OpenAI.
def apis_posts_to_openai(w) -> list:
    return [r for r in w.route_calls() if r[0] == "openai"]


# Checks that who verified the critique and interpretation is recorded as
# evaluator:<agent>@<the model that answered>.
def test_the_ledger_names_the_answering_model(tmp_path):
    _out, log, _agents = _science(tmp_path, design=[CODE])
    doc = state.latest(log.dir)
    assert doc["facts"]["critique"]["by"].endswith("@standin-model")
    assert doc["facts"]["interpretation_by"].endswith("@standin-model")


# ------------------------------------------------------------------ 7. citations with a line locator

# Checks that a repository file cited with a line locator (:6, :6-8, #L6, #L6-L8)
# is its source, the locator kept with the claim and the quote still checked, and
# helpers are told the accepted forms.
@pytest.mark.parametrize("suffix", [":6", ":6-8", "#L6", "#L6-L8"])
def test_a_repository_page_cited_with_its_line_is_its_source(tmp_path, suffix):
    from tests.loops.test_loop_workflows_run import _run as run_

    f = FIX / "research-site"
    ans = {k: json.loads((f / "answers" / f"{k}.json").read_text())
           for k in ("questions", "findings", "support", "report")}
    pages = json.loads((f / "expected.json").read_text())["pages"]
    repo = lw.make_repo(tmp_path, {"README.md": "Lumen readers\n", **{
        f"docs/{name}": (f / "pages" / name).read_text() for name in pages.values()}})
    findings = json.loads(json.dumps(ans["findings"]))
    for q in findings.values():
        for c in q["claims"]:
            c["source_id"] = f"docs/{pages[c['source_id']]}{suffix}"
    briefs = []

    # Records the brief and returns the fixture findings for its question.
    def helper(req):
        briefs.append(req.message)
        return findings[re.search(r"Question (Q\d+)", req.message).group(1)]

    agents = lw.Standin(repo, calls={"decompose": [ans["questions"]], "investigate": [helper],
                                     "follow_up": [helper], "support": [ans["support"]],
                                     "synthesize": [ans["report"]]})
    out, log = run_(tmp_path, repo, agents, "evidence-research",
                    lw.ticket(criteria=("The report answers each question from verified sources",)))
    exp = json.loads((f / "expected.json").read_text())
    claims = state.latest(log.dir)["facts"]["claims"]
    assert set(exp["verified_claims"]) <= {c for c, v in claims.items() if v["verified"]}
    assert claims["Q3-2"]["verified"] is False                       # a fabricated quote still fails
    one = claims[exp["verified_claims"][0]]
    assert one["source_id"].startswith("docs/") and one["cited_as"].endswith(suffix)
    assert one["locator"].startswith("L6")
    assert not [x for x in lw.lines(log, "ledger_finding") if "is not a recorded source" in x["detail"]]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == exp["outcome"] and out.status == "awaiting_review"
    # The helpers were told the forms accepted.
    assert briefs and all("docs/spec.html:6-9" in b for b in briefs)


# ------------------------------------------------------------------ 8. Haskap's own gaps are never the owner's

# Checks that diagnose() names a Haskap tool defect before missing input, and a
# quota stop first.
def test_the_diagnosis_order_puts_haskap_s_own_gaps_before_the_owner_s_input():
    from harness.loop import detectors as d

    both = d.Signals(run_outputs=["no command"], missing_inputs=["dataset x"],
                     failure_texts=["Traceback\nModuleNotFoundError: No module named 'numpy'"])
    assert d.diagnose(both)[0] == "tool_defect"
    assert d.diagnose(d.Signals(missing_inputs=["dataset x"]))[0] == "missing_context"
    assert d.diagnose(d.Signals(limit_stop=True, run_outputs=["x"]))[0] == "quota"


# ------------------------------------------------------------------ 9. confirmation, no-progress cycles

# Runs the readme-rubric quality-refinement loop with the given builds and calls.
# Returns: (outcome, audit log, agents).
def _refinement(tmp_path, *, builds, calls, conversation_ids=True):
    f = FIX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    agents = lw.Standin(repo, builds=builds, calls=calls, conversation_ids=conversation_ids)
    out, log = _run(tmp_path, repo, agents, "quality-refinement", _ticket(f / "ticket.md"))
    return out, log, agents


# Returns a stand-in build writing README.md from a fixture version.
def _readme(name):
    return _copy({"README.md": FIX / "readme-rubric" / "versions" / name})


# Returns a fixture Evaluator answer by name.
def _evaluation(name):
    return json.loads((FIX / "readme-rubric" / "evaluations" / f"{name}.json").read_text())


# Checks that a confirmation passes on the plan path with no conversation ids
# (separate evaluation calls recorded by Haskap), each shown the version it judged.
def test_a_confirmation_needs_no_conversation_id(tmp_path):
    _out, log, agents = _refinement(
        tmp_path, conversation_ids=False,
        builds={"produce": [_readme("README-v2.md")]},
        calls={"score": [_evaluation("v2")], "confirm": [_evaluation("v2-confirm")]})
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end
    evaluations = [m for m in agents.made if m[1] in ("score", "confirm")]
    assert evaluations == [("call", "score"), ("call", "confirm")], agents.made
    # Each evaluation was shown the version it judged, and the record names it.
    best = state.latest(log.dir)["artifacts"]["best"]["commit"]
    shown = [c["commit"] for c in lw.lines(log, "context_supplied") if c["role"] == "evaluator"]
    assert shown and set(shown) == {best}, shown


# Checks that a revision committing the same tree is sent back once and then the
# loop stops, without scoring the unchanged version again.
def test_a_revision_that_changes_nothing_is_not_evaluated_again(tmp_path):
    out, log, agents = _refinement(
        tmp_path,
        builds={"produce": [_readme("README-v2.md")], "revise": [_readme("README-v2.md")]},
        calls={"score": [_evaluation("v2")], "confirm": [_evaluation("v1")]})
    evaluations = [m for m in agents.made if m[1] in ("score", "confirm")]
    assert evaluations == [("call", "score"), ("call", "confirm")], agents.made
    assert [m for m in agents.made if m == ("build", "revise")] == [("build", "revise")] * 2
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "resources_exhausted" and out.status != "awaiting_approval", end


# Checks that a plan call's conversation id is the conversation's id, unless the
# call already names one.
def test_a_plan_call_s_identity_comes_from_its_conversation():
    import uuid

    from harness.loop import calls

    key = uuid.uuid4()
    conv = type("PlanConversation", (), {"id": key, "usage": {"requests": 7}})()
    assert calls._conversation_id([], conv) == key.hex
    assert calls._conversation_id(["call-1"], conv) == "call-1"


# ------------------------------------------------------------------ 10. the task check on the loop path

# Checks that a loop task whose evaluator files are unprotected and that names
# nothing to change is refused as ticket_invalid before any call.
def test_a_loop_task_that_fails_the_task_check_does_no_work(tmp_path):
    from harness.models import EvaluatorSpec

    repo = lw.make_repo(tmp_path, OPS)
    t = lw.ticket(criteria=("cheaper",), evaluator=EvaluatorSpec(
        command="python bench/evaluate.py", metric="ops", files=("bench/evaluate.py",)))
    agents = lw.Standin(repo, builds={"propose": [{0: FAST, 1: NOOP}]})
    out, log = _run(tmp_path, repo, agents, "measured-optimization", t)
    assert out.status == "ticket_invalid" and agents.made == []
    [rej] = lw.lines(log, "ticket_rejected")
    checks = {p["check"] for p in rej["problems"]}
    assert "scope" in checks and any("evaluator" in c or "protect" in c for c in checks), checks
    assert not lw.lines(log, "loop_started")


# Checks that every evaluator context record, fresh sessions included, names the
# commit it was shown.
def test_every_evaluation_record_names_the_commit_it_was_shown(tmp_path):
    _out, log, _agents = _refinement(
        tmp_path,
        builds={"produce": [_readme("README-v1.md")],
                "revise": [_readme("README-generic.md"), _readme("README-v2.md")]},
        calls={"score": [_evaluation("v1"), _evaluation("generic"), _evaluation("v2")],
               "confirm": [_evaluation("v2-confirm")]})
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    evals = [c for c in lw.lines(log, "context_supplied") if c["role"] == "evaluator"]
    assert len(evals) >= 4 and all(c["commit"] for c in evals), evals
    assert lw.lines(log, "session_continued"), "the fresh-session path was exercised"


# ------------------------------------------------------------------ rubric-scored builds

# Runs the readme-rubric refinement with WithBuild agents carrying `suite`.
# Returns: (outcome, audit log).
def _refined(tmp_path, suite):
    from tests.loops.test_loop_report_builds import WithBuild

    f = FIX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    agents = WithBuild(repo, suite=suite, efficacy="unverified",
                       builds={"produce": [_readme("README-v1.md")],
                               "revise": [_readme("README-generic.md"), _readme("README-v2.md")]},
                       calls={"score": [_evaluation("v1"), _evaluation("generic"), _evaluation("v2")],
                              "confirm": [_evaluation("v2-confirm")]})
    out, log = _run(tmp_path, repo, agents, "quality-refinement", _ticket(f / "ticket.md"))
    return out, log


# Returns SuiteResults that passed under "pytest"; keyword arguments override.
def _suite(**kw):
    from harness.models import SuiteResults

    return SuiteResults(**{"passed": True, "command": "pytest", "summary": "", **kw})


# Checks that every rubric-scored build records the revert-and-rerun as not
# applying (loop_measured, protected rubric) and the loop completes.
def test_a_rubric_scored_version_is_not_held_to_the_regression_check(tmp_path):
    out, log = _refined(tmp_path, _suite(passed=False, collected_nothing=True))
    builds = {b["branch"] for b in lw.lines(log, "build")} if lw.lines(log, "build") else set()
    ex = lw.lines(log, "efficacy_exempted")
    assert len(ex) == 3 and {e["reason"] for e in ex} == {"loop_measured"}, ex
    assert all("protected rubric" in e["detail"] and e["tests_not_required"] for e in ex)
    assert not builds or builds <= {e["branch"] for e in ex}
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    assert out.status == "awaiting_approval"


# Checks that a rubric-scored version's own failing tests still count and keep it
# from approval.
def test_a_rubric_scored_version_s_own_failing_tests_still_count(tmp_path):
    out, log = _refined(tmp_path, _suite(passed=False, failing_tests=("tests/test_docs.py::t",)))
    ex = lw.lines(log, "efficacy_exempted")
    assert ex and all("failed and count" in e["detail"] and not e["tests_not_required"] for e in ex)
    assert out.status != "awaiting_approval", out.status


# ------------------------------------------------------------------ 13-14. datasets and commands

# Two argv shapes a design may give for the same command: through sh -c, and plain.
LIVE_SH = ["sh", "-c", "python research/experiment.py initial --out \"$HASKAP_OUT/metrics.json\""]
LIVE_ARGV = ["python", "research/experiment.py", "initial", "--out", "$HASKAP_OUT/metrics.json"]
LIVE_DATASET = {"license": "", "source": "synthetic",
                "path": "generated in-process: random.Random(seed).randint(0,999999) x 2000, seeds "
                        "1000-1019 (initial) and 2000-2019 (replication)"}
EXPERIMENT = '''import json, os, random, sys
def make_input(seed):
    return [random.Random(seed).randint(0, 999999) for _ in range(50)]
def main():
    data = make_input(int(os.environ.get("HASKAP_SEED") or 0))
    out = sys.argv[sys.argv.index("--out") + 1]
    json.dump({"ratio": 0.4 if data else 1.0}, open(out, "w"))
main()
'''


# Checks that _argv_files finds the files a command runs or reads (through sh -c,
# cd, and --option=value forms) and not its outputs.
def test_the_commands_a_design_runs_are_read_as_a_shell_reads_them():
    from harness.loop.engine import _argv_files

    assert _argv_files(LIVE_SH) == ["research/experiment.py"]
    assert _argv_files(LIVE_ARGV) == ["research/experiment.py"]
    # An output named positionally is still an output, not a file to find.
    assert _argv_files(["python", "research/experiment.py", "$HASKAP_OUT/metrics.json"]) \
        == ["research/experiment.py"]
    assert _argv_files(["python3", "exp/qs.py", "--seeds", "{seeds}", "-o", "out/x.json",
                        "--output=res.json", "--data=data/in.csv"]) == ["exp/qs.py", "data/in.csv"]
    assert _argv_files(["bash", "-c", "cd research && python ./run.py"]) == ["run.py"]


# Checks that $HASKAP_OUT and ${HASKAP_SEED} expand in a plain argv.
def test_haskap_out_in_a_plain_argv_is_the_measurement_s_output_directory():
    from harness.loop.measure import _expand

    vals = {"HASKAP_OUT": "/tmp/m/out", "HASKAP_SEED": "7"}
    assert _expand("$HASKAP_OUT/metrics.json", vals) == "/tmp/m/out/metrics.json"
    assert _expand("${HASKAP_SEED}", vals) == "7"


# Returns the nearly-sorted preregistration with the given datasets, `argv` for
# every condition and no analysis command.
def _prereg_with(datasets, argv):
    pre = _prereg("nearly-sorted")
    pre["datasets"] = datasets
    for c in pre["protocol"]["conditions"]:
        c["argv"] = list(argv)
    pre["analysis_argv"] = []
    return pre


# Runs the computational-research loop with a seeded experiment script and a
# preregistration using `datasets` and `argv`.
# Returns: (outcome, audit log).
def _synthetic(tmp_path, datasets, argv=LIVE_ARGV):
    repo = lw.make_repo(tmp_path, {"README.md": "Quicksort pivot study\n"})
    agents = lw.Standin(repo, builds={"design": [lw.write({"research/experiment.py": EXPERIMENT})],
                                      "analyse": [ANALYSE]},
                        calls={"design": [lambda req: _prereg_with(datasets, argv)],
                               "critique": [ACCEPT], "interpret": [INTERPRET]})
    out, log = _run(tmp_path, repo, agents, "computational-research", lw.ticket(criteria=()))
    return out, log


# Checks that generated data (declared with a generator, or described in words)
# is within the envelope and measured; a declared generator is frozen with the
# protocol, a described one is a "names no generator" finding.
@pytest.mark.parametrize("dataset", [
    {"kind": "generated", "generator": "research/experiment.py:make_input", "source": "synthetic"},
    LIVE_DATASET,
])
def test_generated_data_is_valid_and_never_beyond_the_envelope(tmp_path, dataset):
    _out, log = _synthetic(tmp_path, [dataset])
    path = [(d["from_state"], d["to_state"]) for d in lw.lines(log, "loop_decision")]
    assert ("freeze", "experiment") in path and ("freeze", "beyond_envelope") not in path, path
    findings = [f["detail"] for f in lw.lines(log, "ledger_finding")]
    assert not [d for d in findings if "not in commit" in d], findings
    ms = [m for m in lw.lines(log, "measurement") if m["purpose"] == "candidate"]
    assert ms and all(m["exit_code"] == 0 and m["metrics"].get("ratio") == 0.4 for m in ms), ms
    if dataset.get("kind") == "generated":
        # The generator is frozen with the protocol.
        assert "research/experiment.py" in state.latest(log.dir)["protected"]["paths"]
    else:
        assert any("names no generator" in d for d in findings), findings


# Checks that a generator not in the commit is a finding, not beyond the envelope.
def test_a_generated_dataset_whose_generator_is_not_committed_is_a_finding_not_an_envelope(tmp_path):
    _out, log = _synthetic(tmp_path, [{"kind": "generated", "generator": "research/gen.py:make"}])
    findings = [f["detail"] for f in lw.lines(log, "ledger_finding")]
    assert any("research/gen.py" in d for d in findings), findings
    assert ("freeze", "beyond_envelope") not in [(d["from_state"], d["to_state"])
                                                  for d in lw.lines(log, "loop_decision")]


# Checks that a missing dataset file ends as an external blocker naming it.
def test_a_dataset_file_that_is_not_there_is_still_beyond_the_envelope(tmp_path):
    _out, log = _synthetic(tmp_path, [{"kind": "file", "path": "data/huge.csv"}])
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker" and "data/huge.csv" in end["detail"], end


# ------------------------------------------------------------------ 15. a judge failure after the target

# Checks that a met and re-measured target whose judge fails on an unevidenced
# criterion is diagnosed, not reported target_unmet, and the outcome names the
# criterion.
def test_a_judge_failure_after_the_target_is_met_is_not_target_not_reached(tmp_path):
    repo = lw.make_repo(tmp_path, OPS)
    t = tmp_path / "ticket.md"
    t.write_text(OPS_TICKET.format(target="- target_ratio: 5\n", target_words=", a fifth of the baseline")
                 .replace("## Evaluator", "- AC3: the change log explains the cheaper count\n\n## Evaluator"))
    ticket = _ticket(t)
    agents = lw.Standin(repo, builds={"propose": [{0: FAST, 1: NOOP}]})
    out, log = _run(tmp_path, repo, agents, "measured-optimization", ticket)
    doc = state.latest(log.dir)
    assert doc["facts"]["target_met"] is True
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] in ("resources_exhausted", "external_blocker"), end
    assert "target was met" in end["detail"] and "AC3" in end["detail"], end
    assert out.status != "target_unmet"
    path = [(d["from_state"], d["to_state"]) for d in lw.lines(log, "loop_decision")]
    assert ("judge", "diagnose") in path and ("judge", "unmet") not in path, path


# ------------------------------------------------------------------ 16. metrics printed, not written

QS_EXPERIMENT = (QS / "experiment.py").read_text()
# The experiment with its numbers printed and no metrics.json written.
PRINTING = QS_EXPERIMENT.replace('    (out / "raw.json").write_text(json.dumps(rows, indent=1) + "\\n")\n', "") \
    .replace('(out / "metrics.json").write_text(', "print(")
assert PRINTING != QS_EXPERIMENT and "metrics.json\").write_text" not in PRINTING


# Checks that code that printed its numbers but wrote no metrics.json gives
# findings naming the measurements concerned.
def test_metrics_printed_not_written_are_a_finding_never_a_silent_empty_measurement(tmp_path):
    printing = _copy({"analysis.py": QS / "analysis.py"})

    # Stand-in design build: writes the analysis and the printing experiment.
    def design(wt, req):
        printing(wt, req)
        (wt / "experiment.py").write_text(PRINTING)

    _out, log, _ = _science(tmp_path, design=[design])
    findings = [f["detail"] for f in lw.lines(log, "ledger_finding")]
    said = [d for d in findings if "printed metrics but wrote none to $HASKAP_OUT/metrics.json" in d]
    assert said and all(re.search(r"\(m\d+-[0-9a-f]+", d) for d in said), findings


# ------------------------------------------------------------------ 17. a judge's blocking findings reach the repair

# Checks that after the final judge blocks on a review finding, the repair request
# names that finding and the revision's brief carries it.
def test_a_repair_after_the_judge_carries_what_blocked(tmp_path):
    from harness.loop import engine as le_
    from harness.loop.judge import Verdict

    calls_ = []

    # Stand-in judge: blocks on a review finding the first time, then passes.
    async def judge_fn(**kw):
        calls_.append(kw)
        comp = {"criteria": [{"id": "AC1", "status": "covered", "verified_by": "haskap:measure",
                              "evidence": [{"kind": "measure", "ref": "rec:loop/measurements"}]}],
                "complete": True, "incomplete": [],
                "acceptance": {}}
        if len(calls_) == 1:
            return Verdict(completeness=comp, gate_passed=False, gate_failures=["review"],
                           blocking=[("the architecture_reviewer review blocked: tests/test_readme.py "
                                      "is outside AC5's scope (its witness reproduced)")], reviewed=True)
        return Verdict(completeness=comp, gate_passed=True, gate_failures=[], reviewed=True)

    f = FIX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    agents = lw.Standin(repo, builds={"produce": [_readme("README-v2.md")],
                                      "revise": [_readme("README-v1.md")]},
                        calls={"score": [_evaluation("v2")], "confirm": [_evaluation("v2-confirm")]})
    from tests.loops.test_loop_workflows_run import _phase

    asyncio_run = __import__("asyncio").run
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-t1")
    agents.run_dir = runs / "run-t1"
    asyncio_run(le_.run(ticket=_ticket(f / "ticket.md"), config=lw.Config(repo),
                        config_path=tmp_path / "c.yaml", stages=None, audit=log, run_id="run-t1",
                        agents=agents, phases=[_phase("quality-refinement")], judge_fn=judge_fn))
    reps = lw.lines(log, "repair_requested")
    assert reps and all(r["finding_ids"] for r in reps), reps
    blocked = next(f["finding_id"] for f in lw.lines(log, "ledger_finding")
                   if "outside AC5's scope" in f["detail"])
    assert blocked in reps[0]["finding_ids"]
    revise = [r for r in agents.seen if getattr(r, "state", "") == "revise" and hasattr(r, "brief")]
    assert revise and "tests/test_readme.py is outside AC5's scope" in revise[0].brief


# ------------------------------------------------------------------ 18. causes and outcomes

# Checks, from each workflow's diagnose state with every bound used, that tool
# defect, environment and missing context end as external_blocker, while model
# output and strategy never do.
@pytest.mark.parametrize("bid", ["computational-research", "evidence-research", "long-horizon",
                                 "measured-optimization", "quality-refinement"])
def test_a_stall_s_cause_decides_the_outcome_as_design_1_7_says(bid):
    from tests.loops.test_loop_workflows_run import _phase

    ph = _phase(bid)
    spec_ = ph.spec
    assert "diagnose" in spec_.states, bid
    for cause, want_blocked in (("tool_defect", True), ("environment", True), ("missing_context", True),
                                ("model_output", False), ("strategy", False)):
        doc = {"facts": {"cause": cause, "target_met": True, "confirmed": True},
               "bounds": {"limits": {"iterations": 1, "requests": 1, "repairs_per_requirement": 0,
                                     "design_revisions": 0, "patience": 0},
                          "used": {"iterations": 1, "requests": 1, "repairs": {"X": 1}, "no_progress": 1,
                                   "design_revisions": 0}},
               "ledger": {"items": [], "findings": [], "next_actions": []}, "blockers": []}
        to = next(t.target for t in spec_.states["diagnose"].next
                  if t.guard == "else" or le.holds(t.guard, doc))
        outcome = spec_.states[to].outcome if spec_.states[to].action == "end" else None
        assert (outcome == "external_blocker") == want_blocked, (bid, cause, to, outcome)


# ------------------------------------------------------------------ 19. rubric-scored efficacy

# Checks that the gate's efficacy for rubric-scored work is the confirmed rubric
# pass, with no comparison with the base.
def test_a_confirmed_rubric_pass_is_the_efficacy_of_rubric_scored_work(tmp_path):
    seen = []

    # Records the efficacy the judge is given, then runs the real judge.
    async def judge_fn(**kw):
        from harness.loop.judge import judge

        seen.append(kw.get("efficacy"))
        return await judge(**kw)

    f = FIX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    agents = lw.Standin(repo, builds={"produce": [_readme("README-v2.md")]},
                        calls={"score": [_evaluation("v2")], "confirm": [_evaluation("v2-confirm")]})
    from tests.loops.test_loop_workflows_run import _phase

    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-t1")
    agents.run_dir = runs / "run-t1"
    __import__("asyncio").run(le.run(
        ticket=_ticket(f / "ticket.md"), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
        stages=None, audit=log, run_id="run-t1", agents=agents, phases=[_phase("quality-refinement")],
        judge_fn=judge_fn))
    assert seen and seen[-1] is not None
    ok, why = seen[-1]
    assert ok and "protected rubric's thresholds" in why and "no comparison with the base" in why
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# ------------------------------------------------------------------ 20. a reviewer's witness is repaired

# Stand-in repair of the judged candidate: edits that version's ops.py, handling
# equal values.
def FIXED(wt, req):
    p = wt / "ops.py"
    p.write_text(p.read_text().replace("return 10", "return 20   # equal values handled"))
WITNESS = ("the security_reviewer review blocked: the fast path keeps two equal values for "
           "[{1}, frozenset({1})] (its witness reproduced)")


# Runs the OPS optimisation with target_ratio 5, judged by `verdicts` in turn.
# Returns: (outcome, audit log, agents, judged candidate ids).
def _ops_judged(tmp_path, verdicts, builds):
    from harness.loop.judge import Verdict

    repo = lw.make_repo(tmp_path, OPS)
    t = tmp_path / "ticket.md"
    t.write_text(OPS_TICKET.format(target="- target_ratio: 5\n", target_words=", a fifth of the baseline"))
    seen = []

    # Records the candidate and returns the next Verdict built from `verdicts`.
    async def judge_fn(**kw):
        seen.append(kw["outcome"].candidate_id)
        comp = {"criteria": [{"id": i, "status": "covered", "verified_by": "haskap:measure",
                              "evidence": [{"kind": "measure", "ref": "rec:loop/measurements"}]}
                             for i in ("AC1", "AC2")], "complete": True, "incomplete": [],
                "acceptance": {}}
        v = verdicts[min(len(seen), len(verdicts)) - 1]
        return Verdict(completeness=comp, reviewed=True, **v)

    agents = lw.Standin(repo, builds={"propose": builds})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-t1")
    agents.run_dir = runs / "run-t1"
    from tests.loops.test_loop_workflows_run import _phase

    out = __import__("asyncio").run(le.run(
        ticket=_ticket(t), config=lw.Config(repo), config_path=tmp_path / "c.yaml", stages=None,
        audit=log, run_id="run-t1", agents=agents, phases=[_phase("measured-optimization")],
        judge_fn=judge_fn))
    return out, log, agents, seen


# Checks that a reviewer block with a reproduced witness after the target is met
# is repaired with the witness in the brief, judged again on the new candidate,
# and completes with it as best.
def test_a_reviewer_block_after_the_target_is_repaired_and_judged_again(tmp_path):
    out, log, agents, judged = _ops_judged(
        tmp_path,
        [{"gate_passed": False, "gate_failures": ["reviewer_consensus"], "blocking": [WITNESS]},
         {"gate_passed": True, "gate_failures": []}],
        [{0: FAST, 1: NOOP}, {0: FIXED, 1: FIXED}])
    path = [(d["from_state"], d["to_state"]) for d in lw.lines(log, "loop_decision")]
    assert ("judge", "propose") in path and ("judge", "diagnose") not in path, path
    rep = [r for r in agents.seen if getattr(r, "state", "") == "propose" and hasattr(r, "brief")
           and "frozenset" in r.brief]
    assert rep, "the repair was handed the witness"
    assert len(judged) == 2 and judged[0] != judged[1], judged
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed" and out.status == "awaiting_approval", end
    best = state.latest(log.dir)["artifacts"]["best"]
    assert best["candidate_id"] == judged[1] and best["score"]["ops"] == 20


# Checks that a gate failure on Haskap's side sends no repair and is diagnosed as
# a tool defect.
def test_a_gate_failure_no_change_can_fix_is_haskap_s_and_never_repaired(tmp_path):
    _out, log, _agents, judged = _ops_judged(
        tmp_path,
        [{"gate_passed": False, "gate_failures": ["required_check:efficacy"],
          "haskap_side": ["gate check required_check:efficacy failed: not shown by the rule"]}],
        [{0: FAST, 1: NOOP}])
    assert len(judged) == 1
    assert not [r for r in lw.lines(log, "repair_requested")], "no repair sent to a builder"
    [stall] = lw.lines(log, "stall_diagnosed")
    assert stall["cause"] == "tool_defect", stall
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "external_blocker"


# ------------------------------------------------------------------ 21. seeds

SEEDED = '''import json, os, sys
seed = int(os.environ.get("HASKAP_SEED") or 0)
out = sys.argv[sys.argv.index("--out") + 1]
json.dump({"ratio": round(0.3 + seed * 0.0001, 6)}, open(out, "w"))
'''
# A script that runs its own seeds and ignores HASKAP_SEED.
OWN_SEEDS = '''import json, random, sys
rs = [random.Random(s).random() for s in range(20)]
out = sys.argv[sys.argv.index("--out") + 1]
json.dump({"ratio": 0.3 + sum(rs) / 1000}, open(out, "w"))
'''
SET = '''import json, sys
seeds = sys.argv[sys.argv.index("--seeds") + 1]
out = sys.argv[sys.argv.index("--out") + 1]
json.dump({"ratio": 0.3 + len(seeds) / 1000}, open(out, "w"))
'''


# Runs the computational-research loop with `code` as the experiment, `argv` and
# the given seed mode.
# Returns: (outcome, audit log).
def _seeded(tmp_path, code, argv, mode="per_run"):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    pre = _prereg_with([{"kind": "generated", "generator": "research/experiment.py"}], argv)
    pre["protocol"]["seed_mode"] = mode
    agents = lw.Standin(repo, builds={"design": [lw.write({"research/experiment.py": code})],
                                      "analyse": [ANALYSE]},
                        calls={"design": [lambda req: pre], "critique": [ACCEPT],
                               "interpret": [INTERPRET]})
    out, log = _run(tmp_path, repo, agents, "computational-research", lw.ticket(criteria=()))
    return out, log


# Checks that a command ignoring HASKAP_SEED is a finding, no independent
# replication is claimed, and the re-runs are reported as reproducibility.
def test_a_command_that_ignores_haskap_seed_is_found_and_said(tmp_path):
    _out, log = _seeded(tmp_path, OWN_SEEDS, LIVE_ARGV)
    findings = [f["detail"] for f in lw.lines(log, "ledger_finding")]
    assert any("ignores HASKAP_SEED" in d and "not independent seeds" in d for d in findings), findings
    end = lw.lines(log, "loop_outcome")[-1]
    assert "Independent replication: none was preregistered or run" in end["detail"], end
    assert "Reproducibility verification: Haskap re-ran" in end["detail"] and "identical output" in end["detail"]
    report = log.dir / "loop" / "report.json"
    if report.is_file():
        assert json.loads(report.read_text())["replication_basis"].startswith(
            "Haskap's per-seed runs repeated one result")


# Checks that a command using HASKAP_SEED is replicated with fresh seeds and said
# so, with no reproducibility wording.
def test_a_seeded_command_replicates_with_fresh_seeds_and_says_so(tmp_path):
    _out, log = _seeded(tmp_path, SEEDED, LIVE_ARGV)
    assert not [f for f in lw.lines(log, "ledger_finding") if "ignores HASKAP_SEED" in f["detail"]]
    end = lw.lines(log, "loop_outcome")[-1]
    assert "Independent replication: Haskap's fresh-seed runs of" in end["detail"], end
    assert "Reproducibility verification" not in end["detail"]


# Checks that in script seed mode each condition is measured once per seed set and
# replication is reported.
def test_a_script_given_the_seed_set_is_measured_once_per_set(tmp_path):
    argv = ["python", "research/experiment.py", "--seeds", "{seeds}", "--out", "$HASKAP_OUT/metrics.json"]
    _out, log = _seeded(tmp_path, SET, argv, mode="script")
    ms = [m for m in lw.lines(log, "measurement") if m["purpose"] in ("candidate", "replication")
          and m["command_id"] != "tests"]
    by = {}
    for m in ms:
        by.setdefault(m["purpose"], []).append(m)
    conds = len(_prereg("nearly-sorted")["protocol"]["conditions"])
    assert by and all(len(v) == conds for v in by.values()), {k: len(v) for k, v in by.items()}
    end = lw.lines(log, "loop_outcome")[-1]
    assert "Independent replication: Haskap's fresh-seed runs of" in end["detail"], end


# ------------------------------------------------------------------ 22. refinement's final gate agrees with the loop

# Checks that the final judge judges the confirmed version (not the first best),
# and the gate's tests and efficacy checks pass on the loop's confirmation with
# tests not required for a document.
def test_the_final_gate_reads_the_loop_s_confirmation_and_suite_rule(tmp_path):
    from harness.loop.judge import judge
    from tests.loops.test_loop_report_builds import WithBuild

    # Runs the real judge as the final verdict.
    async def final_judge(**kw):
        return await judge(**{**kw, "final": True})

    f = FIX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    v2 = (f / "versions" / "README-v2.md").read_text()
    agents = WithBuild(repo, suite=_suite(passed=False, collected_nothing=True), efficacy="unverified",
                       builds={"produce": [lw.write({"README.md": v2})],
                               "revise": [lw.write({"README.md": v2 + "\n"})]},
                       calls={"score": [_evaluation("v2")],
                              "confirm": [_evaluation("v1"), _evaluation("v2-confirm")]})
    from harness.config import GateConfig
    from tests.loops.test_loop_workflows_run import _phase

    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-t1")
    agents.run_dir = runs / "run-t1"
    cfg = lw.Config(repo)
    cfg.gate = GateConfig(required_checks=("tests", "efficacy"))     # as the shipped config requires
    __import__("asyncio").run(le.run(
        ticket=_ticket(f / "ticket.md"), config=cfg, config_path=tmp_path / "c.yaml",
        stages=None, audit=log, run_id="run-t1", agents=agents, phases=[_phase("quality-refinement")],
        judge_fn=final_judge))
    doc = state.latest(log.dir)
    confirmed = doc["facts"]["confirmed_candidate"]
    assert doc["artifacts"]["best"]["candidate_id"] != confirmed, "the live shape: best is the first"
    assert doc["facts"]["judged"]["candidate_id"] == confirmed
    gates = lw.lines(log, "gate")
    assert gates
    failed = {x["check"]: x["detail"] for x in gates[-1]["findings"] if not x["passed"]}
    assert "required_check:tests" not in failed and "required_check:efficacy" not in failed, failed
    tests_row = next(x for x in gates[-1]["findings"] if x["check"] == "required_check:tests")
    assert "not required" in tests_row["detail"]


# Checks with the real final gate that an efficacy not shown is a Haskap-side
# failure, not blocking, so no revision is asked for and the stall is a tool
# defect.
def test_the_real_gate_s_haskap_side_failure_is_never_sent_to_the_producer(tmp_path):
    from harness.config import GateConfig
    from harness.loop.judge import judge
    from tests.loops.test_loop_report_builds import WithBuild
    from tests.loops.test_loop_workflows_run import _phase

    verdicts = []

    # Runs the real judge as final with an unshown efficacy and records the verdict.
    async def final_judge(**kw):
        v = await judge(**{**kw, "final": True, "efficacy": (False, "not shown by the protected rubric")})
        verdicts.append(v)
        return v

    f = FIX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    agents = WithBuild(repo, suite=_suite(passed=False, collected_nothing=True), efficacy="unverified",
                       builds={"produce": [_readme("README-v2.md")], "revise": [_readme("README-v1.md")]},
                       calls={"score": [_evaluation("v2")], "confirm": [_evaluation("v2-confirm")]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-t1")
    agents.run_dir = runs / "run-t1"
    cfg = lw.Config(repo)
    cfg.gate = GateConfig(required_checks=("tests", "efficacy"))
    __import__("asyncio").run(le.run(
        ticket=_ticket(f / "ticket.md"), config=cfg, config_path=tmp_path / "c.yaml", stages=None,
        audit=log, run_id="run-t1", agents=agents, phases=[_phase("quality-refinement")],
        judge_fn=final_judge))
    assert verdicts and any("required_check:efficacy" in x for x in verdicts[0].haskap_side)
    assert not any("efficacy" in x for x in verdicts[0].blocking)
    assert ("build", "revise") not in agents.made
    assert lw.lines(log, "stall_diagnosed")[-1]["cause"] == "tool_defect"


# Checks haskap_side for failures only Haskap can answer (unshown efficacy, no
# evidence path, no reviewer verdict) against ones the work can fix (a tests check
# with no tests is the builder's to add: pipeline.tests_without_suite).
def test_which_failed_checks_only_haskap_can_answer():
    from harness.loop.judge import haskap_side

    assert haskap_side("required_check:efficacy", "not shown by the protected rubric")
    assert not haskap_side("required_check:tests",
                           "the command collected no tests in the candidate's tree")
    assert haskap_side("acceptance", "AC3: no evidence path for this criterion")
    assert not haskap_side("required_check:tests", "2 test(s) failed")
    assert not haskap_side("reviewer_consensus", "2/2 blocked (architecture_reviewer, security_reviewer)")
    assert haskap_side("reviewer_coverage", "no reviewer returned a verdict")
    assert not haskap_side("protected_files", "bench/evaluate.py changed")
