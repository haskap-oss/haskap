# tests/ui/test_investigate_words.py
# Purpose: Checks how the run page says investigations and report loops.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Research's answer is said as recorded: approaches proposed, or none (in a warning,
# never green); a send-back of a placeholder answer, and the answer after it, read
# plainly. Where a run stopped is the stage's name ("during research"), never its
# internal word ("compare"). An investigation that wrote its report has nothing "not
# reached"; one that stopped in research names only what came after it. A report loop's
# build whose suite collected nothing, where the record says no tests were required of
# it, reads "no tests to run" in a neutral state; the report_loop exemption has words of
# its own. A loop's answer call (the builder's structured answer on a read-only snapshot
# of its commit) says what it stated, not "finished without a change".
# SIMULATED records, written by the harness's own writer; no agent ran.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.record import events
from harness.ui import context_view as cv
from harness.ui import reader, story
from harness.workflow import blueprints as bp_mod
from harness.workflow import definition as wf
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("investigate-words")
NOTE = ("Research's answer is not a finished report: it returned no approaches; it calls its "
        "own answer a placeholder")
INVESTIGATE_STEPS = [{"id": "ticket", "kind": "check", "after": []},
                     {"id": "research", "kind": "agent", "after": ["ticket"], "slot": "research"},
                     {"id": "report", "kind": "check", "after": ["research"]},
                     {"id": "read", "kind": "human", "after": ["report"]}]


# Returns a team workflow definition with the given steps and no escalation slot, with
# stack set when given.
def _definition(steps: list[dict], **stack) -> dict:
    d = gw.team(helpers={})
    d["steps"] = steps
    # An investigation's and a loop's team: no escalation summary of a build's.
    d["slots"] = [sl for sl in d["slots"] if sl.get("role") != "escalation"]
    if stack:
        d["stack"] = stack
    return d


# Writes an investigation run whose first Research answer is a placeholder that Haskap
# sends back once.
# Inputs: repaired gives a second answer with two approaches and a written report;
# otherwise the answer is still a placeholder and the run fails in research.
# Returns: the run folder.
def investigation(root: Path, run_id: str, *, repaired: bool) -> Path:
    rd = root / run_id
    rd.mkdir(parents=True)
    sha = wf.save(rd, _definition(INVESTIGATE_STEPS))
    recs = [af.run_start(workflow_sha256=sha), events.TicketValidated(ticket_id="T-1"),
            af.role_started(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None, round=None),
            events.LedgerFinding(ticket_id="T-1", finding_id="R1", detector="placeholder",
                                 requirement_ids=["AC1"], detail=NOTE, blocking=True, agent="research",
                                 iteration=1),
            events.RepairRequested(ticket_id="T-1", iteration=1, attempt=1, requirement_ids=["AC1"],
                                   finding_ids=["R1"], agent="research"),
            af.role_ended(stage="compare", role="rnd_compare", ticket_id=None, builder_id=None, round=None)]
    if repaired:
        recs += [events.Approaches(ticket_id="T-1", offered=[], approaches=[
                     {"id": f"A{i}", "overview": "simulated", "tradeoffs": "", "risks": ""} for i in (1, 2)]),
                 events.InvestigationReport(ticket_id="T-1", revision="0" * 40, path="report.md",
                                            stages=["compare"]),
                 af.outcome("report_ready")]
    else:
        recs += [events.LedgerFinding(ticket_id="T-1", finding_id="R2", detector="placeholder",
                                      requirement_ids=["AC1"], detail=NOTE, blocking=True,
                                      agent="research", iteration=2),
                 events.StallDiagnosed(ticket_id="T-1", iteration=2, cause="model_output",
                                       signals=["after the send-back, still: it returned no approaches"],
                                       action="stopped without a report"),
                 events.RunFailed(stage="compare", outcome="agent_failed",
                                  detail="Research gave no usable report (simulated)")]
    return af.write(rd, *recs, af.run_end())


SPEC = {"start": "design", "states": {
    "design": {"action": "call", "agent": "investigator", "schema": "PreregistrationOut",
               "next": [{"else": "experiment"}]},
    "experiment": {"action": "build", "agent": "investigator", "next": [{"else": "done"}]},
    "done": {"action": "end", "outcome": "completed"}}}


