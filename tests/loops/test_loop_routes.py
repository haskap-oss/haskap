# tests/loops/test_loop_routes.py
# Purpose: Checks the routes between workflows of one run, as the compiler accepts
#   them, and the Research from sources to Build in milestones hand-off.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The route table is what blueprints.compose accepts for a new setup, which follows
# the hand-off contracts (harness.loop.handoff.CONTRACTS):
# * pairs: Plan a change, Delegated research and preparation, and
#   Research from sources to Build in milestones; Research from sources to
#   Research by computation; Build in milestones and Measured
#   optimization to Refine against a rubric;
# * chains of three: each of the three that hand Build in milestones its plan or
#   report, then Refine against a rubric.
# Every other combination is refused before Start, with its reason beside the
# later workflow. For Research from sources to Build in milestones, on
# stand-ins: the sourced report reaches the milestone plan, the task's criteria are
# carried open, and a run killed at the hand-off or after it resumes with the
# research kept and not asked again.

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.decide import ticket_doc
from harness.loop import engine as le
from harness.loop import handoff
from harness.workflow import blueprints as bp
from harness.workflow import stack
from tests.loops import test_loop_handoff as h21
from tests.support import handoff_world as hw
from tests.support import loop_world as lw

PAIRS = {("prepare", "long-horizon"), ("prepare-delegated", "long-horizon"),
         ("evidence-research", "long-horizon"), ("evidence-research", "computational-research"),
         ("long-horizon", "quality-refinement"), ("measured-optimization", "quality-refinement"),
         ("computational-research", "illustrate"), ("computational-research", "author-paper"),
         ("evidence-research", "computational-research", "author-paper")}
CHAINS = {("prepare", "long-horizon", "quality-refinement"),
          ("prepare-delegated", "long-horizon", "quality-refinement"),
          ("evidence-research", "long-horizon", "quality-refinement"),
          ("evidence-research", "computational-research", "illustrate"),
          ("evidence-research", "computational-research", "author-paper"),
          ("computational-research", "illustrate", "author-paper")}
# What each pair hands on, by artifact type (the plan records it).
HANDS = {("prepare", "long-horizon"): ("plan", "document", "plan"),
         ("prepare-delegated", "long-horizon"): ("plan", "document", "plan"),
         ("evidence-research", "long-horizon"): ("report", "sourced report", "plan"),
         ("evidence-research", "computational-research"): ("report", "sourced report", "design"),
         ("long-horizon", "quality-refinement"): ("candidate", "candidate", "produce"),
         ("measured-optimization", "quality-refinement"): ("candidate", "candidate", "produce"),
         ("computational-research", "illustrate"): ("measurements", "evidence", "draw"),
         ("computational-research", "author-paper"): ("report", "sourced report", "write"),
         ("illustrate", "author-paper"): ("figure", "evidence", "write")}


# Returns the ids of every loop blueprint and every research phase blueprint.
def _workflows() -> list[str]:
    bps = bp.blueprints()
    return [b.id for b in bps.values() if b.loop is not None] + [
        x for x in handoff.RESEARCH_PHASES if x in bps]


# Composes `ids` as a new setup would, adding what they need (such as Independent
# review for a loop that offers a candidate) for up to three rounds.
# Returns: the composition, with the final id list in its `asked` attribute.
def _compose(ids):
    ids = list(ids)
    for _ in range(3):
        c = bp.compose(ids)
        need = [i for i in c.issues if i.message.startswith("Needs ")]
        if not need:
            break
        ids += [g[0] for i in need for g in bp.blueprints()[i.component].requires[:1]
                if g[0] not in ids]
    c = bp.compose(ids)
    c.asked = ids
    return c


# Returns the workflow ids of a composition, in order, without the other
# components.
def _route(c) -> tuple[str, ...]:
    ws = set(_workflows())
    return tuple(x for x in c.components if x in ws)


