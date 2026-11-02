# tests/loops/test_composed_steps.py
# Purpose: Checks that a workflow made agent by agent runs on the loop engine with real hand-offs:
#   a candidate commit and a recorded document pass from step to step, a missing or invalid
#   declared output sends its work step back within its rounds (told what is missing) and then
#   ends the run saying so, a review sends work back within its revisions, steps run alongside one another
#   and join, a repeated step is bounded, and a visual review answered without image input is
#   refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The machine is compiled from steps by harness.workflow.composed, as a saved workflow's is; the
# agents are SIMULATED stand-ins (tests/support/loop_world.py) that commit real files in real git
# worktrees, and the final judge is a stand-in whose checks pass. The output checks, the records,
# the guards and the outcome are Haskap's own.

from __future__ import annotations

import asyncio
import hashlib
import json

from harness.loop import engine as le
from harness.loop import state
from harness.loop.judge import Verdict
from harness.workflow import composed
from tests.support import loop_world as lw

STEP_FILE = "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"


# Returns: the loop Phase the steps compile to (as a plan records it).
def _phase(steps: list[dict]) -> le.Phase:
    return le.phase_from(0, {"blueprint": composed.COMPONENT, "loop": composed.machine(steps),
                             "roles": composed.phase_roles(steps),
                             "steps": composed.step_table(steps)})


# Stand-in judge: every final check passes on the candidate it is given.
async def _passing_judge(**kw):
    covered = [{"id": "AC1", "status": "covered", "verified_by": "haskap:tests",
                "evidence": [{"kind": "tests", "ref": "rec:tests"}]}]
    return Verdict(completeness={"criteria": covered, "complete": True, "incomplete": [],
                                 "acceptance": {}}, reviewed=True, tests_passed=True,
                   gate_passed=True, gate_failures=[])


# Runs the steps' phase with the stand-in agents. Returns: (outcome, audit log).
def _run(tmp_path, repo, agents, steps, *, ticket=None, run_id="run-steps1", resumed_from="",
         judge=_passing_judge):
    from harness.subscription import request_limit

    runs = tmp_path / "runs"
    log = lw.audit_for(runs, run_id, resumed_from=resumed_from)
    agents.run_dir = runs / run_id
    request_limit.configure(limit=None, run_dir=runs / run_id)
    out = asyncio.run(le.run(ticket=ticket or lw.ticket(new=("calc.py", "model.step")),
                             config=lw.Config(repo), config_path=tmp_path / "c.yaml", stages=None,
                             audit=log, run_id=run_id, resumed_from=resumed_from, agents=agents,
                             phases=[_phase(steps)], judge_fn=judge))
    return out, log


# A StepOut answer.
def _said(report: str, *artifacts: dict, done: bool = True) -> dict:
    return {"report": report, "artifacts": list(artifacts), "done": done}


# A StepReviewOut answer.
def _review(verdict: str, *asks: str) -> dict:
    return {"verdict": verdict, "findings": [{"severity": "blocking", "claim": a, "evidence": []}
                                             for a in asks], "change_requests": list(asks)}


WRITER = {"id": "s1", "agent": "builder", "label": "Calculator builder", "mode": "write",
          "assignment": "Write calc.py with add().",
          "outputs": [{"kind": "candidate"}, {"kind": "files", "path": "calc.py"},
                      {"kind": "document"}]}
READER = {"id": "s2", "agent": "research", "label": "Notes writer", "mode": "read",
          "assignment": "Write usage notes for what s1 made.",
          "inputs": [{"kind": "candidate", "from": "s1"}, {"kind": "document", "from": "s1"}],
          "outputs": [{"kind": "document"}]}
REVIEW = {"id": "s3", "agent": "evaluator", "label": "Calculator reviewer", "mode": "review",
          "of": "s1", "revisions": 1, "inputs": [{"kind": "candidate", "from": "s1"}],
          "outputs": [{"kind": "review-findings"}]}


# J3: two steps pass a real candidate commit and a recorded document; the reviewer sends the
# first version back once and the revision is a new candidate on top of it; Haskap records each
# output with its sha256 and the commit and tree it is in.
def test_steps_hand_a_candidate_and_a_document_on_and_a_review_sends_work_back(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    agents = lw.Standin(
        repo,
        builds={"s1": [lw.write({"calc.py": "def add(a, b):\n    return a - b\n"}),
                       lw.write({"calc.py": "def add(a, b):\n    return a + b\n"})]},
        calls={"s1": [lw.described(_said("calc.py with add", {"kind": "files", "path": "calc.py"},
                                         {"kind": "document", "text": "add(a, b) adds."}),
                                   "calc.py")],
               "s2": [_said("notes", {"kind": "document", "text": "Call add(2, 3) to get 5."})],
               "s3": [_review("revise", "add() subtracts; it must add."), _review("accept")]})
    _out, log = _run(tmp_path, repo, agents, [WRITER, READER, REVIEW])
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed", \
        lw.lines(log, "loop_outcome")[-1]["detail"]
    doc = state.latest(log.dir)
    # The reader was given the writer's recorded document as data, and its commit.
    reader = next(r for r in agents.seen if getattr(r, "state", "") == "s2")
    first = doc["candidates"][0]["commit"]
    assert "add(a, b) adds." in reader.message and reader.commit == first
    # The review sent the work back once: a second build, based on the first candidate.
    builds = [r for r in agents.seen if r.__class__.__name__ == "BuildRequest"]
    assert len(builds) == 2 and builds[1].base_ref == first
    assert "add() subtracts; it must add." in builds[1].brief
    reviews = [r for r in agents.seen if getattr(r, "state", "") == "s3"]
    assert [r.commit for r in reviews] == [first, doc["candidates"][1]["commit"]]
    rec = doc["artifacts"]["steps"]["s1"]
    files = [o for o in rec["outputs"] if o["kind"] == "files"]
    blob = lw.git(repo, "show", f"{rec['commit']}:calc.py")
    assert files[0]["sha256"] == hashlib.sha256((blob + "\n").encode()).hexdigest()
    assert rec["tree"] == lw.git(repo, "rev-parse", f"{rec['commit']}^{{tree}}")
    assert doc["bounds"]["used"]["step_rounds"] == {"s3": 1}


# J3: a step that says it made a CAD model whose candidate holds none is sent back to make it
# within its rounds, told what is missing; when it still has not, the run ends saying so (not
# blocked outside the work) and nothing after it runs.
def test_a_declared_output_missing_from_the_candidate_sends_the_step_back(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    cad = {"id": "s1", "agent": "builder", "label": "CAD Builder", "mode": "write",
           "assignment": "Model the bracket.", "outputs": [{"kind": "cad-model"}]}
    agents = lw.Standin(repo, builds={"s1": [lw.write({"bracket.py": "# source\n"}),
                                             lw.write({"bracket.py": "# source 2\n"})]},
                        calls={"s1": [lw.described(_said("done", {"kind": "cad-model",
                                                                  "path": "bracket.step"}))],
                               "s2": [_review("accept")]})
    _out, log = _run(tmp_path, repo, agents, [cad, {**REVIEW, "id": "s2", "revisions": 0}])
    builds = [r for r in agents.seen if r.__class__.__name__ == "BuildRequest"]
    told = "This step must write bracket.step; it wrote bracket.py (it said it made it)."
    assert len(builds) == 2 and told not in builds[0].brief and told in builds[1].brief
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "target_unmet"
    assert ("CAD Builder must write bracket.step; it wrote bracket.py (it said it made it). "
            "Its rounds were used up.") in end["detail"]
    assert ("call", "s2") not in agents.made
    assert not [b for b in state.latest(log.dir).get("blockers") or () if not b.get("resolved")]


# The Design a CAD part workflow's builder that wrote its model under another name is sent back once
# with exactly what is missing, writes cad/model.py, and the run goes on to Haskap's CAD check
# and the review (the CAD check is a stand-in that passes).
def test_a_cad_builder_without_its_model_file_is_sent_back_to_write_it(tmp_path, monkeypatch):
    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check

    # Stand-in CAD check: passed on the current commit.
    def passed(engine):
        commit = engine.doc["artifacts"]["current"]["commit"]
        engine.facts["cad_check"] = {"passed": True, "state": "passed", "commit": commit}
        return {"state": "passed", "candidate": {"commit": commit}}

    monkeypatch.setattr(cad_check, "for_engine", passed)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    builder = {"id": "s1", "agent": "cad-builder", "label": "Build the model", "mode": "write",
               "outputs": [{"kind": "cad-source", "required": True, "path": "cad/model.py"}]}
    looker = {"id": "s2", "agent": "cad-reviewer", "label": "Review the model in 3D",
              "mode": "review", "of": "s1", "revisions": 2, "needs": ["vision"],
              "cad_view": True, "outputs": [{"kind": "review-findings"}]}
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write({"desk_lamp_joint.py": "PARTS = []\n"}),
                                             lw.write({"cad/model.py": "PARTS = [1]\n"})]},
                        calls={"s1": [_said("model")], "s2": [_review("accept")]},
                        model="anthropic/claude-sonnet-5")
    _out, log = _run(tmp_path, repo, agents, [builder, looker])
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end["detail"]
    builds = [r for r in agents.seen if r.__class__.__name__ == "BuildRequest"]
    assert len(builds) == 2
    assert "This step must write cad/model.py; it wrote desk_lamp_joint.py." in builds[1].brief
    doc = state.latest(log.dir)
    assert builds[1].base_ref == doc["candidates"][0]["commit"]
    assert doc["bounds"]["used"]["step_rounds"] == {"s1": 1}
    assert ("call", "s2") in agents.made


