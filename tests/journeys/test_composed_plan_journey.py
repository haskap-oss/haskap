# tests/journeys/test_composed_plan_journey.py
# Purpose: Runs a composed plan (prepare, long-horizon, quality-refinement,
#   browser-validation, independent-review) as real sandboxed runs on stand-ins and
#   checks each hand-off and the shared final verdict.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The world comes from tests/support/loop_compose_journeys.py, on a small web
# application. Research and preparation's plan reaches Long-horizon project's
# milestone plan; Long-horizon project builds and verifies two milestones with
# no review, browser check or gate of its own; Quality refinement adopts the
# verified candidate without a rebuild and builds its revision on that commit.
# The shared final verdict (acceptance tests, the browser worker in Chrome, the
# independent reviews, the dependency check and the gate) runs once, on the
# final candidate. Documentation does not report on the revision's build: a
# failed role, recorded as such, and the run goes on. Pauses, kills and
# incomplete upstream loops at a hand-off are covered in
# tests/loops/test_loop_handoff.py. An incompatible combination is refused on
# the setup page and at Start before any run exists.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import loop_journeys as lj

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns: The rows of run_dir/audit.jsonl.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Returns: Each loop's last state version in this run's directory, keyed by blueprint
#   (the origin version is skipped).
def _states(run_dir: Path) -> dict[str, dict]:
    from harness.loop import state

    out: dict[str, dict] = {}
    for v in state.versions(run_dir):
        if v.get("reason") == "origin":
            continue
        doc = state.read(run_dir, v["version"])
        out[doc["workflow"]["blueprint"]] = doc
    return out


# Returns: The scripted builder requests that asked for the milestone plan
#   (MilestonesOut).
def _milestone_requests(w) -> list[dict]:
    return [r for r in w.script.log if r["role"] == "builder" and "MilestonesOut" in r["text"]]


# Module-scoped fixture: one run of the composed stack
# (loop_compose_journeys.preferred()); its world is closed after the module.
# Errors: Skips when the browser roles cannot run here (through _need_browser).
@pytest.fixture(scope="module")
def preferred(tmp_path_factory):
    from tests.planning.test_specialists import _need_browser
    from tests.support import loop_compose_journeys as lcj

    _need_browser()
    out = lcj.preferred(tmp_path_factory.mktemp("compose") / "w")
    try:
        yield out
    finally:
        out["world"].close()