# Checks that the accepted pairs and chains of three are exactly PAIRS and CHAINS,
# the only four-workflow route is research → study → Illustrator → Author, each pair
# compiles to a team, and each pair hands on what HANDS says (Improve a measured result keeps its evaluator).
def test_the_route_table_is_exactly_the_hand_off_contracts():
    ws = _workflows()
    pairs = {_route(c) for a, b in itertools.permutations(ws, 2) if (c := _compose([a, b])).ok}
    assert pairs == PAIRS
    for route in PAIRS:
        assert stack.workflow_team({"stack": _compose(route).asked}) is not None
    chains = {_route(c) for t in itertools.permutations(ws, 3) if (c := _compose(list(t))).ok}
    assert chains == CHAINS
    fours = {_route(c) for t in itertools.combinations(ws, 4) if (c := _compose(list(t))).ok}
    assert fours == {("evidence-research", "computational-research", "illustrate", "author-paper")}
    # Every adjacent hand-off is a contract of the hand-off module, and hands what it says.
    bps = bp.blueprints()
    for route in PAIRS:
        for a, b in itertools.pairwise(route):
            carried = handoff.carried(bps[a], bps[b])
            assert any((got["artifact"], got["type"], got["into"]) == HANDS[(a, b)]
                       for got in carried), (a, b, carried)
    assert handoff.keeps("measured-optimization", "quality-refinement") == ["evaluator"]


# Checks that every other ordered pair (the reverse of an accepted pair is skipped)
# is refused with a worded reason beside one of its workflows, and that compiling it
# for Start raises StackError with that reason.
def test_every_other_combination_is_refused_before_start_with_its_reason():
    ws = _workflows()
    for a, b in itertools.permutations(ws, 2):
        c = _compose([a, b])
        if _route(c) in PAIRS or (b, a) in PAIRS:
            continue
        assert not c.ok and c.issues, (a, b)
        said = " ".join(i.message for i in c.issues)
        # A reason, in words, beside a workflow: never a bare refusal.
        assert all(i.component in (a, b) for i in c.issues), (a, b, said)
        assert re.search(r"cannot follow|Cannot be combined|has no use here|Does not run|"
                         r"Must come after|Runs only|takes nothing", said), (a, b, said)
        # Start compiles the same stack, and refuses it with those words.
        with pytest.raises(stack.StackError) as refused:
            stack.workflow_team({"stack": c.asked})
        assert c.issues[0].message in str(refused.value)


# ------------------------------------------------------------ Research from sources -> Long-horizon

IDS = ["evidence-research", "long-horizon", "independent-review"]


# Raised to simulate the process dying; a BaseException, so handlers of Exception
# do not catch it.
class _Killed(BaseException):
    pass


# Builds stand-in agents answering the research-site fixture's research answers,
# the hand-off milestone plan and milestone builds.
# Returns: (agents, sources by id from the fixture's pages).
def _agents(repo):
    from tests.loops import test_loop_workflows_run as tr

    f = tr.FIX / "research-site"
    ans = {k: json.loads((f / "answers" / f"{k}.json").read_text())
           for k in ("questions", "findings", "support", "report")}

    # Returns the fixture findings for the question named in the request.
    def helper(req):
        return ans["findings"][re.search(r"Question (Q\d+)", req.message).group(1)]

    pages = json.loads((f / "expected.json").read_text())["pages"]
    sources = {sid: tr._page_text(f / "pages" / name) for sid, name in pages.items()}
    return lw.Standin(repo, calls={
        "decompose": [ans["questions"]], "investigate": [helper], "follow_up": [helper],
        "support": [ans["support"]], "synthesize": [ans["report"]], "plan": [hw.milestones()]},
        builds={"increment": [hw.by_milestone]}), sources


# Runs the Research from sources, Build in milestones and Review independently
# phases for `run_id` with the handoff_world ticket and judge.
# Returns: (outcome, audit log).
def _run(tmp: Path, repo, agents, sources, *, run_id, resumed_from="", seen=None):
    runs = tmp / "runs"
    log = lw.audit_for(runs, run_id, resumed_from=resumed_from)
    agents.run_dir = runs / run_id
    t, _ = ticket_doc.parse(hw.TICKET)
    out = asyncio.run(le.run(
        ticket=t, config=lw.Config(repo), config_path=tmp / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id=run_id,
        resumed_from=resumed_from, agents=agents, phases=hw.phases(IDS),
        run_limits=hw.run_bounds(IDS), judge_fn=h21._judge(seen if seen is not None else []),
        sources=sources))
    return out, log


# Returns the requests the agents saw in the research states.
def _research_calls(agents) -> list:
    return [r for r in agents.seen if getattr(r, "state", "") in
            ("decompose", "investigate", "follow_up", "support", "synthesize")]