# A STEP file that is not one (no ISO-10303-21 header) is refused by its content, whatever
# its name says. (Haskap's CAD check after the step is a stand-in that passes.)
def test_a_file_of_the_wrong_format_does_not_count_as_the_output(tmp_path, monkeypatch):
    from harness.cad import check as cad_check

    # Stand-in CAD check: passed on the current commit.
    def passed(engine):
        commit = engine.doc["artifacts"]["current"]["commit"]
        engine.facts["cad_check"] = {"passed": True, "state": "passed", "commit": commit}
        return {"state": "passed", "candidate": {"commit": commit}}

    monkeypatch.setattr(cad_check, "for_engine", passed)
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    cad = {"id": "s1", "agent": "builder", "label": "CAD Builder", "mode": "write",
           "outputs": [{"kind": "cad-model", "path": "*.step"}]}
    good = lw.Standin(repo, builds={"s1": [lw.write({"bracket.step": STEP_FILE})]},
                      calls={"s1": [_said("done", {"kind": "cad-model", "path": "bracket.step"})]})
    _out, log = _run(tmp_path, repo, good, [cad])
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed", \
        lw.lines(log, "loop_outcome")[-1]["detail"]
    repo2 = lw.make_repo(tmp_path / "b", {"README.md": "base\n"})
    bad = lw.Standin(repo2, builds={"s1": [lw.write({"bracket.step": "solid mesh\n"}),
                                           lw.write({"bracket.step": "solid mesh 2\n"})]},
                     calls={"s1": [_said("done", {"kind": "cad-model", "path": "bracket.step"})]})
    _out, log2 = _run(tmp_path / "b", repo2, bad, [cad])
    end = lw.lines(log2, "loop_outcome")[-1]
    assert end["kind"] == "target_unmet" and "not a STEP file" in end["detail"]
    builds = [r for r in bad.seen if r.__class__.__name__ == "BuildRequest"]
    assert len(builds) == 2 and ("This step must write a CAD model at bracket.step; "
                                 "bracket.step is not a STEP file") in builds[1].brief