# The composed run hands the plan and then the verified candidate on, runs the final
# verdict once on the final candidate, records Documentation's revision failure, and
# Activity and the Graph show exactly that failure.
def test_the_preferred_stack_hands_each_artifact_on_and_verifies_the_final_candidate(preferred):
    w, run_dir = preferred["world"], preferred["run_dir"]
    audit = _audit(run_dir)
    [ticket] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert ticket["status"] == "awaiting_approval", ticket
    [post] = [e for e in audit if e["event"] == "postrun_result"]
    assert post["state"] == "passed", [e for e in audit if e["event"] == "postrun_failed"]
    order = [(e["event"], e.get("blueprint") or e.get("to_blueprint")) for e in audit
             if e["event"] in ("approaches", "loop_handoff", "loop_started", "loop_outcome")]
    assert order == [("approaches", None), ("loop_handoff", "long-horizon"),
                     ("loop_started", "long-horizon"), ("loop_outcome", "long-horizon"),
                     ("loop_handoff", "quality-refinement"), ("loop_started", "quality-refinement"),
                     ("loop_outcome", "quality-refinement")], order
    ends = [(e["blueprint"], e["kind"], e["status"]) for e in audit if e["event"] == "loop_outcome"]
    assert ends == [("long-horizon", "completed", "handed_on"),
                    ("quality-refinement", "completed", "awaiting_approval")]
    plan_h, cand_h = [e for e in audit if e["event"] == "loop_handoff"]
    # Research's plan reached the milestone plan's request.
    [approaches] = [e for e in audit if e["event"] == "approaches"]
    assert plan_h["carried"]["approaches"] == [a["id"] for a in approaches["approaches"]]
    asked = _milestone_requests(w)
    assert asked and "THE PLAN FROM RESEARCH AND PREPARATION" in asked[0]["text"]
    assert approaches["approaches"][0]["summary"][:40] in asked[0]["text"]
    # The verified long-horizon candidate is what was handed, and adopted.
    st = _states(run_dir)
    up, down = st["long-horizon"], st["quality-refinement"]
    judged = up["facts"]["judged"]
    assert (cand_h["candidate_id"], cand_h["commit"]) == (judged["candidate_id"], judged["commit"])
    assert cand_h["words"].startswith(f"Handed candidate {judged['candidate_id']}")
    adopted = down["candidates"][0]
    assert adopted["adopted_from"]["candidate_id"] == judged["candidate_id"]
    assert adopted["commit"] == judged["commit"]
    # No build for the refinement's first version: increments, then the revision.
    assert preferred["builds"].states == ["increment", "increment", "revise"]
    builds = {e["round"]: e for e in audit if e["event"] == "build"}
    assert sorted(builds) == [1, 2, 3]
    assert builds[3]["parent_ref"] == judged["commit"]        # built on the handed commit
    final = down["candidates"][-1]
    assert final["candidate_id"] != judged["candidate_id"] and final.get("round") == 3
    assert [x["candidate_id"] for x in final["lineage"]] == [judged["candidate_id"]]
    # The shared final verdict: once, on the final candidate only.
    for ev in ("verdict", "gate", "app_launch", "dependency_check"):
        assert {e["round"] for e in audit if e["event"] == ev} <= {3}, ev
    assert sorted(e["role"] for e in audit if e["event"] == "verdict") == [
        "architecture_reviewer", "security_reviewer"]
    [gate] = [e for e in audit if e["event"] == "gate"]
    assert gate["failures"] == ["human_approval"] and gate["branch"] == builds[3]["branch"]
    [browser] = [e for e in audit if e["event"] == "specialist_checked"
                 and e["role"] == "browser_acceptance"]
    assert (browser["round"], browser["outcome"]) == (3, "passed")
    assert [(a["id"], a["passed"], a["actual"]) for a in browser["assertions"]] == [
        ("A1", True, "0"), ("A2", True, "1")]
    assert preferred["browser"].sessions == 1
    assert [(e["round"], e["stage"]) for e in audit if e["event"] == "stage_skipped"
            and e["stage"] == "dependency_check"] == [(3, "dependency_check")]
    # Fresh verification on the final candidate: its own completeness, with the
    # acceptance criteria verified on its commit (carried from upstream, never
    # counted for it).
    comp = [e for e in audit if e["event"] == "completeness" and e["round"] == 3]
    assert comp and comp[-1]["complete"]
    items = {i["id"]: i for i in down["ledger"]["items"]}
    for rid in ("AC1", "AC2"):
        assert items[rid]["status"] == "verified" and items[rid]["verified"]["commit"] == final["commit"]
        assert items[rid]["carried"]["candidate_id"] == judged["candidate_id"]
    # Each loop's report is its own.
    for d, name in (("0-long-horizon", "Long-horizon project"), ("1-quality-refinement",
                                                                  "Quality refinement")):
        assert name in (run_dir / "loop" / "phases" / d / "report.md").read_text()
    # Documentation reports on each build its rule applies to (the task names
    # the README): nothing to change, with why. The exception is the
    # revision's build, where it never reports its work: a failed role, said
    # as such, and the run goes on (the missing-report case). Nothing else
    # failed.
    docs = [(e["round"], e["outcome"]) for e in audit if e["event"] == "documentation_update"]
    assert docs == [(1, "unchanged"), (2, "unchanged"), (3, "failed")], docs
    errors = [e for e in audit if e["event"] == "role_ended" and e.get("outcome") == "error"]
    assert errors and {(e["role"], e.get("round")) for e in errors} == {("documentation", 3)}, errors
    assert all(e["detail"] == "the agent stopped without reporting its work" for e in errors), errors
    # Activity says it where the record does, and only there: the revision's
    # Documentation failed, with why; the milestones' are done.
    from harness.ui import reader, run_graph

    said = {(t["round"], t["state"], t.get("error") or "") for t in reader.live_view(run_dir)["timeline"]
            if t.get("role") == "documentation" and t.get("kind") == "agent"}
    assert said == {(1, "done", ""), (2, "done", ""),
                    (3, "failed", "the agent stopped without reporting its work")}, said
    # The Graph: a Documentation card beside every build of every loop (the
    # role is the team's), never beside an adopted candidate; each of its
    # calls is listed with its own build round and state, and a card holding
    # a failed call is drawn failed. Nothing else is drawn failed, and every
    # card is joined to the flow.
    g = run_graph.build(run_dir)
    cards = {n["id"]: n for n in g["nodes"] if n.get("role") == "documentation"}
    assert set(cards) == {f"state:{bp}:{s}:documentation" for bp, s in (
        ("long-horizon", "increment"), ("long-horizon", "repair"), ("long-horizon", "final_repair"),
        ("quality-refinement", "revise"))}, sorted(cards)
    lines = {int(x.split(" · round ")[1].split(" · ")[0]): (cid, x.rsplit(" · ", 1)[1])
             for cid, n in cards.items() for x in n.get("calls_list") or []}
    want = {1: "ok", 2: "ok", 3: "failed"}
    assert {r: s for r, (_c, s) in lines.items()} == want, lines
    assert lines[3][0] == "state:quality-refinement:revise:documentation", lines
    for cid, n in cards.items():
        said = [x.rsplit(" · ", 1)[1] for x in n.get("calls_list") or []]
        assert (n["state"] == "failed") == ("failed" in said), (cid, n["state"], said)
        assert n["state"] in ("failed", "completed") if said else n["state"] == "not_reached", n
    # The failed card's note is its call's own error (Activity's), the rule in its details.
    revise = cards["state:quality-refinement:revise:documentation"]
    assert errors[0]["detail"].lower() in revise["detail"].lower() and revise.get("rule"), revise
    others = [n["state"] for n in g["nodes"]
              if n.get("kind") in ("agent", "helper") and n.get("role") != "documentation"]
    assert "failed" not in others, others
    ends = {x for e in g["edges"] for x in (e["from"], e["to"])}
    assert not [n["id"] for n in g["nodes"] if not n.get("parent") and n["id"] not in ends]


