# tests/loops/test_loop_carry.py
# Purpose: Checks that evidence only the final verdict can show is carried from an
#   earlier loop of a composed plan to the final loop's verdict.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/ui/test_final_checks_ui.py and tests/ui/test_loop_carry_ui.py import its
#   helpers.
#
# On the notes-cli world (tests/support/handoff_world.py), AC3 is shown by its
# acceptance test and by the review of the finished change, and in [long-horizon,
# quality-refinement, independent-review] the reviews run only at Quality
# refinement's verdict. Every check is Haskap's own, run for real; the reviews are
# stood in for by their recorded consensus (the record
# execution_evidence.review_row reads), written only when the final verdict is
# asked for.
# * The upstream shows AC3's tests part and verifies it there; the review part is
#   carried open, due at Refine against a rubric's verdict ("shown by Review independently
#   in Refine against a rubric"); no evidence-gap finding, no tool defect.
# * The final loop holds AC3 as a requirement and verifies it on the reviewed final
#   candidate.
# * A part the upstream can show still has to be shown there: a failing AC3 test
#   is not carried.
# * Carried and dropped is impossible: a later loop that does not hold the item,
#   or a final verdict that ends without it, is a Haskap defect.
# * A single-loop plan carries nothing (its verdict is the final one).
# * An upstream blocked by a Haskap tool defect hands off as Haskap's defect.

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from harness.decide import ticket_doc
from harness.loop import carry, ledger, state
from harness.loop import engine as le
from harness.record import events
from tests.support import handoff_world as hw
from tests.support import loop_world as lw

IDS = ["long-horizon", "quality-refinement", "independent-review"]
EVIDENCE = """## Criteria evidence

- AC1: tests
- AC2: tests
- AC3: tests
- AC3: records:review; scope: final

## Constraints
"""


# Parses the hand-off ticket with EVIDENCE as its criteria evidence (or `text`),
# optionally without the rubric section (a plan without Refine against a rubric).
def _ticket(text: str = "", *, rubric: bool = True):
    text = text or hw.TICKET.replace("## Constraints\n", EVIDENCE, 1)
    if not rubric:
        # One loop uses every task input: without Refine against a rubric, no rubric.
        text = text.replace("## Rubric\n\nrubric/rubric.yaml\n\n", "")
    t, _ = ticket_doc.parse(text)
    return t


# Returns a judge that runs the real judge and, when the final verdict is asked
# for, first records an approved two-reviewer consensus and then passes the gate,
# as the real final verdict records reviews before reading the criteria again.
def _reviewed_judge(seen: list):
    from harness.loop.judge import as_build
    from harness.loop.judge import judge as real

    # Records the candidate and whether it is final, records the consensus at final,
    # and returns the real judge's verdict (gate passed at final).
    async def fn(**kw):
        final = kw["final"]
        out = kw["outcome"]
        seen.append((out.candidate_id, final))
        if final:
            b = as_build(out, ticket_id=kw["ticket"].id)
            kw["audit"].record(events.Consensus(
                ticket_id=kw["ticket"].id, round=kw["round_no"], branch=b.branch,
                candidate_id=b.candidate_id, policy="all reviewers pass", approved=True,
                blocking=[], incomplete_passes=[], inconsistent_passes=[], blocks=[],
                expected=2, missing=[]))
        v = await real(**{**kw, "final": False})
        if final:
            v.gate_passed = True
        return v
    return fn


# Runs the composed plan `ids` with the reviewed judge.
# Returns: (outcome, audit log).
def _run(tmp, repo, agents, *, ids=IDS, ticket=None, run_id="run-k1", seen=None, phases=None,
         resumed_from=""):
    runs = tmp / "runs"
    log = lw.audit_for(runs, run_id, resumed_from=resumed_from)
    agents.run_dir = runs / run_id
    out = asyncio.run(le.run(
        ticket=ticket or _ticket(), config=lw.Config(repo), config_path=tmp / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id=run_id, agents=agents,
        resumed_from=resumed_from,
        phases=phases or hw.phases(ids), run_limits=hw.run_bounds(ids),
        judge_fn=_reviewed_judge(seen if seen is not None else []),
        research_phase=hw.research_phase(ids)))
    return out, log