# J5: two steps run alongside one another and join before the next; a repeated step runs again
# until it says it is finished, within its bound, and ends unmet when the bound runs out.
def test_parallel_steps_join_and_a_repeat_is_bounded(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    a = {"id": "s1", "agent": "research", "mode": "read", "outputs": [{"kind": "document"}]}
    b = {"id": "s2", "agent": "research", "mode": "read", "with": "s1",
         "outputs": [{"kind": "document"}]}
    c = {"id": "s3", "agent": "research", "mode": "read",
         "inputs": [{"kind": "document", "from": "s1"}, {"kind": "document", "from": "s2"}],
         "outputs": [{"kind": "document"}], "repeat": {"until": "step_done", "max": 2}}
    doc_a = {"kind": "document", "text": "finding A"}
    doc_b = {"kind": "document", "text": "finding B"}
    agents = lw.Standin(repo, calls={
        "s1": [_said("a", doc_a)], "s2": [_said("b", doc_b)],
        "s3": [_said("half", {"kind": "document", "text": "draft"}, done=False),
               _said("whole", {"kind": "document", "text": "final"})]})
    _out, log = _run(tmp_path, repo, agents, [a, b, c])
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    # Both ran before the step that joins them, which ran twice.
    assert sorted(s for _k, s in agents.made[:2]) == ["s1", "s2"]
    assert [s for _k, s in agents.made[2:]] == ["s3", "s3"]
    again = [e for e in lw.lines(log, "loop_decision") if e["to_state"] == "s3"
             and e["from_state"] == "s3"]
    assert "the step said its work is not finished; rounds left" in again[0]["reason"], again
    joined = next(r for r in agents.seen if r.state == "s3")
    assert "finding A" in joined.message and "finding B" in joined.message
    # Never finished: the bound ends it as unmet after 1 + 2 runs.
    repo2 = lw.make_repo(tmp_path / "b", {"README.md": "base\n"})
    never = lw.Standin(repo2, calls={"s1": [_said("a", doc_a)], "s2": [_said("b", doc_b)],
                                     "s3": [_said("half", {"kind": "document", "text": "x"},
                                                  done=False)]})
    _out, log2 = _run(tmp_path / "b", repo2, never, [a, b, c])
    end = lw.lines(log2, "loop_outcome")[-1]
    assert end["kind"] == "target_unmet", end
    assert [s for _k, s in never.made].count("s3") == 3


# J13 (defence in depth): a review that needs image input, answered by a model that is not
# sent images, is refused; the run ends blocked, never accepted.
def test_a_visual_review_answered_without_images_is_refused(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    look = {"id": "s2", "agent": "evaluator", "label": "Visual reviewer", "mode": "review",
            "of": "s1", "needs": ["vision"], "outputs": [{"kind": "review-findings"}]}
    agents = lw.Standin(repo, builds={"s1": [lw.write({"calc.py": "x = 1\n"})]},
                        calls={"s1": [_said("ok")], "s2": [_review("accept")]},
                        model="glm/glm-5.3")
    _out, log = _run(tmp_path, repo, agents, [{**WRITER, "outputs": []}, look])
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker", end
    assert "needs image input" in end["detail"]
    req = next(r for r in agents.seen if getattr(r, "state", "") == "s2")
    assert req.needs == ("vision",)


# Steps are run from the plan's record: a resumed run rebuilds the machine from the recorded
# phase and takes the finished step up from the journal instead of asking it again.
def test_a_resumed_run_takes_the_recorded_steps_up(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    a = {"id": "s1", "agent": "research", "mode": "read", "outputs": [{"kind": "document"}]}
    b = {"id": "s2", "agent": "research", "mode": "read",
         "inputs": [{"kind": "document", "from": "s1"}], "outputs": [{"kind": "document"}]}
    first = lw.Standin(repo, calls={"s1": [_said("a", {"kind": "document", "text": "A"})],
                                    "s2": [RuntimeError("process ended")]})
    try:
        _run(tmp_path, repo, first, [a, b])
    except RuntimeError:
        pass
    again = lw.Standin(repo, calls={"s2": [_said("b", {"kind": "document", "text": "B"})]})
    _out, log = _run(tmp_path, repo, again, [a, b], run_id="run-steps2", resumed_from="run-steps1")
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    assert again.made == [("call", "s2")]
    assert "A" in again.seen[0].message


# The task's notes (where the person's answers to a step's question are added before the run
# continues) and its project context reach a loop call's brief; project context withheld from
# the run, or switched off for the step's agent, is not given. A confirming evaluation stays
# blind (harness.context.brief.FRESH_EVALUATION) and is not covered here.
def test_loop_briefs_carry_the_task_notes_and_project_context(tmp_path):
    from harness.models import ContextRef

    item = ContextRef(ref="C1", kind="decision", status="user_confirmed",
                      text="Amounts are stored in cents.", source="conversation 3")
    task = lw.ticket().model_copy(update={"notes": "Answer from the person: use metric units.",
                                          "project_context": (item,)})
    step = {"id": "s1", "agent": "research", "mode": "read", "outputs": [{"kind": "document"}]}
    said = [_said("ok", {"kind": "document", "text": "x"})]
    seen = []
    for k, (withheld, own) in enumerate([((), True), (("*",), True), ((), False)]):
        repo = lw.make_repo(tmp_path / str(k), {"README.md": "base\n"})
        agents = lw.Standin(repo, calls={"s1": said})
        cfg = lw.Config(repo)
        cfg.project_context_withheld = withheld
        runs = tmp_path / str(k) / "runs"
        log = lw.audit_for(runs, "run-ctx")
        agents.run_dir = runs / "run-ctx"
        from harness.subscription import request_limit

        request_limit.configure(limit=None, run_dir=agents.run_dir)
        asyncio.run(le.run(ticket=task, config=cfg, config_path=tmp_path / "c.yaml",
                           stages=None, audit=log, run_id="run-ctx", agents=agents,
                           phases=[_phase([{**step, **({} if own else {"context": False})}])]))
        seen.append(agents.seen[0].message)
    assert "use metric units" in seen[0] and "Amounts are stored in cents." in seen[0]
    # Its status in the task's own words, never the record's code.
    assert "confirmed by you" in seen[0] and "user_confirmed" not in seen[0]
    assert "use metric units" in seen[1] and "Amounts are stored in cents." not in seen[1]
    assert "Amounts are stored in cents." not in seen[2]


# The test engineer (Tests first, in a loop or a build) is told the task's notes and the
# project context a test engineer may have, and none when the run withholds it.
def test_the_test_engineer_is_given_the_project_context_it_may_have(tmp_path):
    from types import SimpleNamespace

    from harness.models import ContextRef
    from harness.specialists import engine as specialists

    item = ContextRef(ref="C1", kind="decision", status="accepted",
                      text="Amounts are stored in cents.", roles=("test_engineer",))
    task = lw.ticket().model_copy(update={"notes": "Use metric units.",
                                          "project_context": (item,)})
    said = specialists.test_engineer_message(task, tmp_path,
                                             SimpleNamespace(project_context_withheld=()))
    assert "Use metric units." in said and "Amounts are stored in cents." in said
    held = specialists.test_engineer_message(
        task, tmp_path, SimpleNamespace(project_context_withheld=("test_engineer",)))
    assert "Use metric units." in held and "Amounts are stored in cents." not in held


# Cancelling a run cancels every step of a parallel group that is still working, and a step
# that stops the run (here, a usage limit) cancels its siblings: none is left running.
def test_a_stopped_parallel_group_leaves_no_step_running(tmp_path):
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    started, cancelled = asyncio.Event(), []

    # A step that works until it is cancelled, noting that it was.
    async def slow(req):
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(req.state)
            raise

    # Stand-in agents whose s1 call is slow and whose s2 call stops at a usage limit once s1
    # has started.
    class Agents(lw.Standin):
        async def call(self, req):
            if req.state == "s1":
                return await slow(req)
            await started.wait()
            from harness.subscription import request_limit

            raise request_limit.limited_stop(0)

    a = {"id": "s1", "agent": "research", "mode": "read", "outputs": [{"kind": "document"}]}
    b = {"id": "s2", "agent": "research", "mode": "read", "with": "s1",
         "outputs": [{"kind": "document"}]}
    agents = Agents(repo, calls={})
    from harness.subscription import request_limit

    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-stop")
    agents.run_dir = runs / "run-stop"
    request_limit.configure(limit=None, run_dir=agents.run_dir)

    # Runs the loop; returns what it raised and which steps were cancelled by then (before
    # the event loop's own clean-up could cancel anything).
    async def main():
        try:
            await le.run(ticket=lw.ticket(), config=lw.Config(repo), config_path=tmp_path / "c",
                         stages=None, audit=log, run_id="run-stop", agents=agents,
                         phases=[_phase([a, b])], judge_fn=_passing_judge)
        except BaseException as exc:  # noqa: BLE001 - the limit stop the run pauses on
            return exc, list(cancelled)
        return None, list(cancelled)

    got, by_then = asyncio.run(main())
    assert got is not None and not isinstance(got, BaseExceptionGroup), got
    assert by_then == ["s1"]


# Haskap's CAD check runs after a step that writes CAD source, added by the compiler: a
# failed check sends the work back with what failed, the new version is checked again, and
# a reviewer that looks at CAD models is given the 3D viewer bound to that version's check
# record. Without a check record for the candidate the review is not asked: blocked. The
# CAD check and the viewer's record are stand-ins (harness.cad.check.for_engine,
# harness.agents.cad_view_tool.review_params); the routing is the engine's.
def test_the_cad_check_gates_the_builder_and_binds_the_reviewers_viewer(tmp_path, monkeypatch):
    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check

    builder = {"id": "s1", "agent": "cad-builder", "label": "CAD Builder", "mode": "write",
               "outputs": [{"kind": "cad-source", "path": "cad/model.py"}]}
    looker = {"id": "s2", "agent": "cad-reviewer", "label": "CAD Reviewer", "mode": "review",
              "of": "s1", "revisions": 1, "needs": ["vision"], "cad_view": True,
              "outputs": [{"kind": "review-findings"}]}
    loop = composed.machine([builder, looker])
    assert loop["states"]["s1"]["next"][-1] == {"else": "s1-cad"}
    assert loop["states"]["s1-cad"]["check"] == "cad"
    results = iter([{"state": "failed", "checks": [{"id": "solid_count", "label": "Solids",
                                                    "ok": False, "detail": "no solid"}]},
                    {"state": "passed", "checks": []}])

    # Stand-in CAD check: the next scripted result, bound to the current commit.
    def check(engine):
        rec = next(results)
        commit = engine.doc["artifacts"]["current"]["commit"]
        engine.facts["cad_check"] = {"passed": rec["state"] == "passed", "state": rec["state"],
                                     "commit": commit, "record": ""}
        return {**rec, "candidate": {"commit": commit}}

    bound: list = []

    # Stand-in viewer parameters: bound to the candidate given, or none for no record.
    def params(run_dir, candidate, artifacts):
        bound.append(candidate["commit"])
        return {"candidate": candidate, "artifacts": str(artifacts)} if have_record else None

    monkeypatch.setattr(cad_check, "for_engine", check)
    monkeypatch.setattr(cad_view_tool, "review_params", params)
    have_record = True
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = []\n"}),
                                             lw.write({"cad/model.py": "PARTS = [1]\n"})]},
                        calls={"s1": [_said("model", {"kind": "cad-source",
                                                      "path": "cad/model.py"})],
                               "s2": [_review("accept")]}, model="anthropic/claude-sonnet-5")
    _out, log = _run(tmp_path, repo, agents, [builder, looker])
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed", \
        lw.lines(log, "loop_outcome")[-1]["detail"]
    builds = [r for r in agents.seen if r.__class__.__name__ == "BuildRequest"]
    assert len(builds) == 2 and "Solids: no solid" in builds[1].brief
    review = next(r for r in agents.seen if getattr(r, "state", "") == "s2")
    doc = state.latest(log.dir)
    assert review.cad_review["candidate"]["commit"] == doc["candidates"][1]["commit"] == bound[0]

    results = iter([{"state": "passed", "checks": []}])
    have_record = False
    repo2 = lw.make_repo(tmp_path / "b", {"README.md": "base\n"})
    agents2 = lw.Standin(repo2, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"})]},
                         calls={"s1": [_said("model", {"kind": "cad-source",
                                                       "path": "cad/model.py"})],
                                "s2": [_review("accept")]}, model="anthropic/claude-sonnet-5")
    _out, log2 = _run(tmp_path / "b", repo2, agents2, [builder, looker])
    end = lw.lines(log2, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker" and "no CAD check result" in end["detail"]
    assert ("call", "s2") not in agents2.made


# A CAD Reviewer that cannot verify the model ends the run with its own reason, said plainly
# ("Not verified"), never as a blocker outside the work; the run page's head says the same.
def test_a_review_that_cannot_verify_ends_with_the_reviewers_reason(tmp_path, monkeypatch):
    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check
    from harness.ui import check_words, reader

    # Stand-in CAD check: passed on the current commit.
    def passed(engine):
        commit = engine.doc["artifacts"]["current"]["commit"]
        engine.facts["cad_check"] = {"passed": True, "state": "passed", "commit": commit}
        return {"state": "passed", "candidate": {"commit": commit}}

    monkeypatch.setattr(cad_check, "for_engine", passed)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    builder = {"id": "s1", "agent": "cad-builder", "label": "Build the model", "mode": "write",
               "outputs": [{"kind": "cad-source", "path": "cad/model.py"}]}
    looker = {"id": "s2", "agent": "cad-reviewer", "label": "Review the model in 3D",
              "mode": "review", "of": "s1", "revisions": 2, "needs": ["vision"],
              "cad_view": True, "outputs": [{"kind": "review-findings"}]}
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    blind = {"verdict": "cannot_verify", "change_requests": [], "findings": [
        {"severity": "blocking", "claim": "cad_view and measure were not available."}]}
    agents = lw.Standin(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"})]},
                        calls={"s1": [_said("model")], "s2": [blind]},
                        model="anthropic/claude-sonnet-5")
    _out, log = _run(tmp_path, repo, agents, [builder, looker])
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker"
    assert end["detail"] == ("Not verified: The reviewer could not verify the model: cad_view "
                             "and measure were not available.")
    assert "outside" not in end["detail"] and "external blocker" not in end["detail"]
    rows = lw.lines(log)
    said = check_words.ending("blocked_external", rows)
    assert said["label"] == "Not verified" and said["next"].startswith(
        "The reviewer could not verify the model: cad_view and measure were not available.")
    assert reader.status_label("blocked_external", rows) == "Not verified"
    phase = reader.gate_ending("blocked_external", rows, {"phase": "blocked", "label": "x"})
    assert phase["unverified"] and phase["label"] == "Not verified"


# A criterion only the CAD Reviewer's 3D review can show (records:cad_review) is put to the
# reviewer in its brief; the criteria it states met are kept with its review of that commit
# (one not given to it is dropped); Haskap's completeness then counts it covered as
# reviewer-judged (Approve: "Reviewer-supported only", never verified by a measurement), and a
# plan without a CAD review refuses such a criterion before any work.
def test_a_cad_reviewer_judged_criterion_is_kept_as_reviewer_judged(tmp_path, monkeypatch):
    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check
    from harness.decide import completeness, criteria_plan, execution_evidence
    from harness.models import CriterionCheck

    # Stand-in CAD check: passed on the current commit.
    def passed(engine):
        commit = engine.doc["artifacts"]["current"]["commit"]
        engine.facts["cad_check"] = {"passed": True, "state": "passed", "commit": commit}
        return {"state": "passed", "candidate": {"commit": commit}}

    monkeypatch.setattr(cad_check, "for_engine", passed)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    builder = {"id": "s1", "agent": "cad-builder", "label": "Build the model", "mode": "write",
               "outputs": [{"kind": "cad-source", "path": "cad/model.py"}]}
    looker = {"id": "s2", "agent": "cad-reviewer", "label": "Review the model in 3D",
              "mode": "review", "of": "s1", "revisions": 2, "needs": ["vision"],
              "cad_view": True, "outputs": [{"kind": "review-findings"}]}
    hooks = "The lid has two snap hooks on its long sides."
    t = lw.ticket(criteria=("The box measures 64 x 44 x 24 mm.", hooks), new=("cad/model.py",))
    t = t.model_copy(update={"criteria_checks": (CriterionCheck(id="AC2",
                                                                verify_by="records:cad_review"),)})
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    seen = {"verdict": "accept", "change_requests": [], "criteria_met": ["ac2", "AC9"],
            "findings": [{"severity": "minor", "claim": "Two hooks on the long sides, seen in "
                          "the iso view and the z section.", "evidence": []}]}
    agents = lw.Standin(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"})]},
                        calls={"s1": [_said("model")], "s2": [seen]},
                        model="anthropic/claude-sonnet-5")
    _out, log = _run(tmp_path, repo, agents, [builder, looker], ticket=t)
    review = next(r for r in agents.seen if getattr(r, "state", "") == "s2")
    assert "CRITERIA YOUR 3D REVIEW JUDGES" in review.message and hooks in review.message
    doc = state.latest(log.dir)
    assert doc["artifacts"]["steps"]["s2"]["criteria_met"] == ["AC2"]
    build = type("B", (), {"candidate_id": doc["candidates"][-1]["candidate_id"]})()
    row = execution_evidence.cad_review_row(log.dir, build, "AC2")
    assert row["passed"] is True and "reviewer-judged" in row["detail"], row
    assert execution_evidence.cad_review_row(log.dir, build, "AC1")["passed"] is None
    crit = completeness.criteria_of(t)[0]
    rep = completeness.assess(crit, execution=[{**row, "criteria": ["AC2"]}],
                              kinds=criteria_plan.resolve(t))
    ac2 = next(c for c in rep.criteria if c["id"] == "AC2")
    assert ac2["status"] == "covered" and ac2["verified_by"] == "cad-reviewer", ac2
    assert ac2["state"] == "reviewer_only" and \
        completeness.acceptance_class(ac2["state"]) == "reviewer_supported"
    assert "reviewer-judged, not measured" in ac2["reason"]
    cap = criteria_plan.capabilities(components=["agent-steps"], workflow="loop")
    assert any("has no CAD review" in p for p in criteria_plan.problems(t, cap))
    assert not criteria_plan.problems(t, {**cap, "cad_review": True})


# Request changes on a workflow made agent by agent: the revision run takes nothing up from
# the run it revises, its first build starts from the reviewed candidate with what the person
# asked to change, and the new candidate's lineage names the one it revises.
def test_a_revision_builds_on_the_reviewed_candidate(tmp_path):
    from harness.record import revision

    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    step = {**WRITER, "outputs": [{"kind": "files", "path": "calc.py"}]}
    first = lw.Standin(repo, builds={"s1": [lw.write({"calc.py": "x = 1\n"})]},
                       calls={"s1": [_said("v1", {"kind": "files", "path": "calc.py"})]})
    _run(tmp_path, repo, first, [step], run_id="run-r1")
    doc = state.latest(tmp_path / "runs" / "run-r1")
    cand = doc["candidates"][-1]
    rev = {"revision": 2, "parent_run_id": "run-r1", "feedback": "Make x two.",
           "instructions": "Change x to 2; keep everything else.", "findings": "",
           "baseline": {"candidate_id": cand["candidate_id"], "commit": cand["commit"],
                        "tree": lw.git(repo, "rev-parse", f"{cand['commit']}^{{tree}}")}}
    again = lw.Standin(repo, builds={"s1": [lw.write({"calc.py": "x = 2\n"})]},
                       calls={"s1": [_said("v2", {"kind": "files", "path": "calc.py"})]})
    again._n = 10                       # its stand-in worktrees beside the first run's
    token = revision.CURRENT.set(rev)
    try:
        _run(tmp_path, repo, again, [step], run_id="run-r2", resumed_from="run-r1")
    finally:
        revision.CURRENT.reset(token)
    build = next(r for r in again.seen if r.__class__.__name__ == "BuildRequest")
    assert build.base_ref == cand["commit"]
    assert "Change x to 2; keep everything else." in build.brief
    new = state.latest(tmp_path / "runs" / "run-r2")["candidates"][-1]
    assert new["lineage"][0]["candidate_id"] == cand["candidate_id"]
    assert lw.git(repo, "show", f"{new['commit']}:calc.py") == "x = 2"


# Runs a steps workflow whose work step builds `files` (writing `path`) and stops at its review
# step, recording the build as a build is with `recorded` (its efficacy result), then resumes it
# with ticket_; the final judge keeps what it is given.
# Returns: the BuildResult the resumed run's judge was given for the taken-up candidate.
def _resumed_judge_of(tmp_path, *, files: dict, path: str, recorded: dict, ticket_):
    import json

    from harness.loop import judge as judge_mod
    from harness.subscription import request_limit

    # Stand-in agents whose builds are on a harness branch and recorded as a build is.
    class Recording(lw.Standin):
        async def build(self, req):
            out = await super().build(req)
            out.branch = f"harness/T-1/{out.commit[:10]}"
            line = json.dumps({"event": "build", "branch": out.branch, "round": 1,
                               "candidate_id": "p1", **recorded}) + "\n"
            with (self.run_dir / "audit.jsonl").open("a") as f:
                f.write(line)
            return out

    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    steps = [{**WRITER, "outputs": [{"kind": "files", "path": path}]},
             {**REVIEW, "id": "s2", "revisions": 0}]
    first = Recording(repo, builds={"s1": [lw.write(files)]},
                      calls={"s1": [_said("v1", {"kind": "files", "path": path})],
                             "s2": [RuntimeError("process ended")]})
    try:
        _run(tmp_path, repo, first, steps, run_id="run-p1")
    except RuntimeError:
        pass
    judged: list = []

    # Stand-in final judge: keeps what it is given.
    async def judge(**kw):
        judged.append(kw["outcome"])
        return await _passing_judge()

    again = Recording(repo, calls={"s2": [_review("accept")]})
    again._n = 10
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-p2", resumed_from="run-p1")
    again.run_dir = runs / "run-p2"
    request_limit.configure(limit=None, run_dir=again.run_dir)
    asyncio.run(le.run(ticket=ticket_, config=lw.Config(repo),
                       config_path=tmp_path / "c.yaml", stages=None, audit=log, run_id="run-p2",
                       resumed_from="run-p1", agents=again, phases=[_phase(steps)],
                       judge_fn=judge))
    assert ("build", "s1") not in again.made
    return judge_mod.as_build(judged[0])


# A run resumed after its work step built (stopped at the review step) judges the candidate it
# takes up with the build's recorded efficacy result, as the run that built it would: the
# gate's efficacy check reads it, never "did not report a result".
def test_a_resumed_run_judges_its_taken_up_build_with_the_recorded_efficacy(tmp_path):
    from harness.decide import efficacy

    got = _resumed_judge_of(
        tmp_path, files={"calc.py": "x = 1\n"}, path="calc.py", ticket_=lw.ticket(new=("calc.py",)),
        recorded={"efficacy_outcome": "verified", "efficacy_detail": "",
                  "efficacy_already_failing": [], "base_has_no_suite": False,
                  "efficacy_rule": efficacy.rule_of(documentation="", test_command="")})
    assert got.efficacy_outcome == "verified"


# A taken-up build whose efficacy result was decided under an earlier rule (none recorded) is
# decided again where its changed files decide it: a documentation task's candidate that changed
# only documentation is "documentation" (the gate's "not applicable"), not the recorded
# "changed no source file, only tests and documentation".
def test_a_taken_up_build_decided_under_an_earlier_rule_is_decided_again(tmp_path):
    from harness import pipeline
    from harness.config import GateConfig

    got = _resumed_judge_of(
        tmp_path, files={"docs/setup.md": "How to set up.\n"}, path="docs/setup.md",
        ticket_=lw.ticket(new=("docs/setup.md",)),
        recorded={"efficacy_outcome": "unverified", "efficacy_already_failing": [],
                  "efficacy_detail": "the candidate changed no source file, only tests and "
                                     "documentation", "base_has_no_suite": False})
    assert got.efficacy_outcome == "documentation", got.efficacy_detail
    ok, why = pipeline.efficacy_check_result(got, GateConfig(), ())
    assert ok and why.startswith("not applicable: a documentation task"), why


ARM = "The arm measures 80 x 10 x 10 mm in world coordinates."
TURNED = "The arm measures 80 x 10 x 10 mm."
DISPUTE = ("The model already meets AC1: the arm is 80 x 10 x 10 mm in its own coordinates; the "
           "check measured its box turned 45 degrees.")


# Stand-in judge: both criteria covered on the candidate it is given (the final checks are not
# what these tests are about).
async def _both_judge(**kw):
    covered = [{"id": f"AC{i}", "status": "covered", "verified_by": "cad-reviewer",
                "evidence": []} for i in (1, 2)]
    return Verdict(completeness={"criteria": covered, "complete": True, "incomplete": [],
                                 "acceptance": {}}, reviewed=True, tests_passed=True,
                   gate_passed=True, gate_failures=[])


# Stand-in CAD check that keeps a real record (harness.cad.check's format, bound to the current
# commit): AC1 failed and AC2 handed to the CAD Reviewer, as the check of a turned arm says.
def _arm_check(engine):
    from harness.cad import check as cad_check

    cur = engine.doc["artifacts"]["current"]
    rec = {"format": cad_check.FORMAT, "candidate": {"id": cur["candidate_id"],
                                                     "commit": cur["commit"], "tree": "t"},
           "state": "failed", "files": {},
           "checks": [{"id": "criteria", "label": "The task's CAD criteria hold", "ok": False,
                       "detail": "2 CAD criteria; not met: AC1"}],
           "criteria": {"AC1": {"result": "failed", "said": [ARM], "checks": ["size"],
                                "detail": "arm's bounding box is 10 x 63.6 x 63.6 mm"},
                        "AC2": {"result": "to_reviewer", "said": [TURNED], "checks": ["size"],
                                "detail": "in its own coordinates it measures 10 x 10 x 80 mm, "
                                          "which meets it. The criterion does not say which "
                                          "frame it means, so the CAD Reviewer judges it in 3D"}}}
    cad_check._write(cad_check.record_dir(engine.run_dir, cur["commit"]) / cad_check.RECORD, rec)
    engine.facts["cad_check"] = {"passed": False, "state": "failed", "commit": cur["commit"]}
    return rec


# A builder that disputes a failed CAD check, committing nothing and saying why, is not
# "blocked outside the work": the dispute and the model go to the CAD Reviewer, whose brief
# marks the criterion "disputed by the builder" with the reason (and a criterion the check
# could not read the frame of); only the reviewer's statement settles it (reviewer-judged on
# Approve). With no CAD review in the workflow, the person decides on Approve. The builder's first
# stated dispute counts (it is not sent back to build again); the builder alone never waves the
# failure away: a review that does not state it met leaves it failed.
def test_a_builder_disputing_the_cad_check_goes_to_the_cad_reviewer(tmp_path, monkeypatch):
    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check
    from harness.decide import completeness
    from harness.loop import steps

    monkeypatch.setattr(cad_check, "for_engine", _arm_check)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    builder = {"id": "s1", "agent": "cad-builder", "label": "Build the model", "mode": "write",
               "outputs": [{"kind": "cad-source", "path": "cad/model.py"}]}
    looker = {"id": "s2", "agent": "cad-reviewer", "label": "Review the model in 3D",
              "mode": "review", "of": "s1", "revisions": 2, "needs": ["vision"],
              "cad_view": True, "outputs": [{"kind": "review-findings"}]}
    t = lw.ticket(criteria=(ARM, TURNED), new=("cad/model.py",))
    judged = {"verdict": "accept", "change_requests": [], "criteria_met": ["AC1", "AC2"],
              "findings": [{"severity": "minor", "claim": "Measured along the arm: 80 mm.",
                            "evidence": []}]}
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"}),
                                             lw.abstaining(DISPUTE)]},
                        calls={"s1": [_said("model")], "s2": [judged]},
                        model="anthropic/claude-sonnet-5")
    _out, log = _run(tmp_path, repo, agents, [builder, looker], ticket=t, judge=_both_judge)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end["detail"]
    # Its first stated dispute counts: the builder is not sent back to build once more.
    assert agents.made.count(("build", "s1")) == 2, agents.made
    assert lw.lines(log, "repair_requested") == []
    review = next(r for r in agents.seen if getattr(r, "state", "") == "s2")
    assert "THE BUILDER DISPUTES HASKAP'S CAD CHECK" in review.message
    assert f'AC1: {ARM} (disputed by the builder: "{DISPUTE}"' in review.message
    assert "AC2: " + TURNED + " (Haskap's CAD check handed it to you: " in review.message
    assert "does not say which frame it means" in review.message
    doc = state.latest(log.dir)
    commit = doc["artifacts"]["current"]["commit"]
    assert doc["artifacts"]["steps"]["s2"]["criteria_met"] == ["AC1", "AC2"]
    dispute = cad_check.dispute_of(log.dir, commit)
    assert dispute["criteria"] == ["AC1"] and dispute["to"] == "review"
    engine = type("E", (), {"run_dir": log.dir, "doc": doc})()
    assert "the CAD Reviewer judged them met" in steps.dispute_settled(engine, commit)
    # Approve: both reviewer-judged, the dispute said; never verified by a measurement.
    rows = _cad_rows(log.dir, repo, doc, t)
    assert rows["AC1"]["status"] == "covered" and rows["AC1"]["basis"] == "cad_review"
    assert completeness.acceptance_class(rows["AC1"]["state"]) == "reviewer_supported"
    assert "disputed by the builder" in rows["AC1"]["reason"]
    assert rows["AC2"]["status"] == "covered" and "which frame" in rows["AC2"]["reason"]

    # A review that does not state the disputed criterion met: Haskap's failure stands.
    doc["artifacts"]["steps"]["s2"]["criteria_met"] = ["AC2"]
    assert steps.dispute_settled(type("E", (), {"run_dir": log.dir, "doc": doc})(), commit) == ""

    # No CAD review in the workflow: the dispute goes on to the person on Approve.
    repo2 = lw.make_repo(tmp_path / "b", {"README.md": "base\n"})
    agents2 = lw.Standin(repo2, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"}),
                                               lw.abstaining(DISPUTE)]},
                         calls={"s1": [_said("model")]}, model="anthropic/claude-sonnet-5")
    _out, log2 = _run(tmp_path / "b", repo2, agents2, [builder], ticket=t, judge=_both_judge)
    assert lw.lines(log2, "loop_outcome")[-1]["kind"] == "completed"
    doc2 = state.latest(log2.dir)
    commit2 = doc2["artifacts"]["current"]["commit"]
    assert cad_check.dispute_of(log2.dir, commit2)["to"] == "person"
    rows2 = _cad_rows(log2.dir, repo2, doc2, t)
    assert (rows2["AC1"]["status"], rows2["AC1"]["basis"]) == ("covered", "dispute")
    assert "you decide on Approve" in rows2["AC1"]["reason"]
    assert completeness.acceptance_class(rows2["AC1"]["state"]) == "reviewer_supported"


