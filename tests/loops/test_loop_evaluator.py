# tests/loops/test_loop_evaluator.py
# Purpose: Checks the Evaluator in a loop run: its independence from the work it
#   judges, its screenshots for a UI rubric, a context overflow read as Haskap's fault, and a
#   confirming evaluation that is shown no earlier evaluation (no scores, no run_records).
# Used by: pytest (scripts/run_tests.py collects it).
#
# * Each evaluate call carries the families of the work it judges, and the real
#   call path sets chain.CANDIDATE_FAMILIES around it, so a chain entry of the
#   builder's family is skipped there as a reviewer's is (chain.evaluate).
# * A rubric for `artifact: ui` gets the current version's screenshots, taken in
#   the browser worker; the call then needs image input (chain.EXTRA_NEEDS), so a
#   text-only chain entry is skipped.
# * When a producer's model family cannot be named, _producer_families fails the evaluate
#   step closed rather than dropping the family and admitting a same-family Evaluator.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import chain as chain_mod
from harness.loop import calls
from tests.support import loop_world as lw
from tests.support.plan_standin import needs_playwright

LOOP = """
start: produce
states:
  produce: {action: build, agent: producer, next: [{else: score}]}
  score: {action: evaluate, agent: evaluator, schema: EvaluationOut, iteration: true, next: [{if: thresholds_met, to: done}, {if: bounds_left, to: score}, {else: unmet}]}
  done: {action: end, outcome: completed}
  unmet: {action: end, outcome: target_unmet}
success: [thresholds_met]
"""
ROLES = [{"key": "producer", "profile": "builder", "role": "builder", "slots": ["builder-a"]},
         {"key": "evaluator", "profile": "evaluator", "role": "evaluator", "slots": ["evaluator"]}]
RUBRIC = """artifact: {artifact}
app: {{command: "python3 -m http.server 18094 --bind 127.0.0.1", port: 18094, path: /index.html}}
pages: [/index.html]
viewports: [[800, 600]]
criteria:
  - {{id: look, description: "The heading is in the brand colour.", check: judged, threshold: 7, weight: 1}}
"""


# Runs a produce-then-score loop over a one-page repository with a rubric for
# `artifact`, using a stand-in evaluator that scores 8.
# Returns: (outcome, audit log, list of evaluate requests seen).
def _world(tmp_path, artifact: str):
    repo = lw.make_repo(tmp_path, {"rubric.yaml": RUBRIC.format(artifact=artifact),
                                   "index.html": "<h1>draft</h1>\n"})
    seen = []

    # Stand-in evaluator answer: records the request and scores "look" 8.
    def evaluator(req):
        seen.append(req)
        return {"criteria": [{"id": "look", "score": 8}], "generic_flags": []}

    agents = lw.Standin(repo, model="anthropic/claude-sonnet-5", calls={"score": [evaluator]},
                        builds={"produce": [lw.write({"index.html":
                                                      '<h1 style="color:#526B98">Notes</h1>\n'})]})
    t = lw.ticket(criteria=("index.html meets every criterion of rubric.yaml",),
                  protected=("rubric.yaml",), rubric="rubric.yaml")
    out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(LOOP, roles=ROLES), ticket_=t))
    return out, log, seen


# Checks that a document rubric's evaluate calls carry the builder's family, the
# evaluator slot and no images.
def test_an_evaluate_call_carries_the_families_of_the_work_it_judges(tmp_path):
    _out, _log, seen = _world(tmp_path, "document")
    assert seen and all(r.families == ("anthropic",) for r in seen)
    assert all(r.slot == "evaluator" and not r.images for r in seen)