# Writes a computational-research report loop: the builder's design answer on its
# commit, then a build whose suite collects nothing.
# Inputs: required is what the report_loop exemption records of its tests (None: no
# exemption is recorded).
# Returns: the run folder.
def report_loop(root: Path, run_id: str, *, required: bool | None) -> Path:
    rd = root / run_id
    rd.mkdir(parents=True)
    steps = [{"id": "ticket", "kind": "check", "after": []}, {"id": "loop", "kind": "loop", "after": ["ticket"]},
             {"id": "report", "kind": "check", "after": ["loop"]}, {"id": "read", "kind": "human", "after": ["report"]}]
    sha = wf.save(rd, _definition(steps, components=["computational-research"], plan_sha256="", plan={
        # This build's machine digest: a plan recording another machine is unsupported
        # (harness.record.run_build).
        "phases": [{"blueprint": "computational-research", "loop": SPEC,
                    "loop_sha256": bp_mod.blueprint("computational-research").loop.sha256(), "roles": [
            {"key": "investigator", "role": "builder", "slots": ["builder-a"]}]}]}))
    recs = [af.run_start(workflow_sha256=sha),
            events.LoopStarted(ticket_id="T-1", blueprint="computational-research", spec_sha256="e" * 64,
                               scope_sha256="a" * 64, state_version=1),
            # The design answer: asked of the builder on a read-only snapshot of its commit.
            af.role_started(builder_id="builder-a", candidate_id="candidate-a-b1", round=None),
            af.role_ended(builder_id="builder-a", candidate_id="candidate-a-b1", round=None),
            events.ContextSupplied(ticket_id="T-1", agent="builder-a", role="builder", conversation_id="c1",
                                   kind="brief", brief_sha256="b" * 64, state_version=2, chars=100,
                                   commit="eb03ef5e4c27f9f3ad193af3b5e75f7e1de0c40e"),
            events.LoopDecision(ticket_id="T-1", blueprint="computational-research", iteration=0,
                                from_state="design", to_state="experiment", guard="else", reason="",
                                state_version=3),
            af.round_start(1),
            af.role_started(candidate_id="candidate-a"),
            af.role_ended(candidate_id="candidate-a"),
            events.CheckStarted(check="tests", ticket_id="T-1", round=1, candidate_id="candidate-a"),
            events.CheckEnded(check="tests", outcome="collected_nothing", duration_ms=100, ticket_id="T-1",
                              round=1, candidate_id="candidate-a", detail="no tests ran"),
            events.CheckStarted(check="efficacy", ticket_id="T-1", round=1, candidate_id="candidate-a"),
            events.CheckEnded(check="efficacy", outcome="unverified", duration_ms=100, ticket_id="T-1",
                              round=1, candidate_id="candidate-a", detail="the candidate added no test"),
            af.build(branch="b1", candidate_id="candidate-a", tests_passed=False,
                     efficacy_outcome="unverified")]
    if required is not None:
        recs.append(events.EfficacyExempted(ticket_id="T-1", round=1, branch="b1", reason="report_loop",
                                            detail="research code (simulated)", already_failing=[],
                                            base_ref="0" * 40, tests_not_required=not required))
    recs += [events.LoopOutcome(ticket_id="T-1", blueprint="computational-research", kind="completed",
                                status="report_ready", detail="Every required item is verified (3 verified).",
                                iterations=1, state_version=9),
             af.outcome("report_ready"), af.run_end()]
    return af.write(rd, *recs)


# Returns the run's live view with role names applied.
def _live(rd: Path) -> dict:
    return cv.with_names(reader.live_view(rd), rd)


# Returns the n-th agent row of role in the live view's timeline.
def _agent(lv: dict, role: str, n: int = 0) -> dict:
    return [o for o in lv["timeline"] if o["kind"] == "agent" and o["role"] == role][n]


# Returns the labels of the steps the live view lists as not reached.
def _not_reached(lv: dict) -> list[str]:
    return [s["label"] for o in lv["timeline"] if o.get("event") == "not_reached" for s in o["steps"]]


# Research's row counts its approaches and send-back (a warning when none), and the
# send-back is said once in plain words.
def test_research_says_what_its_answer_held_and_that_it_was_sent_back(tmp_path):
    bad = _live(investigation(tmp_path / "runs", "run-bad", repaired=False))
    good = _live(investigation(tmp_path / "runs", "run-good", repaired=True))
    r = _agent(bad, "rnd_compare")
    assert r["result"] == {"approaches": 0, "offered": 0, "sent_back": 1} and r["state"] == "warning"
    g = _agent(good, "rnd_compare")
    assert g["result"]["approaches"] == 2 and g["result"]["sent_back"] == 1 and g["state"] == "done"
    words = [o["words"] for o in good["timeline"] if o.get("event") == "loop"]
    assert words[0] == NOTE + "."              # said once, no heading in front of it
    assert words[1] == ("Sent back to Research: it returned no approaches; it calls its own answer "
                        "a placeholder (AC1).")


# A run that stopped in research says "during research", never the internal stage word
# "compare".
def test_where_it_stopped_is_the_stages_name(tmp_path):
    bad = _live(investigation(tmp_path / "runs", "run-bad", repaired=False))
    assert bad["outcome"]["reason"] == "an agent could not finish during research"
    assert "compare" not in bad["outcome"]["reason"]