# Returns: {criterion id: row} of Haskap's completeness of the run's last candidate
#   (harness.decide.completeness.evaluate_run on its commit).
def _cad_rows(run_dir, repo, doc, t) -> dict:
    from types import SimpleNamespace

    from harness.decide import completeness

    last = doc["candidates"][-1]
    build = SimpleNamespace(worktree_path=str(repo), candidate_id=last["candidate_id"],
                            commit_sha=last["commit"], test_results=None, gate_diff=None)
    report = completeness.evaluate_run(ticket=t, build=build, outcome=None, specialists=None,
                                       run_dir=run_dir, round_no=1)
    return {r["id"]: r for r in report.criteria}


# A criterion the task states only a person can judge (review_only) is listed in the loop's
# ledger as the person's on Approve and is not required of the loop: the steps finish when
# everything else is shown, and the person judges it on Approve (never verified by Haskap).
def test_a_person_judged_criterion_does_not_keep_the_loop_from_finishing(tmp_path):
    from harness.models import CriterionCheck

    t = lw.ticket(criteria=("calc.py defines add().", "The new wording reads naturally."),
                  new=("calc.py",))
    t = t.model_copy(update={"criteria_checks": (
        CriterionCheck(id="AC1", verify_by="tests"),
        CriterionCheck(id="AC2", verify_by="review_only"))})
    step = {**WRITER, "outputs": [{"kind": "files", "path": "calc.py"}]}
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write({"calc.py": "def add(a, b): ...\n"})]},
                        calls={"s1": [_said("done", {"kind": "files", "path": "calc.py"})]})
    _out, log = _run(tmp_path, repo, agents, [step], ticket=t)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end["detail"]
    items = {i["id"]: i for i in state.latest(log.dir)["ledger"]["items"]}
    assert items["AC2"]["required"] is False and items["AC2"]["status"] != "verified"
    assert items["AC2"]["source"] == "ticket (judged by you on Approve)"
    assert items["AC1"]["status"] == "verified"