# Checks that research hands on to Build in milestones: the hand-off carries the
# verified claim count, the report with its sha256, the criteria open and the
# constraints; the milestone plan request lists the verified claims; and there is
# one final verdict.
def test_evidence_research_hands_its_sourced_report_to_the_milestone_plan(tmp_path):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents, sources = _agents(repo)
    seen: list = []
    out, log = _run(tmp_path, repo, agents, sources, run_id="run-e1", seen=seen)
    assert out.status == "awaiting_approval", out
    assert [(e["blueprint"], e["kind"], e["status"]) for e in lw.lines(log, "loop_outcome")] == [
        ("evidence-research", "completed", "handed_on"),
        ("long-horizon", "completed", "awaiting_approval")]
    [h] = lw.lines(log, "loop_handoff")
    up = h21._doc_of(log.dir, "evidence-research")
    verified = sorted(c for c, v in up["facts"]["claims"].items()
                      if v["verified"] and v.get("support") == "supports")
    assert (h["from_blueprint"], h["to_blueprint"], h["carried"]["claims"]) == (
        "evidence-research", "long-horizon", len(verified))
    report = h["carried"]["report"]
    assert report["sha256"] == hashlib.sha256((log.dir / report["path"]).read_bytes()).hexdigest()
    # The task's criteria are carried open: nothing upstream verified them.
    assert [(r["id"], r["status"]) for r in h["carried"]["requirements"]] == [
        ("AC1", "open"), ("AC2", "open"), ("AC3", "open")]
    assert h["carried"]["constraints"] == ["C1", "C2"]
    # The milestone plan is told the verified claims with their sources.
    [plan] = [r for r in agents.seen if getattr(r, "state", "") == "plan"]
    assert "PRIOR WORK FROM RESEARCH FROM SOURCES" in plan.message
    for cid in verified:
        assert f"- {cid}: " in plan.message
    # One final verdict, on Build in milestones's candidate.
    assert [f for *_x, f in seen].count(True) == 1


# Checks that a run killed at the hand-off or in the later loop resumes without
# any new research call or research loop, with a hand-off carrying the claims
# (taken up from the first run when it was recorded), and plan requests holding
# the prior research.
@pytest.mark.parametrize("when", ["at-the-handoff", "in-the-later-loop"])
def test_a_killed_report_route_resumes_with_the_research_kept(tmp_path, monkeypatch, when):
    repo = lw.make_repo(tmp_path, hw.repo_files())
    agents, sources = _agents(repo)
    if when == "at-the-handoff":
        real = le._handoff_for

        # Stand-in for the engine's hand-off step that raises _Killed.
        def dying(*a, **kw):
            raise _Killed()

        monkeypatch.setattr(le, "_handoff_for", dying)
    else:
        real_build = agents.build

        # Stand-in build that raises _Killed on an increment and builds anything else.
        async def dying_build(req):
            if getattr(req, "state", "") == "increment":
                raise _Killed()
            return await real_build(req)

        monkeypatch.setattr(agents, "build", dying_build)
    with pytest.raises(_Killed):
        _run(tmp_path, repo, agents, sources, run_id="run-k1")
    asked = len(_research_calls(agents))
    assert asked
    first = lw.lines(lw.audit_for(tmp_path / "runs", "run-k1"))
    handed = [e for e in first if e["event"] == "loop_handoff"]
    assert len(handed) == (0 if when == "at-the-handoff" else 1)
    if when == "at-the-handoff":
        monkeypatch.setattr(le, "_handoff_for", real)
    else:
        monkeypatch.setattr(agents, "build", real_build)
    out, log = _run(tmp_path, repo, agents, sources, run_id="run-k2", resumed_from="run-k1")
    assert out.status == "awaiting_approval", out
    # Nothing of the research again: no question, search, support or synthesis.
    assert len(_research_calls(agents)) == asked
    # The research loop is not entered again; only Build in milestones ends here.
    assert "evidence-research" not in [e["blueprint"] for e in lw.lines(log, "loop_started")]
    assert [e["blueprint"] for e in lw.lines(log, "loop_outcome")] == ["long-horizon"]
    [h] = lw.lines(log, "loop_handoff")
    assert h["from_blueprint"] == "evidence-research" and h["carried"]["claims"] > 0
    if handed:
        # Recorded before the kill: taken up as it was, the same artifact.
        assert (h["taken_up_from"], h["sha256"]) == ("run-k1", handed[0]["sha256"])
    plans = [r for r in agents.seen if getattr(r, "state", "") == "plan"]
    assert plans and all("PRIOR WORK FROM RESEARCH FROM SOURCES" in r.message for r in plans)