# A completed investigation lists nothing as not reached; one stopped in research lists
# only the report steps after it.
def test_an_investigation_that_wrote_its_report_has_nothing_not_reached(tmp_path):
    good = _live(investigation(tmp_path / "runs", "run-good", repaired=True))
    bad = _live(investigation(tmp_path / "runs", "run-bad", repaired=False))
    assert _not_reached(good) == []
    stages = {s["step"]: s["state"] for s in good["execution"]["stages"].values()}
    assert stages["research"] == "completed" and stages["report"] == "completed"
    assert stages["read"] == "waiting"
    # Stopped in research: only what came after it was not reached.
    assert _not_reached(bad) == ["Report written", "You read the report"]


# An empty suite reads not required (skipped) with the report_loop exemption words only
# when the record says no tests were required; otherwise it is a failure.
def test_a_report_loops_tests_are_neutral_only_where_the_record_says_none_were_required(tmp_path):
    waived = _live(report_loop(tmp_path / "runs", "run-waived", required=False))
    kept = _live(report_loop(tmp_path / "runs", "run-kept", required=True))
    t = next(o for o in waived["timeline"] if o.get("check") == "tests")
    assert t["outcome"] == "not_required" and t["state"] == "skipped"
    c = next(c for c in waived["candidates"] if c["candidate_id"] == "candidate-a")
    assert c["tests"]["not_required"] and c["state"] != "failed_check"
    e = next(o for o in waived["timeline"] if o.get("check") == "efficacy")
    assert e["exemption"]["why"] == story.exemption_words("report_loop")["why"]
    assert "measurements and their replication decide" in e["exemption"]["why"]
    # Recorded as required: the empty suite stays a failure.
    k = next(o for o in kept["timeline"] if o.get("check") == "tests")
    assert k["outcome"] == "collected_nothing" and k["state"] == "failed"
    assert _not_reached(waived) == ["Task check"]       # a loop records no task check (said, not hidden)


# A loop's answer call says the design it stated and the commit; the following build is
# still a build.
def test_a_loops_answer_call_says_what_it_stated(tmp_path):
    lv = _live(report_loop(tmp_path / "runs", "run-answer", required=False))
    first = _agent(lv, "builder", 0)
    assert first["result"] == {"answer": "its design (preregistration)", "commit": "eb03ef5e4c"}
    build = _agent(lv, "builder", 1)
    assert build["result"].get("files") == 1             # the build itself is still a build


# ------------------------------------------------------------------ the page

ROWS = """
  await until(() => document.querySelectorAll('[data-part=timeline] li.tl').length > 2, 20000);
  await new Promise(r => setTimeout(r, 300));
  return {rows: [...document.querySelectorAll('[data-part=timeline] li.tl')].map(li => [li.dataset.st || '', li.innerText]),
    head: (document.querySelector('[data-part=run-summary]') || {}).innerText || ''};
"""


# In Chrome, Activity and the summary of both investigations and the report loop say the
# answers, the stop place, the neutral empty suite and the stated design plainly.
# Serves its own UI server on a free port; screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_says_it_plainly(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "inv" / "runs"
    investigation(root, "run-bad", repaired=False)
    investigation(root, "run-good", repaired=True)
    report_loop(root, "run-loop", required=False)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "inv" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 960), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    got = {}
    try:
        signin.open_signed_in(page, base, "/", session=signin.owner_session(base))
        for rid in ("run-bad", "run-good", "run-loop"):
            page.js(f"location.hash = '#run/{rid}/activity'; return 1")
            page.js("await until(() => (document.getElementById('title') || {}).textContent"
                    " && document.querySelector('[data-part=run-summary]'), 20000); return 1")
            got[rid] = page.js(ROWS)
            if SHOTS.name:
                SHOTS.mkdir(parents=True, exist_ok=True)
                page.js("window.scrollTo(0, 0); return 1")
                page.shot(SHOTS / f"investigate-{rid}-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    bad, good, loop = got["run-bad"], got["run-good"], got["run-loop"]
    research = next(r for r in bad["rows"] if "approaches" in r[1] and "Research" in r[1])
    assert "proposed no approaches" in research[1] and research[0] == "warning", research
    assert "Research proposed its approaches" not in str(bad) + str(good)
    assert any("proposed 2 approaches after Haskap sent back its first answer" in r[1] for r in good["rows"])
    assert "during research" in bad["head"] and "compare" not in bad["head"]
    assert "Not reached" not in str(good["rows"])
    assert not any("Research" in r[1] and "Not reached" in r[1] for r in bad["rows"])
    tests = next(r for r in loop["rows"] if "No tests to run" in r[1])
    assert tests[0] == "skipped" and "FAILED" not in tests[1].upper().split("NO TESTS")[0]
    assert any("stated its design (preregistration) for commit eb03ef5e4c" in r[1] for r in loop["rows"])
    assert not any("finished without a change" in r[1] for r in loop["rows"])