# A build as the loop's real agents return it (harness.loop.calls): the pipeline's BuildResult,
# whose candidate id is the build's own, beside the loop's id for the candidate (loop_id), and
# the suite Haskap ran on it, which collected no tests (the repository has none).
class _PipelineBuilds(lw.Standin):
    async def build(self, req):
        from harness.models import BuildResult, Diff, SuiteResults
        from harness.record.taken_up_candidate import loop_id

        out = await super().build(req)
        if not out.commit:
            return out
        own = f"cand-{out.candidate_id}"
        out.build = BuildResult(
            builder_id="b1", approach_id=own, branch=out.branch, model=self.model,
            family="standin", diff=Diff(patch=out.patch, files=out.files, lines_changed=1),
            test_results=SuiteResults(passed=False, command="python -m pytest -q",
                                      summary="no tests ran in 0.01s", collected_nothing=True),
            worktree_path=out.worktree, candidate_id=own, commit_sha=out.commit,
            efficacy_outcome="new_code")
        out.candidate_id = loop_id(own, 1 + len([m for m in self.made if m[0] == "build"]))
        out.tests_passed = False
        return out


# Stand-in CAD check that keeps a real record (harness.cad.check's format, bound to the
# current commit) in which the task's measured criterion passed.
def _passed_check(engine):
    from harness.cad import check as cad_check

    cur = engine.doc["artifacts"]["current"]
    rec = {"format": cad_check.FORMAT, "candidate": {"id": cur["candidate_id"],
                                                     "commit": cur["commit"], "tree": "t"},
           "state": "passed", "files": {},
           "checks": [{"id": "criteria", "label": "The task's CAD criteria hold", "ok": True,
                       "detail": "1 CAD criterion; none failed"}],
           "criteria": {"AC1": {"result": "passed", "said": [HEIGHT], "checks": ["dimension"],
                                "detail": "duct_adapter's height is 80 mm; 80 wanted"}}}
    cad_check._write(cad_check.record_dir(engine.run_dir, cur["commit"]) / cad_check.RECORD, rec)
    engine.facts["cad_check"] = {"passed": True, "state": "passed", "commit": cur["commit"]}
    return rec


