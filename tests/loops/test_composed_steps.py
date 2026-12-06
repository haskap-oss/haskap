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


# A STEP file that is not one (no ISO-10303-21 header) is refused by its content, whatever
# its name says.
def test_a_file_of_the_wrong_format_does_not_count_as_the_output(tmp_path):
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


DISPUTES_REVIEW = "add() already handles floats: Python's + adds them, and the tests show it."
TESTS_INTERRUPTED = ("gate check required_check:tests failed: tests: failed - the test command "
                     "did not run the suite: the suite was interrupted")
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


# In a workflow made agent by agent, a builder that commits nothing and says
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