# Checks that a UI rubric's evaluate call gets PNG screenshots from the run's
# loop/screenshots folder and the loop completes. Needs Playwright.
@needs_playwright()
def test_a_ui_rubric_is_scored_from_haskaps_screenshots(tmp_path):
    _out, log, seen = _world(tmp_path, "ui")
    assert seen and seen[0].images
    for p in seen[0].images:
        assert Path(p).is_file() and Path(p).read_bytes()[:4] == b"\x89PNG"
        assert (log.dir / "loop" / "screenshots") in Path(p).parents
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# Checks that SdkAgents.call sets the candidate families, the vision need and the
# current agent around the role call, passes the images and a run-scoped records
# tool, and resets the context variables afterwards.
def test_the_real_call_path_sets_independence_and_image_needs(monkeypatch, tmp_path):
    from harness.agents import sdk_stages

    got = {}

    # Stand-in for run_traced_role that records the context variables and arguments.
    async def fake(**kw):
        got["families"] = chain_mod.CANDIDATE_FAMILIES.get()
        got["needs"] = chain_mod.EXTRA_NEEDS.get()
        got["agent"] = chain_mod.CURRENT_AGENT.get()
        got["images"] = kw.get("images")
        got["records"] = kw.get("records")
        return None, None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    monkeypatch.setattr(sdk_stages, "_persistence", lambda *a: {})
    monkeypatch.setattr(sdk_stages, "hook_log_for", lambda *a: None)

    # Stand-in team whose every role uses kimi/kimi-k3.
    class Team:
        # Returns a stand-in role spec with the kimi/kimi-k3 model.
        def get(self, role):
            return type("S", (), {"model": type("M", (), {"model": "kimi/kimi-k3",
                                                           "provider": "kimi"})()})()

    # Stand-in audit log whose folder is tmp_path.
    class Audit:
        dir = tmp_path

    agents = calls.SdkAgents(ticket=lw.ticket(), config=type("C", (), {"repo_path": str(tmp_path)})(),
                             config_path=tmp_path / "c.yaml", run_id="r", resumed_from="",
                             audit=Audit(), ledger=None, tracer=None, stages=None, team=Team(),
                             roles={})
    img = tmp_path / "s.png"
    img.write_bytes(b"\x89PNG")
    res = asyncio.run(agents.call(calls.CallRequest(
        agent="evaluator", role="evaluator", schema="EvaluationOut", message="m", identity="i",
        state="score", iteration=1, families=("anthropic",), images=(str(img),), slot="evaluator")))
    assert not res.error, res.error
    assert got["families"] == frozenset({"anthropic"})
    assert got["needs"] == ("vision",) and got["agent"] == "evaluator"
    assert got["images"] == [img]
    # The run-scoped run_records tool (harness.context.records_tool) is offered.
    from harness.context import records_tool

    assert got["records"] and records_tool.scope_of(got["records"]) is not None
    # Reset afterwards: nothing leaks into the next call.
    assert chain_mod.CANDIDATE_FAMILIES.get() is None and chain_mod.EXTRA_NEEDS.get() == ()
    # The chain's needs include the call's: a text-only entry fails capability.
    c = chain_mod.AgentChain("evaluator", "evaluator", "evaluator", ())
    token = chain_mod.EXTRA_NEEDS.set(("vision",))
    try:
        assert "vision" in c.needs
    finally:
        chain_mod.EXTRA_NEEDS.reset(token)
    assert "vision" not in c.needs
    json.dumps(got, default=str)



# Checks that a call failing with a context overflow, wrapped as the SDK wraps it,
# is reported as a Haskap fault (which opens a tool_defect blocker), while any
# other failure is only an error.
def test_a_context_overflow_in_a_loop_call_is_haskaps_defect(monkeypatch, tmp_path):
    from harness.agents import sdk_stages

    # Local exception named as the provider library's context overflow error.
    class ContextWindowExceededError(Exception):
        pass

    # Returns a RuntimeError whose __cause__ is `inner`, as the SDK wraps failures.
    def wrapped(inner):
        outer = RuntimeError("conversation run failed")
        outer.__cause__ = inner
        return outer

    raised = []

    # Stand-in for run_traced_role that raises the last prepared exception.
    async def fake(**kw):
        raise raised[-1]

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    monkeypatch.setattr(sdk_stages, "_persistence", lambda *a: {})
    monkeypatch.setattr(sdk_stages, "hook_log_for", lambda *a: None)

    # Stand-in team whose every role uses kimi/kimi-k3.
    class Team:
        # Returns a stand-in role spec with the kimi/kimi-k3 model.
        def get(self, role):
            return type("S", (), {"model": type("M", (), {"model": "kimi/kimi-k3",
                                                           "provider": "kimi"})()})()

    # Stand-in audit log whose folder is tmp_path.
    class Audit:
        dir = tmp_path

    agents = calls.SdkAgents(ticket=lw.ticket(), config=type("C", (), {"repo_path": str(tmp_path)})(),
                             config_path=tmp_path / "c.yaml", run_id="r", resumed_from="",
                             audit=Audit(), ledger=None, tracer=None, stages=None, team=Team(),
                             roles={})

    # Makes one evaluate call through SdkAgents and returns its result.
    def ask():
        return asyncio.run(agents.call(calls.CallRequest(
            agent="evaluator", role="evaluator", schema="EvaluationOut", message="m",
            identity="i", state="score", iteration=1, slot="evaluator")))

    raised.append(wrapped(ContextWindowExceededError("prompt is 300000 tokens")))
    res = ask()
    assert res.error and "prompt is 300000 tokens" in res.harness_fault
    raised.append(wrapped(ValueError("the model answered nothing")))
    res = ask()
    assert res.error and res.harness_fault == ""