HEIGHT = "The adapter has a height of 80 mm."
LOFT = "The rectangular flange lofts smoothly into the round outlet."


# End to end, with Haskap's own judge: a Design a CAD part whose model is right reaches Approve. The
# CAD check measured AC1; the CAD Reviewer stated AC2 met in its 3D review (in its own words,
# "AC2: ..."). The completeness the loop records counts AC2 covered as reviewer-judged (the
# judge's build result keeps the build's own candidate id, not the loop's: the review is found
# by the candidate's commit). The
# repository has no tests and no criterion is shown by tests,
# so the tests check is not applicable, said so, and nothing is put to Haskap as a check no
# change can meet. When a criterion is shown by tests, no tests goes back to the builder.
def test_a_right_cad_model_reaches_approve_with_the_reviewers_criteria(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check
    from harness.config import GateConfig
    from harness.decide import completeness
    from harness.loop import judge as loop_judge
    from harness.models import CriterionCheck

    monkeypatch.setattr(cad_check, "for_engine", _passed_check)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    builder = {"id": "s1", "agent": "cad-builder", "label": "Build the model", "mode": "write",
               "outputs": [{"kind": "cad-source", "path": "cad/model.py"}]}
    looker = {"id": "s2", "agent": "cad-reviewer", "label": "Review the model in 3D",
              "mode": "review", "of": "s1", "revisions": 1, "needs": ["vision"],
              "cad_view": True, "outputs": [{"kind": "review-findings"}]}
    t = lw.ticket(criteria=(HEIGHT, LOFT), new=("cad/model.py",))
    t = t.model_copy(update={"criteria_checks": (
        CriterionCheck(id="AC1", verify_by="cad_check"),
        CriterionCheck(id="AC2", verify_by="records:cad_review"))})
    seen = {"verdict": "accept", "change_requests": [],
            "criteria_met": ["AC2: the flange lofts into the outlet, seen in the iso view"],
            "findings": [{"severity": "minor", "claim": "The loft is smooth in the section.",
                          "evidence": []}]}
    verdicts: list = []

    # Haskap's judge with the gate's usual required checks, its verdicts kept; the independent
    # reviews are not what this is about (none runs: the gate's reviewer checks are left out of
    # what it returns).
    async def judge(**kw):
        gate = GateConfig(required_checks=("tests", "secrets_scan", "efficacy"))
        v = await loop_judge.judge(**{**kw, "stages": None,
                                      "config": SimpleNamespace(gate=gate)})
        verdicts.append(v)
        if v.gate_passed is False and set(v.gate_failures) <= {
                "reviewer_coverage", "reviewer_consensus", "human_approval"}:
            v.gate_passed, v.haskap_side = True, []
        return v

    def run(sub, ticket):
        repo = lw.make_repo(tmp_path / sub, {"README.md": "base\n"})
        agents = _PipelineBuilds(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"})]},
                                 calls={"s1": [_said("model")], "s2": [seen]},
                                 model="anthropic/claude-sonnet-5")
        runs = tmp_path / sub / "runs"
        log = lw.audit_for(runs, "run-cad1")
        agents.run_dir = runs / "run-cad1"
        from harness.subscription import request_limit

        request_limit.configure(limit=None, run_dir=runs / "run-cad1")
        asyncio.run(le.run(ticket=ticket, config=lw.Config(repo), config_path=tmp_path / "c.yaml",
                           stages=SimpleNamespace(review=object()), audit=log, run_id="run-cad1",
                           agents=agents, phases=[_phase([builder, looker])], judge_fn=judge))
        return log

    log = run("a", t)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end["detail"]
    final = verdicts[-1]
    rows = {c["id"]: c for c in final.completeness["criteria"]}
    assert rows["AC2"]["status"] == "covered" and rows["AC2"]["verified_by"] == "cad-reviewer", \
        rows["AC2"]
    assert completeness.acceptance_class(rows["AC2"]["state"]) == "reviewer_supported"
    assert "reviewer-judged, not measured" in rows["AC2"]["reason"]
    assert rows["AC1"]["status"] == "covered" and rows["AC1"]["state"] == "verified_by_check"
    gate = lw.lines(log, "gate")[-1]
    assert "required_check:tests" not in gate["failures"], gate
    tests = next(f for f in gate["findings"] if f["check"] == "required_check:tests")
    assert "not applicable" in json.dumps(tests) and "no criterion" in json.dumps(tests), tests
    assert final.haskap_side == [] and not any("tests" in b for b in final.blocking)
    assert not [x for x in lw.lines(log) if "cannot be met by a change" in json.dumps(x)]

    # A criterion shown by tests: the candidate with no tests goes back to the builder.
    verdicts.clear()
    t2 = t.model_copy(update={"criteria_checks": (
        CriterionCheck(id="AC1", verify_by="tests"),
        CriterionCheck(id="AC2", verify_by="records:cad_review"))})
    log2 = run("b", t2)
    said = [b for v in verdicts for b in v.blocking if "required_check:tests" in b]
    assert said and "the builder needs to add tests for it" in said[0] and "AC1" in said[0], \
        [v.blocking for v in verdicts]
    assert not [h for v in verdicts for h in v.haskap_side if "required_check:tests" in h]
    assert not [x for x in lw.lines(log2) if "cannot be met by a change" in json.dumps(x)
                and "required_check:tests" in json.dumps(x)]
    assert lw.lines(log2, "repair_requested"), "the builder is asked to add the tests"


CAD_BUILDER = {"id": "s1", "agent": "cad-builder", "label": "Build the model", "mode": "write",
               "outputs": [{"kind": "cad-source", "path": "cad/model.py"}]}
CAD_LOOKER = {"id": "s2", "agent": "cad-reviewer", "label": "Review the model in 3D",
              "mode": "review", "of": "s1", "revisions": 2, "needs": ["vision"],
              "cad_view": True, "outputs": [{"kind": "review-findings"}]}
TESTS_INTERRUPTED = ("gate check required_check:tests failed: tests: failed - the test command "
                     "did not run the suite: the suite was interrupted")
ACCEPT = {"verdict": "accept", "change_requests": [], "criteria_met": [],
          "findings": [{"severity": "minor", "claim": "The model matches the task.",
                        "evidence": []}]}


# Returns: a stand-in final judge (and the commits it judged) whose first verdict fails on the
#   tests check (a repair goes back to the builder) and whose later verdicts pass.
def _tests_then_passing():
    judged: list[str] = []

    async def judge(**kw):
        judged.append(kw["outcome"].commit)
        covered = [{"id": "AC1", "status": "covered", "verified_by": "haskap:cad-check",
                    "evidence": []}]
        failing = len(judged) == 1
        return Verdict(completeness={"criteria": covered, "complete": not failing,
                                     "incomplete": [], "acceptance": {}}, reviewed=True,
                       tests_passed=not failing, gate_passed=not failing,
                       gate_failures=["required_check:tests"] if failing else [],
                       blocking=[TESTS_INTERRUPTED] if failing else [])
    return judge, judged


# The shape of a real Design a CAD part run: the final checks failed on the tests, the builder's repair
# was committed, and a request-limit pause came while Haskap asked the builder for its answer
# about that commit. The resume takes the repair's build up from the journal (it is never
# asked for again, so the builder never finds its own commit "already meeting the task" and
# abstains), asks only for the answer again, and judges the repair on its commit's tree (the
# paused run's worktrees are gone with it): the run reaches Approve.
def test_a_pause_after_a_repair_build_keeps_that_build_for_the_resume(tmp_path, monkeypatch):
    import pytest

    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check
    from harness.subscription import request_limit

    monkeypatch.setattr(cad_check, "for_engine", _passed_check)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    t = lw.ticket(criteria=(HEIGHT,), new=("cad/model.py",))
    judge, judged = _tests_then_passing()
    paused = request_limit.ScopePaused("limit", "Paused at the request limit: stand-in.",
                                       call={"role": "builder", "send": "new"}, used=78, limit=80)
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    first = lw.Standin(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"}),
                                            lw.write({"cad/model.py": "PARTS = [2]\n",
                                                      "pytest.ini": "[pytest]\n"})]},
                       calls={"s1": [_said("model"), paused], "s2": [ACCEPT]},
                       model="anthropic/claude-sonnet-5")
    with pytest.raises(request_limit.ScopePaused):
        _run(tmp_path, repo, first, [CAD_BUILDER, CAD_LOOKER], ticket=t, judge=judge)
    repaired = [r for r in first.seen if type(r).__name__ == "BuildRequest"]
    assert len(repaired) == 2 and len(judged) == 1
    rows = [json.loads(x) for x in (tmp_path / "runs" / "run-steps1" / "loop" /
                                    "journal.jsonl").read_text().splitlines()]
    built = [r["result"]["commit"] for r in rows if r.get("event") == "finished"
             and (r.get("result") or {}).get("patch")]
    assert len(built) == 2
    kept = state.latest(tmp_path / "runs" / "run-steps1")
    # The paused run ended: its worktrees went with it (harness.cli removes them).
    import shutil
    from pathlib import Path

    gone = {r["result"]["worktree"] for r in rows if r.get("event") == "finished"
            and (r.get("result") or {}).get("worktree")}
    assert gone
    for w in gone:
        shutil.rmtree(w, ignore_errors=True)
        shutil.rmtree(Path(w).parent / f"{Path(w).name}.check", ignore_errors=True)

    again = lw.Standin(repo, builds={"s1": [lw.abstaining("The baseline already meets the "
                                                          "ticket.")]},
                       calls={"s1": [_said("model, repaired")], "s2": [ACCEPT]},
                       model="anthropic/claude-sonnet-5")
    again._n = 10           # its own worktree names, apart from the first run's
    _out, log = _run(tmp_path, repo, again, [CAD_BUILDER, CAD_LOOKER], ticket=t, judge=judge,
                     run_id="run-steps2", resumed_from="run-steps1")
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end["detail"]
    assert ("build", "s1") not in again.made, again.made
    assert again.made[0] == ("call", "s1"), again.made
    assert judged[-1] == built[1]
    assert state.latest(log.dir)["artifacts"]["current"]["commit"] == built[1]
    # Its final checks ran on the taken-up commit's own tree, exported into this run.
    assert not lw.lines(log, "tree_mismatch")
    # What the pause kept: the state the paused action started from, with its build numbers.
    assert kept["artifacts"]["current"]["commit"] == judged[0] != built[1]
    assert kept["facts"]["build_serial"] == 2