# Quality refinement after Evidence-based research is refused on the setup page with its
# reason and by the workflow check, no run is created, and the compatible stack passes.
def test_an_incompatible_combination_is_refused_before_start(tmp_path):
    w = lj.JourneyWorld(tmp_path / "w", script=lj.Scripted(), kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        from tests.support import loop_compose_journeys as lcj

        sid = lj.task(w, lcj.TICKET, "Fix the counter and its README")
        ids = ["evidence-research", "quality-refinement", "independent-review"]
        setup = w.state.setup(sid, 1, stack=ids)
        rows = setup["stack_view"]["components"]
        assert not setup["stack_view"]["ok"]
        assert [r["id"] for r in rows if r["problem"]] == ["quality-refinement"], rows
        assert rows[1]["problem"].startswith(
            "Quality refinement cannot follow Evidence-based research in one run: it takes a "
            "candidate only from Long-horizon project"), rows
        params = w.state.setup(sid, 1, stack=ids[1:])["parameters"]
        checked = w.state.workflow_check(parameters={**params, "stack": ids,
                                                     "allowance_approved": True}, version=4)
        assert not checked["ok"], checked
        assert any("cannot follow Evidence-based research" in p["message"]
                   for p in checked.get("problems", [])), checked
        assert not list(Path(w.state.runs_root).glob("run-*"))
        # The compatible stack is set up and passes the same check.
        ok = w.state.setup(sid, 1, stack=lcj.STACK)
        assert ok["stack_view"]["ok"], ok["stack_view"]
    finally:
        w.close()