# Checks, on the readme-rubric Refine against a rubric loop with stand-in agents, that the
# confirming evaluation is shown no earlier evaluation: its call is blind, its brief has
# no earlier scores, no failing criteria in focus and no rubric finding, and every rubric
# item reads as open; the scoring calls before it are not blind and see what was found.
def test_the_confirming_evaluation_is_shown_no_earlier_scores(tmp_path):
    from tests.loops.test_loop_workflows_run import FIX, _copy, _repo, _run, _ticket

    f = FIX / "readme-rubric"
    repo = _repo(tmp_path, f / "repo")
    v = f / "versions"
    ev = {k: json.loads((f / "evaluations" / f"{k}.json").read_text())
          for k in ("v1", "generic", "v2", "v2-confirm")}
    agents = lw.Standin(repo, builds={
        "produce": [_copy({"README.md": v / "README-v1.md"})],
        "revise": [_copy({"README.md": v / "README-generic.md"}),
                   _copy({"README.md": v / "README-v2.md"})]},
        calls={"score": [ev["v1"], ev["generic"], ev["v2"]], "confirm": [ev["v2-confirm"]]})
    _out, log = _run(tmp_path, repo, agents, "quality-refinement", _ticket(f / "ticket.md"))
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    reqs = [r for r in agents.seen if isinstance(r, calls.CallRequest)]
    [confirm] = [r for r in reqs if r.state == "confirm"]
    scores = [r for r in reqs if r.state == "score"]
    assert confirm.blind and not any(r.blind for r in scores)
    # The last scoring call was told what the earlier ones found (the best version and its
    # scores); the confirmation is not.
    assert "score={'clarity'" in scores[-1].message and "verified_by=evaluator" in scores[-1].message
    for said in ("score={", "weighted=", "verified_by=", "- best:", "below its threshold",
                 "In focus:", "rubric_unmet"):
        assert said not in confirm.message, said
    assert "- R-clarity [open]" in confirm.message and "- current: candidate_id=" in confirm.message


# Checks that SdkAgents.call gives a blind (confirming) evaluation no run_records, and an
# ordinary evaluation its run-scoped records tool.
def test_a_confirming_evaluation_gets_no_run_records(monkeypatch, tmp_path):
    from harness.agents import sdk_stages

    got: list = []

    # Stand-in for run_traced_role that records the records handle it was given.
    async def fake(**kw):
        got.append(kw.get("records"))
        return None, None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    monkeypatch.setattr(sdk_stages, "_persistence", lambda *a: {})
    monkeypatch.setattr(sdk_stages, "hook_log_for", lambda *a: None)

    # Stand-in team whose every role uses kimi/kimi-k3.
    class Team:
        # Returns a stand-in role spec with the kimi/kimi-k3 model.
        def get(self, role):
            return type("S", (), {"model": type("M", (), {"model": "kimi/kimi-k3",
                                                           "provider": "kimi"})()})()

    # Stand-in audit log whose folder is tmp_path.
    class Audit:
        dir = tmp_path

    agents = calls.SdkAgents(ticket=lw.ticket(), config=type("C", (), {"repo_path": str(tmp_path)})(),
                             config_path=tmp_path / "c.yaml", run_id="r", resumed_from="",
                             audit=Audit(), ledger=None, tracer=None, stages=None, team=Team(),
                             roles={})
    for blind in (True, False):
        asyncio.run(agents.call(calls.CallRequest(
            agent="evaluator", role="evaluator", schema="EvaluationOut", message="m",
            identity=f"i{blind}", state="confirm", iteration=1, slot="evaluator", blind=blind)))
    assert got[0] is None and got[1]