# The answer a loop asks of a builder about a commit it made (no round of its own) describes
# work that commit keeps: a resume's preview says so, never "its edits were not kept"; a
# builder call whose candidate the loop's journal holds no finished build of is still not
# known to be kept.
def test_a_loop_answer_about_a_kept_commit_is_not_said_lost(tmp_path):
    from harness.loop import journal
    from harness.subscription import runtime_records

    origin = tmp_path / "run-1"
    (origin / "loop").mkdir(parents=True)
    (origin / "audit.jsonl").write_text(json.dumps(
        {"event": "plan_call", "conversation_id": "k1", "role": "builder", "round": None,
         "builder_id": "step-s1", "candidate_id": "c2-s1"}) + "\n")
    (origin / journal.FILE).write_text(json.dumps(
        {"event": "finished", "op_id": "o1", "result": {"candidate_id": "c2-s1",
                                                        "commit": "a" * 40, "patch": "diff"}})
        + "\n")
    assert runtime_records.work_of(origin, "k1", {"role": "builder"}) == (True, True)
    (origin / journal.FILE).write_text("")
    assert runtime_records.work_of(origin, "k1", {"role": "builder"}) == (True, False)


STANDS_BY = ("The current version already meets the task: its tests pass (1 passed) and Haskap's "
             "CAD check passed on it.")


# A builder sent back by the final checks (not by Haskap's CAD check, which passed on its
# version) that commits nothing and says why is not "blocked outside the work": its first stated
# reason counts (it is not sent back to build again), the CAD Reviewer reviews the version with
# the builder's words and what sent it back, and Haskap's final checks judge that version again.
# With no CAD review in the workflow, the final checks judge it again at once.
def test_a_builder_standing_by_its_checked_version_goes_on_to_the_reviewer(tmp_path, monkeypatch):
    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check

    monkeypatch.setattr(cad_check, "for_engine", _passed_check)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    t = lw.ticket(criteria=(HEIGHT,), new=("cad/model.py",))
    for sub, steps_ in (("a", [CAD_BUILDER, CAD_LOOKER]), ("b", [CAD_BUILDER])):
        judge, judged = _tests_then_passing()
        repo = lw.make_repo(tmp_path / sub, {"README.md": "base\n"})
        agents = lw.Standin(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"}),
                                                 lw.abstaining(STANDS_BY)]},
                            calls={"s1": [_said("model")], "s2": [ACCEPT]},
                            model="anthropic/claude-sonnet-5")
        _out, log = _run(tmp_path / sub, repo, agents, steps_, ticket=t, judge=judge)
        end = lw.lines(log, "loop_outcome")[-1]
        assert end["kind"] == "completed", (sub, end["detail"])
        assert agents.made.count(("build", "s1")) == 2, agents.made
        assert len(judged) == 2 and judged[0] == judged[1]
        if sub == "a":
            reviews = [r for r in agents.seen if getattr(r, "state", "") == "s2"]
            assert len(reviews) == 2
            assert "THE BUILDER DISPUTES WHAT SENT ITS WORK BACK" in reviews[1].message
            assert STANDS_BY in reviews[1].message and "required_check:tests" in reviews[1].message