# Returns stand-in agents with the hand-off plan, evaluations, milestone builds (or
# `increment`) and the README revision.
def _agents(repo, *, increment=None):
    return lw.Standin(repo, calls={"plan": [hw.milestones()],
                                   "score": [hw.evaluation(8)], "confirm": [hw.evaluation(8.5)]},
                      builds={"increment": increment or [hw.by_milestone],
                              "revise": [hw.readme(hw.README_V2)]})


# Returns the run's loop state documents grouped by blueprint, without the origin
# versions a resumed run's index names.
def _docs(run_dir):
    out = {}
    for v in state.versions(run_dir):
        if v.get("reason") == "origin":
            continue        # a resumed run's index names its origin's versions
        doc = state.read(run_dir, v["version"])
        out.setdefault(doc["workflow"]["blueprint"], []).append(doc)
    return out


# Checks that Build in milestones verifies AC3's tests part and carries its review
# part open, due at Refine against a rubric, through the hand-off, and that the final
# loop verifies it by haskap:records on the reviewed final candidate, with no gap
# or defect.
def test_the_upstream_carries_the_review_part_open_and_the_final_verdict_verifies_it(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    seen: list = []
    out, log = _run(tmp_path, repo, _agents(repo), seen=seen)
    assert out.status == "awaiting_approval", out
    ends = [(e["blueprint"], e["kind"], e["status"]) for e in lw.lines(log, "loop_outcome")]
    assert ends == [("long-horizon", "completed", "handed_on"),
                    ("quality-refinement", "completed", "awaiting_approval")]
    # No evidence gap, no tool defect anywhere.
    assert not [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "evidence_gap"]
    assert not [d for d in lw.lines(log, "stall_diagnosed")]
    # Upstream: AC3's tests part shown there, its review part carried open.
    [c] = [e for e in lw.lines(log, "ledger_verified") if e["status"] == "carried"]
    assert c["requirement_id"] == "AC3" and c["by"] == "haskap:records"
    assert c["due"]["parts"] == ["review"] and c["due"]["shown"] == ["tests"]
    assert c["due"]["at"] == "quality-refinement" and c["due"]["phase"] == 1
    assert c["due"]["reason"] == "shown by Review independently in Refine against a rubric"
    up = _docs(log.dir)["long-horizon"][-1]
    ac3 = ledger.get(up["ledger"], "AC3")
    assert ac3["status"] == "open" and ac3["due_later"]["reason"] == c["due"]["reason"]
    assert {i["id"] for i in up["ledger"]["items"] if i["status"] == "verified"} >= {"AC1", "AC2"}
    # The hand-off carries it open, with where it is due.
    [h] = lw.lines(log, "loop_handoff")
    carried = {r["id"]: r for r in h["carried"]["requirements"]}
    assert carried["AC3"]["status"] == "open"
    assert carried["AC3"]["due"]["reason"] == "shown by Review independently in Refine against a rubric"
    # The final loop holds it as a requirement, open at its start, and verifies
    # it at its final verdict on the reviewed final candidate.
    down = _docs(log.dir)["quality-refinement"]
    first = ledger.get(down[0]["ledger"], "AC3")
    assert first["required"] and first["status"] == "open" and "due_later" not in first
    assert first["carried"]["due"]["at"] == "quality-refinement"
    last = ledger.get(down[-1]["ledger"], "AC3")
    final_cid = down[-1]["candidates"][-1]["candidate_id"]
    assert last["status"] == "verified" and last["verified"]["by"] == "haskap:records"
    assert last["verified"]["commit"] == down[-1]["candidates"][-1]["commit"]
    assert [c for c, f in seen if f] == [final_cid]
    verified = [e for e in lw.lines(log, "ledger_verified")
                if e["requirement_id"] == "AC3" and e["status"] == "verified"]
    assert verified and verified[-1]["commit"] == last["verified"]["commit"]


# Checks that while AC3's acceptance test fails upstream it is repaired there and
# not carried; it is carried only after its test passes.
def test_a_part_the_upstream_can_show_is_still_its_own_to_show(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())

    # Stand-in build: builds the milestone and, at M3, makes the search case-sensitive.
    def search_case_sensitive(wt, req):
        hw.by_milestone(wt, req)
        p = wt / "notes" / "cli.py"
        if "Milestone: M3" in req.brief:
            p.write_text(p.read_text().replace(".lower()", ""))

    # Stand-in final repair: makes the search ignore case again.
    def fixed(wt, req):
        p = wt / "notes" / "cli.py"
        p.write_text(p.read_text().replace("w = args.word", "w = args.word.lower()")
                     .replace("if w in t]", "if w in t.lower()]"))

    agents = _agents(repo, increment=[search_case_sensitive])
    agents.builds["final_repair"] = [fixed]
    out, log = _run(tmp_path, repo, agents)
    rows = lw.lines(log, "ledger_verified")
    failed = [e for e in rows if e["requirement_id"] == "AC3" and e["status"] == "failed"]
    carried = [e for e in rows if e["status"] == "carried"]
    assert failed, "AC3's test should fail on the case-sensitive search"
    assert out.status == "awaiting_approval", out
    assert carried and carried[-1]["requirement_id"] == "AC3"
    # Not carried while it failed: carried only after its test passed.
    assert all(rows.index(c) > rows.index(failed[-1]) for c in carried)
    assert not [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "evidence_gap"]


# Checks that a single-loop plan carries nothing and shows the review part at its
# own final verdict.
def test_a_single_loop_plan_carries_nothing(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    seen: list = []
    out, log = _run(tmp_path, repo, _agents(repo), ids=["long-horizon", "independent-review"],
                    seen=seen, ticket=_ticket(rubric=False))
    assert out.status == "awaiting_approval", out
    [lh] = hw.phases(["long-horizon", "independent-review"])
    assert lh.final and not lh.composed
    assert not [e for e in lw.lines(log, "ledger_verified") if e["status"] == "carried"]
    assert not lw.lines(log, "loop_handoff")
    doc = _docs(log.dir)["long-horizon"][-1]
    assert not any(i.get("due_later") for i in doc["ledger"]["items"])
    assert ledger.get(doc["ledger"], "AC3")["status"] == "verified"


# Checks that in a single-loop plan a final verdict with no review recorded is an
# evidence gap diagnosed as a tool defect, and nothing is carried.
def test_a_single_loop_plan_without_reviews_still_finds_the_gap(tmp_path):
    from harness.loop.judge import judge as real

    # Real judge without reviews: passes the gate at final with nothing recorded.
    async def no_reviews(**kw):
        v = await real(**{**kw, "final": False})
        if kw["final"]:
            v.gate_passed = True
        return v

    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo)
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-s1")
    agents.run_dir = runs / "run-s1"
    ids = ["long-horizon", "independent-review"]
    out = asyncio.run(le.run(
        ticket=_ticket(rubric=False), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id="run-s1", agents=agents,
        phases=hw.phases(ids), judge_fn=no_reviews))
    assert out.status == "blocked_external"
    gaps = [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "evidence_gap"]
    assert gaps and gaps[-1]["requirement_ids"] == ["AC3"]
    assert [d["cause"] for d in lw.lines(log, "stall_diagnosed")][-1] == "tool_defect"
    assert not [e for e in lw.lines(log, "ledger_verified") if e["status"] == "carried"]


# Checks that a later loop not holding an item carried to it stops before any work
# as a Haskap defect, and that a final loop reaching its completed end without
# verifying a carried item does not complete.
def test_carried_and_dropped_is_impossible(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    phases = hw.phases(IDS)
    handed = {"from": {"index": 0, "blueprint": "long-horizon", "name": "Build in milestones"},
              "to": {"index": 1, "blueprint": "quality-refinement", "name": "Refine against a rubric"},
              "requirements": [{"id": "AC9", "status": "open",
                                "due": {"parts": ["review"], "reason": "shown by Independent "
                                        "review in Refine against a rubric"}}]}
    log = lw.audit_for(tmp_path / "runs", "run-d1")
    eng = le.Engine(ticket=_ticket(), run_dir=log.dir, audit=log, phase=phases[1],
                    agents=_agents(repo), repo=repo, run_id="run-d1", config=lw.Config(repo),
                    stages=SimpleNamespace(review=object()), handoff=handed,
                    final_loop={"index": 1, "blueprint": "quality-refinement",
                                "name": "Refine against a rubric"})
    end = asyncio.run(eng.run())
    assert end.kind == "external_blocker"
    assert end.detail.startswith("Haskap defect: AC9 was carried open from Build in milestones")
    assert "would be dropped" in end.detail
    # A final loop reaching its completed end with a carried item not verified.
    handed["requirements"][0]["id"] = "AC3"
    log2 = lw.audit_for(tmp_path / "runs", "run-d2")
    eng2 = le.Engine(ticket=_ticket(), run_dir=log2.dir, audit=log2, phase=phases[1],
                     agents=_agents(repo), repo=repo, run_id="run-d2", config=lw.Config(repo),
                     stages=SimpleNamespace(review=object()), handoff=handed)
    eng2._open()
    for it in eng2.doc["ledger"]["items"]:
        if it["id"] != "AC3":
            it["status"] = "verified"
    # Marked carried again by something mistaken: success would hold without it.
    ledger.get(eng2.doc["ledger"], "AC3")["due_later"] = {"parts": ["review"]}
    eng2.doc["workflow"]["state"] = "done"
    eng2.doc["facts"].update(thresholds_met=True, confirmed=True, verified=True)
    eng2._write("test: at the completed end")
    end2 = asyncio.run(eng2.run())
    assert end2.kind == "external_blocker"
    assert "without verifying AC3, carried open to it" in end2.detail


# Checks that carry.due_later carries only items whose unshown parts the final
# loop can show and whose other parts are shown, and words the carry.
def test_due_later_carries_only_final_parts_with_the_rest_shown():
    final = {"index": 1, "blueprint": "quality-refinement", "name": "Refine against a rubric"}
    kinds = {"AC1": {"each": False}, "AC2": {"each": True}, "AC3": {"dependencies": "approved"},
             "AC4": {"dependencies": "none"}, "AC5": {}}
    rows = [
        {"id": "AC1", "status": "uncovered", "kind": "process", "aspects": ["tests", "review"],
         "unshown": ["review"]},
        {"id": "AC2", "status": "uncovered", "kind": "process", "aspects": ["review"],
         "unshown": ["review"]},
        {"id": "AC3", "status": "uncovered", "kind": "process", "aspects": ["dependencies"],
         "unshown": ["dependencies"]},
        {"id": "AC4", "status": "uncovered", "kind": "process", "aspects": ["dependencies"],
         "unshown": ["dependencies"]},
        {"id": "AC5", "status": "uncovered", "kind": "process", "aspects": ["tests", "review"],
         "unshown": ["review", "tests"]},
        {"id": "AC6", "status": "failing", "kind": "process", "aspects": ["tests", "review"],
         "unshown": ["review"]},
        {"id": "AC7", "status": "uncovered", "kind": "review_only", "aspects": ["review_only"],
         "unshown": ["review_only"]},
    ]
    due = carry.due_later(rows, kinds, final=final)
    assert sorted(due) == ["AC1", "AC3"]
    assert due["AC1"]["reason"] == "shown by Review independently in Refine against a rubric"
    assert due["AC3"]["reason"] == "shown by the dependency check in Refine against a rubric"
    assert carry.words("AC1", due["AC1"]) == (
        "AC1 carried open to the final verdict: shown by Review independently in Refine against "
        "a rubric (tests shown here)")


# Checks that an upstream blocked by a Haskap tool defect hands off as stopped with
# defect=true, the reason naming Haskap's defect and the later loop not started,
# and never says the work "did not complete".
def test_an_upstream_blocked_by_a_haskap_tool_defect_hands_off_as_haskaps_defect(tmp_path):
    from harness.loop.judge import judge as real

    # Real judge with AC3 changed to have no evidence path (a Haskap rule gap).
    async def no_path(**kw):
        v = await real(**{**kw, "final": False})
        for c in v.completeness.get("criteria") or ():
            if c["id"] == "AC3" and c["status"] == "covered":
                # Haskap's own rule gives no evidence path (a defect of Haskap's).
                c.update(status="uncovered", basis="", verified_by="", evidence_path=False,
                         kind="process", aspects=["checkpoint"], unshown=["checkpoint"],
                         notes=["Haskap has no record that can show checkpoint"])
        return v

    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo)
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-t1")
    agents.run_dir = runs / "run-t1"
    out = asyncio.run(le.run(
        ticket=_ticket(hw.TICKET), config=lw.Config(repo), config_path=tmp_path / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id="run-t1", agents=agents,
        phases=hw.phases(IDS), run_limits=hw.run_bounds(IDS), judge_fn=no_path))
    assert out.status == "blocked_external"
    assert [d["cause"] for d in lw.lines(log, "stall_diagnosed")][-1] == "tool_defect"
    [h] = lw.lines(log, "loop_handoff")
    assert (h["outcome"], h["defect"], h["upstream_outcome"]) == ("stopped", True, "external_blocker")
    assert h["not_started"] == ["quality-refinement"]
    assert h["reason"].startswith("Haskap defect: Build in milestones was blocked by a Haskap "
                                  "defect, not by its work (Haskap has no evidence path for AC3)")
    assert "Refine against a rubric did not start" in h["reason"]
    assert "did not complete" not in h["reason"]


# Checks that an upstream ending on its work (target unmet, resources exhausted)
# is worded as not completed, not as a Haskap defect.
@pytest.mark.parametrize("kind", ["target_unmet", "resources_exhausted"])
def test_an_upstream_that_ends_on_its_work_is_not_called_a_defect(kind):
    words = __import__("harness.loop.handoff", fromlist=["x"]).stop_words(
        "Build in milestones", kind, "Stopped", ["Refine against a rubric"])
    assert "Haskap defect" not in words and "did not complete" in words


# Checks that a measure criterion is carried only when a later loop measures it
# (the rubric here), not when this loop measures it itself.
def test_a_measurement_only_the_final_loop_makes_is_carried_to_it():
    final = {"index": 1, "blueprint": "quality-refinement", "name": "Refine against a rubric"}
    row = {"id": "AC8", "status": "uncovered", "kind": "measure", "aspects": ["measure"],
           "unshown": ["measure"]}
    # This loop measures with the task's rubric or evaluator itself: its own.
    assert carry.due_later([row], {}, final=final) == {}
    later = carry.measured_by(["rubric"], evaluator=False, rubric=True)
    due = carry.due_later([row], {}, final=final, measured_later=later)
    assert due["AC8"]["reason"] == "shown by the rubric's measurement in Refine against a rubric"
    assert carry.measured_by(["rubric"], evaluator=True, rubric=False) == ""


# Runs the composed plan with Engine._carry_later patched to carry nothing, so
# Build in milestones finds no evidence path for AC3's review part and blocks as
# a tool defect; saves the plan's workflow.json and a conversations folder.
# Returns: (repo, agents, outcome, audit log, judged list).
def _blocked_by_the_old_build(tmp_path, monkeypatch):
    import json

    from harness.workflow import blueprints

    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents = _agents(repo)
    seen: list = []
    with monkeypatch.context() as m:
        m.setattr(le.Engine, "_carry_later", lambda self, *a, **k: {})
        out, log = _run(tmp_path, repo, agents, run_id="run-r1", seen=seen)
    # A run saves its definition (harness.workflow.definition): its plan's phases.
    (log.dir / "workflow.json").write_text(json.dumps(
        {"stack": {"components": IDS, "plan": {"phases": blueprints.phases(IDS, {}, hw.SLOTS)}}}))
    (log.dir / "conversations").mkdir(exist_ok=True)
    return repo, agents, out, log, seen