# Checks the brief of a fresh evaluation (harness.context.brief) on a state that holds
# earlier evaluations: an open rubric_unmet finding, a verified and a failed rubric item,
# and best and current rows with scores. The fresh brief shows none of them and every
# rubric item as open, and still carries every required item and constraint; the same
# state's ordinary brief shows them. The state itself is not changed.
def test_a_fresh_evaluations_brief_leaves_out_earlier_evaluations():
    import copy

    from harness.context import brief as cb

    state = {"version": 7, "goal": {"ticket_id": "T-1", "title": "README"},
             "constraints": [{"id": "C1", "text": "Only README.md changes."}],
             "ledger": {"items": [
                 {"id": "R-clarity", "text": "Clear", "status": "verified",
                  "verified": {"by": "evaluator:evaluator@m", "refs": ["rec:loop/artifacts/x"]}},
                 {"id": "R-examples", "text": "Examples", "status": "failed",
                  "failed": {"by": "evaluator:evaluator@m"}},
                 {"id": "AC1", "text": "README explains flags", "status": "open"}],
                 "findings": [{"id": "F1", "detector": "rubric_unmet", "open": True,
                               "requirement_ids": ["R-examples"],
                               "detail": "examples: 2.0 below its threshold 7"}]},
             "artifacts": {"current": {"candidate_id": "c3", "commit": "abc"},
                           "best": {"candidate_id": "c2", "score": {"clarity": 8},
                                    "weighted": 7.0, "verified_by": "evaluator:e@m"}}}
    before = copy.deepcopy(state)
    usual, _m = cb.build(state, {"text": "Score it.", "focus": ["R-examples"]})
    fresh, _m = cb.build(state, {"text": "Score it.", cb.FRESH_EVALUATION: True})
    assert "below its threshold" in usual and "score={" in usual and "[verified]" in usual
    for said in ("below its threshold", "score={", "weighted=", "verified_by", "- best:",
                 "[verified]", "[failed]", "evaluator:", "R-clarity: verified"):
        assert said not in fresh, said
    assert "- R-clarity [open]" in fresh and "- R-examples [open]" in fresh
    assert "- current: candidate_id=c3" in fresh
    assert cb.validate_brief(fresh, state) == [] and state == before


# Builds a minimal Engine whose candidates carry `models`; returns _producer_families().
def _producer_families_for(models):
    from types import SimpleNamespace

    from harness.loop import engine as le

    eng = object.__new__(le.Engine)
    eng.doc = {"candidates": [{"model": m} for m in models], "attempts": []}
    eng.phase = SimpleNamespace(roles={}, blueprint="b")
    eng.builds = {}
    return le.Engine._producer_families(eng)


# A producer whose family cannot be named does not fall out of the Evaluator's producer-family
# set (an empty set lets a same-family Evaluator through): the error fails the step closed.
def test_a_producer_whose_family_errors_fails_the_evaluator_check_closed(monkeypatch):
    from harness.review import families

    # Normal: an unrecognised model keeps the fail-closed unknown family, never "".
    assert _producer_families_for(["who/knows"]) == ("unknown",)

    real = families.model_family

    # The family cannot be determined (a provider lookup blows up).
    def boom(model):
        if model == "flaky/opus":
            raise RuntimeError("provider route lookup failed")
        return real(model)

    monkeypatch.setattr(families, "model_family", boom)
    # Fail closed: the producer family is not silently dropped, so a same-family Evaluator is
    # never admitted on an empty set. (Pre-fix _family returned "", dropping it: fail open.)
    with pytest.raises(RuntimeError):
        _producer_families_for(["flaky/opus"])