# The real paused run's own state: written by an earlier version at a request-limit pause after
# the repair's build, it holds that build as the current version, never CAD-checked, with the
# repair still open. On the resume the builder finds its own version already meets the task and
# commits nothing, saying so: it is not sent back and the run is not "blocked outside the work";
# the version goes on to Haskap's CAD check, the CAD Reviewer and the final checks.
def test_a_builder_standing_by_an_unchecked_version_goes_on_to_the_cad_check(tmp_path,
                                                                             monkeypatch):
    import pytest

    from harness.agents import cad_view_tool
    from harness.cad import check as cad_check
    from harness.subscription import request_limit

    monkeypatch.setattr(cad_check, "for_engine", _passed_check)
    monkeypatch.setattr(cad_view_tool, "review_params",
                        lambda run_dir, candidate, artifacts: {"candidate": candidate})
    at_limit = le.Engine._at_limit
    monkeypatch.setattr(le.Engine, "_at_limit", lambda self, start: None)
    t = lw.ticket(criteria=(HEIGHT,), new=("cad/model.py",))
    judge, judged = _tests_then_passing()
    paused = request_limit.ScopePaused("limit", "Paused at the request limit: stand-in.",
                                       call={"role": "builder", "send": "new"}, used=78, limit=80)
    repo = lw.make_repo(tmp_path, {"README.md": "base\n"})
    first = lw.Standin(repo, builds={"s1": [lw.write({"cad/model.py": "PARTS = [1]\n"}),
                                            lw.write({"cad/model.py": "PARTS = [2]\n"})]},
                       calls={"s1": [_said("model"), paused], "s2": [ACCEPT]},
                       model="anthropic/claude-sonnet-5")
    with pytest.raises(request_limit.ScopePaused):
        _run(tmp_path, repo, first, [CAD_BUILDER, CAD_LOOKER], ticket=t, judge=judge)
    kept = state.latest(tmp_path / "runs" / "run-steps1")
    unchecked = kept["artifacts"]["current"]["commit"]
    assert kept["facts"]["cad_check"]["commit"] != unchecked
    monkeypatch.setattr(le.Engine, "_at_limit", at_limit)
    again = lw.Standin(repo, builds={"s1": [lw.abstaining("The baseline already meets the "
                                                          "ticket: its tests pass.")]},
                       calls={"s1": [_said("model")], "s2": [ACCEPT]},
                       model="anthropic/claude-sonnet-5")
    again._n = 10
    _out, log = _run(tmp_path, repo, again, [CAD_BUILDER, CAD_LOOKER], ticket=t, judge=judge,
                     run_id="run-steps2", resumed_from="run-steps1")
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end["detail"]
    assert again.made.count(("build", "s1")) == 1, again.made
    assert judged[-1] == unchecked
    moves = [(d["from_state"], d["to_state"]) for d in lw.lines(log, "loop_decision")]
    assert moves[:2] == [("s1", "s1-cad"), ("s1-cad", "s2")], moves


DISPUTES_REVIEW = "add() already handles floats: Python's + adds them, and the tests show it."
PLAIN_WRITER = {"id": "s1", "agent": "builder", "label": "Calculator builder", "mode": "write",
                "assignment": "Write calc.py with add().",
                "outputs": [{"kind": "candidate"}, {"kind": "files", "path": "calc.py"}]}


# Returns: a stand-in final judge whose tests fail on the first `fails` candidates it judges and
#   pass after, and the commits it judged.
def _tests_fail_first(fails: int):
    judged: list[str] = []

    async def judge(**kw):
        judged.append(kw["outcome"].commit)
        failing = len(judged) <= fails
        covered = [{"id": "AC1", "status": "covered", "verified_by": "haskap:tests",
                    "evidence": [{"kind": "tests", "ref": "rec:tests"}]}]
        return Verdict(completeness={"criteria": covered, "complete": not failing,
                                     "incomplete": [], "acceptance": {}}, reviewed=True,
                       tests_passed=not failing, gate_passed=not failing,
                       gate_failures=["required_check:tests"] if failing else [],
                       blocking=[TESTS_INTERRUPTED] if failing else [])
    return judge, judged


# In a workflow made agent by agent without a CAD check, a builder that commits nothing and says
# why, after a review or Haskap's final checks sent its version back, disputes what sent it back:
# its first stated reason counts (it is not sent back to build again), the step that reviews its
# work gets its words and decides; with no such step, the final checks judge that version again
# and the person decides on Approve. When they still fail, the run ends "Not verified" naming the
# dispute; never blocked while someone can decide.
def test_a_builder_disputing_what_sent_its_work_back_never_ends_blocked(tmp_path):
    said = [_said("calc.py with add", {"kind": "files", "path": "calc.py"})]
    first = {"calc.py": "def add(a, b):\n    return a + b\n"}

    # A review asked for a change: its reviewer decides, with the builder's words.
    repo = lw.make_repo(tmp_path / "a", {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write(first), lw.abstaining(DISPUTES_REVIEW)]},
                        calls={"s1": said, "s3": [_review("revise", "add() must handle floats."),
                                                  _review("accept")]})
    _out, log = _run(tmp_path / "a", repo, agents, [PLAIN_WRITER, REVIEW])
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end["detail"]
    assert agents.made.count(("build", "s1")) == 2, agents.made
    reviews = [r for r in agents.seen if getattr(r, "state", "") == "s3"]
    assert len(reviews) == 2 and reviews[0].commit == reviews[1].commit
    assert "THE BUILDER DISPUTES WHAT SENT ITS WORK BACK" in reviews[1].message
    assert DISPUTES_REVIEW in reviews[1].message and "add() must handle floats." in reviews[1].message

    # No review: the final checks sent it back; they judge the same version again.
    repo = lw.make_repo(tmp_path / "b", {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write(first), lw.abstaining(DISPUTES_REVIEW)]},
                        calls={"s1": said})
    judge, judged = _tests_fail_first(1)
    _out, log = _run(tmp_path / "b", repo, agents, [PLAIN_WRITER], judge=judge)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end["detail"]
    assert len(judged) == 2 and judged[0] == judged[1]
    assert agents.made.count(("build", "s1")) == 2, agents.made
    dispute = state.latest(log.dir)["facts"]["cad_dispute"]
    assert dispute["to"] == "person" and dispute["reason"] == DISPUTES_REVIEW

    # The final checks still fail when the repairs are used up: "Not verified", the dispute said.
    repo = lw.make_repo(tmp_path / "c", {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write(first), lw.abstaining(DISPUTES_REVIEW)]},
                        calls={"s1": said})
    judge, judged = _tests_fail_first(99)
    _out, log = _run(tmp_path / "c", repo, agents, [PLAIN_WRITER], judge=judge)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker" and "Blocked" not in str(end), end
    assert "disputed by the builder" in end["detail"] and DISPUTES_REVIEW in end["detail"], end
    # The final checks decided the dispute: the builder is not asked to repair that version again.
    assert len(judged) == 2 and len(set(judged)) == 1
    assert agents.made.count(("build", "s1")) == 2, agents.made

    # With a review too: the reviewer accepts the version the builder stands by, the final
    # checks still fail on it, and the run says so; not blocked.
    repo = lw.make_repo(tmp_path / "d", {"README.md": "base\n"})
    agents = lw.Standin(repo, builds={"s1": [lw.write(first), lw.abstaining(DISPUTES_REVIEW)]},
                        calls={"s1": said, "s3": [_review("accept")]})
    judge, judged = _tests_fail_first(99)
    _out, log = _run(tmp_path / "d", repo, agents, [PLAIN_WRITER, REVIEW], judge=judge)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker" and "Blocked" not in end["detail"], end["detail"]
    assert "disputed by the builder" in end["detail"], end["detail"]
