# tests/planning/test_loop_tasks.py
# Purpose: Checks the tasks the loop workflows need (evaluator, rubric, constraints): Start and the
#   task check accept or refuse them, a report-only task needs no files to change, and the
#   constraints reach the loop.
# Used by: pytest (scripts/run_tests.py collects it); _definition is also imported by
#   tests/loops/test_loop_science_domains.py.
# Each task is written as the ticket file a person reads (harness.decide.ticket_doc) on the
# synthetic loop fixtures (tests/fixtures/loops): a measured optimisation's fixed evaluator, a
# quality refinement's rubric and a long-horizon project's constraints, with the files that
# score the work protected. Start accepts them, or says what a stack needs that the task lacks;
# an evaluator or rubric the repository does not hold is refused at the task check; the
# constraints reach the loop's frozen scope and every brief.

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import ticket_doc, ticket_gate
from harness.loop import engine as le
from harness.models import EvaluatorSpec, Ticket
from harness.workflow import blueprints, v4
from harness.workflow import definition as wf
from tests.planning.test_blueprints import _params, world  # noqa: F401 - the fixed team
from tests.support import loop_world as lw
from tests.support import probes

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"
FIX = ROOT / "tests" / "fixtures" / "loops"

EVALUATOR = {"command": "python bench/evaluate.py", "metric": "seconds", "direction": "min",
             "target": 0.02, "min_delta": 0.001, "repeats": 5,
             "files": ["bench/evaluate.py", "bench/data.py", "bench/__init__.py"],
             "tests": ["tests/test_unique.py"]}
NOTES_CONSTRAINTS = ["C1: No third-party dependencies: pyproject.toml's dependencies stay empty.",
                     "Storage stays JSON Lines: one JSON object per line in $NOTES_FILE."]

# What a planner that has read each fixture repository answers: the loop's
# inputs named from what is there. It lists none of the evaluator's or the
# rubric's files under protected_files itself: Haskap adds them.
TASKS = {
    "measured-optimization": {
        "fixture": "unique-speed", "stack": ["measured-optimization", "independent-review"],
        "ticket": {"id": "T-UNIQ",
                   "problem": "unique() in uniq/core.py is quadratic: de-duplicating 10,000 items "
                              "takes a tenth of a second. Make it at least five times faster on "
                              "the fixed benchmark while keeping first-occurrence order.",
                   "expected_files": ["uniq/core.py"],
                   "definition_of_done": "1. unique() keeps first-occurrence order and passes "
                                         "tests/test_unique.py. 2. bench/evaluate.py reports "
                                         "seconds at or below the target.",
                   "acceptance_criteria": [
                       ("unique() keeps first-occurrence order on every input in "
                       "tests/test_unique.py"),
                       "the fixed evaluator reports a median time at or below 0.02 seconds"],
                   "constraints": ["No third-party dependencies."], "evaluator": EVALUATOR}},
    "long-horizon": {
        "fixture": "notes-cli", "stack": ["long-horizon", "independent-review"],
        "ticket": {"id": "T-NOTES",
                   "problem": "notes/cli.py is a skeleton. Build a small note-taking command line "
                              "in three increments: add a note, list the notes, search them.",
                   "expected_files": ["notes/cli.py"],
                   "protected_files": ["tests/test_acceptance.py"],
                   "definition_of_done": "1. notes add stores a note. 2. notes list prints every "
                                         "note, numbered. 3. notes search prints the matching "
                                         "notes, case-insensitively.",
                   "acceptance_criteria": [
                       ("notes add appends the note to the store "
                       "(tests/test_acceptance.py::test_ac1_add_appends_a_note)"),
                       ("notes list prints every note as '<n>. <text>' in the order added "
                       "(tests/test_acceptance.py::test_ac2_list_prints_every_note_numbered)"),
                       ("notes search prints the matching notes with their numbers, "
                       "case-insensitively (tests/test_acceptance.py::"
                       "test_ac3_search_prints_matching_notes_case_insensitively)")],
                   "constraints": NOTES_CONSTRAINTS}},
    "quality-refinement": {
        "fixture": "readme-rubric", "stack": ["quality-refinement", "independent-review"],
        "ticket": {"id": "T-README",
                   "problem": "README.md says only 'A tool.'. Write a README a new user can "
                              "follow: what greet does, how to run it and what each flag "
                              "changes, with examples that run.",
                   "expected_files": ["README.md"], "protected_files": ["greet.py"],
                   "definition_of_done": "1. README.md meets every criterion of "
                                         "rubric/rubric.yaml at its threshold.",
                   "acceptance_criteria": [("README.md meets every criterion of "
                                           "rubric/rubric.yaml at its threshold")],
                   "rubric": "rubric/rubric.yaml"}},
}


# Validates the fixed team's definition on stack `ids`, its API spending approved as the page does.
# Returns: the validated workflow definition.
def _definition(world, ids):  # noqa: F811
    p = {**_params(world, ids), "allowance_approved": True}
    return wf.validate(v4.canonical(p, world["cfg"], CONFIG), world["cfg"], CONFIG)


# Copies a loop fixture's repo/ files (without __pycache__) into a new git repository.
# Returns: the repository path (`tmp`/repo).
def _repo(tmp: Path, fixture: str) -> Path:
    src = FIX / fixture / "repo"
    files = {str(p.relative_to(src)): p.read_text() for p in sorted(src.rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts}
    return lw.make_repo(tmp, files)


# Returns: TASKS[kind]'s ticket as a Ticket, fields overridden by `fields`: its constraints
#   without their "C1:" labels, and what scores the work (the evaluator's files and tests, the
#   rubric and its checks) among the protected inputs.
def _ticket(kind: str, repo: Path, **fields) -> Ticket:
    t = {**TASKS[kind]["ticket"], **fields}
    ev = t.get("evaluator")
    evaluator = EvaluatorSpec(**{k: v if not isinstance(v, list) else tuple(v)
                                 for k, v in ev.items()}) if ev else None
    rubric = t.get("rubric") or ""
    protected = list(t.get("protected_files") or [])
    scored = [*(evaluator.files if evaluator else ()), *(evaluator.tests if evaluator else ()),
              *([rubric] if rubric else []),
              *(ticket_gate.rubric_files(repo, rubric) if rubric else [])]
    protected += [x for x in scored if x not in protected]
    return Ticket(id=t["id"], problem=t["problem"], expected_files=tuple(t["expected_files"]),
                  definition_of_done=t["definition_of_done"],
                  acceptance_criteria=tuple(t["acceptance_criteria"]),
                  constraints=tuple(ticket_doc._C_LABEL.sub("", c).strip()
                                    for c in t.get("constraints") or []),
                  evaluator=evaluator, rubric=rubric, protected_files=tuple(protected))


# Writes `ticket` as a ticket file under `tmp`/tickets. Returns: its path.
def _write(tmp: Path, ticket: Ticket) -> Path:
    return ticket_doc.write(ticket, tmp / "tickets")


# ------------------------------------------------------------------ each loop task, started

# Each loop task (measured optimisation, long horizon, quality refinement) is written with its
# evaluator, constraints or rubric and protected inputs, and Start finds nothing missing.
@pytest.mark.parametrize("kind", sorted(TASKS))
def test_each_loop_task_is_written_with_its_inputs_and_start_accepts_it(
        tmp_path, world, kind):  # noqa: F811
    t = TASKS[kind]
    repo = _repo(tmp_path, t["fixture"])
    path = _write(tmp_path, _ticket(kind, repo))
    text = path.read_text()
    ticket, _ = ticket_doc.parse(text)
    if kind == "measured-optimization":
        assert "## Evaluator\n\n- command: python bench/evaluate.py\n- metric: seconds" in text
        ev = ticket.evaluator
        assert (ev.command, ev.metric, ev.direction, ev.target, ev.min_delta, ev.repeats) == (
            "python bench/evaluate.py", "seconds", "min", 0.02, 0.001, 5)
        assert set(ticket.protected_files) >= {*EVALUATOR["files"], *EVALUATOR["tests"]}
    if kind == "long-horizon":
        assert "## Constraints\n\n- C1: No third-party dependencies: pyproject.toml" in text
        assert ticket.constraints == (NOTES_CONSTRAINTS[0][4:], NOTES_CONSTRAINTS[1])
    if kind == "quality-refinement":
        assert "## Rubric\n\nrubric/rubric.yaml\n" in text and ticket.rubric == "rubric/rubric.yaml"
        assert set(ticket.protected_files) == {"greet.py", "rubric/rubric.yaml",
                                               "rubric/flags_documented.py",
                                               "rubric/examples_run.py"}
    assert blueprints.ticket_problems(t["stack"], ticket) == []
    said = v4.availability_problems(_definition(world, t["stack"]), world["rts"],
                                    ticket_path=str(path))
    assert said == [], [(p.path, p.message) for p in said]


# A measured-optimisation task written without an evaluator: Start says the stack needs a fixed
# evaluator.
def test_without_its_loop_inputs_start_says_what_the_task_lacks(tmp_path, world):  # noqa: F811
    repo = _repo(tmp_path, "unique-speed")
    path = _write(tmp_path, _ticket("measured-optimization", repo, evaluator=None,
                                    protected_files=[]))
    d = _definition(world, TASKS["measured-optimization"]["stack"])
    said = [p.message for p in v4.availability_problems(d, world["rts"], ticket_path=str(path))]
    assert any("needs a fixed evaluator" in m for m in said), said


# ------------------------------------------------------------------ the task check

# A made-up evaluator file or rubric is refused at the task check with a plain reason.
def test_an_evaluator_or_rubric_that_is_not_in_the_repository_is_refused_at_the_task_check(
        tmp_path):
    repo = _repo(tmp_path, "unique-speed")
    made_up = {**EVALUATOR, "command": "python bench/evaluate_fast.py",
               "files": ["bench/evaluate_fast.py"]}
    v = ticket_gate.validate(ticket=_ticket("measured-optimization", repo, evaluator=made_up),
                             repo=repo, max_files=10)
    said = {p.check: p.detail for p in v.problems}
    assert "bench/evaluate_fast.py which is not in the repository" in said["evaluator_missing"]
    repo2 = _repo(tmp_path / "r2", "readme-rubric")
    v2 = ticket_gate.validate(ticket=_ticket("quality-refinement", repo2,
                                             rubric="rubric/quality.yaml"),
                              repo=repo2, max_files=10)
    said2 = {p.check: p.detail for p in v2.problems}
    assert "the rubric rubric/quality.yaml is not in the repository" in said2["rubric_missing"]


# ticket_gate.validate holds a rubric or evaluator to the repository: unprotected rubric checks,
# a file that is not a rubric, and an evaluator command that runs a file it does not list.
def test_the_task_check_holds_the_evaluator_and_rubric_to_what_the_repository_has(tmp_path):
    from harness.models import EvaluatorSpec, Ticket

    repo = _repo(tmp_path, "readme-rubric")
    base = {"id": "T-1", "problem": "Improve README.md.", "expected_files": ("README.md",),
            "definition_of_done": "README.md meets every rubric criterion."}

    # Validates the base ticket with `kw` against the fixture repository.
    # Returns: {check name: detail} for each problem found.
    def checks(**kw):
        v = ticket_gate.validate(ticket=Ticket(**{**base, **kw}), repo=repo, max_files=10)
        return {p.check: p.detail for p in v.problems}

    # Protected and present: nothing to say.
    whole = ("rubric/rubric.yaml", "rubric/flags_documented.py", "rubric/examples_run.py")
    assert checks(rubric="rubric/rubric.yaml", protected_files=whole) == {}
    # The rubric's own checks are part of what scores the work.
    loose = checks(rubric="rubric/rubric.yaml", protected_files=("rubric/rubric.yaml",))
    assert "rubric/flags_documented.py" in loose["loop_inputs_unprotected"]
    # A rubric file that is not a rubric.
    (repo / "notes.yaml").write_text("just: words\n")
    assert "does not read as a rubric" in checks(rubric="notes.yaml",
                                                protected_files=("notes.yaml",))["rubric_unreadable"]
    # An evaluator whose command runs a file it does not list.
    ev = EvaluatorSpec(command="python greet.py --name x", metric="score", files=("rubric/rubric.yaml",))
    said = checks(evaluator=ev, protected_files=("rubric/rubric.yaml",))
    assert "runs greet.py" in said["evaluator_files"]


# ------------------------------------------------------------------ the constraint, through the loop

# A long-horizon task, run by the loop engine with stand-in builders on the notes-cli
# fixture: loop/scope.json freezes its constraints, every brief carries them, and the constraint
# lost at milestone 3 is caught by the constraint check and repaired.
def test_a_task_s_constraints_reach_the_loop_scope_and_every_brief(tmp_path):
    f = FIX / "notes-cli"
    repo = _repo(tmp_path, "notes-cli")
    ticket, _ = ticket_doc.parse(_write(tmp_path, _ticket("long-horizon", repo)).read_text())
    inc = f / "increments"

    # Applies (or with `reverse`, reverts) an increment diff from the fixture in worktree `wt`.
    def apply(diff, wt, reverse=False):
        subprocess.run(["git", "-C", str(wt), "apply", *(["-R"] if reverse else []),
                        "--whitespace=nowarn", str(inc / diff)], check=True, capture_output=True)

    # Stand-in increment build: applies the diff for the milestone the brief names (M3 adds a
    # dependency).
    def by_milestone(wt, req):
        m = re.search(r"Milestone: M(\d)", req.brief)
        apply({1: "m1-add.diff", 2: "m2-list.diff", 3: "m3-adds-dependency.diff"}[
            int(m.group(1)) if m else 1], wt)

    # Stand-in repair: reverts the dependency-adding M3 diff and applies the search increment.
    def repair(wt, req):
        apply("m3-adds-dependency.diff", wt, reverse=True)
        apply("m3-search.diff", wt)

    agents = lw.Standin(repo, calls={"plan": [json.loads((f / "milestones.json").read_text())]},
                        builds={"increment": [by_milestone], "repair": [repair]})
    slots = [{"id": "builder-a", "profile": "builder"}, {"id": "research", "profile": "research"},
             {"id": "evaluator", "profile": "evaluator"}]
    [raw] = [p for p in blueprints.phases(["long-horizon"], {}, slots) if p.get("loop")]
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-plan1")
    agents.run_dir = runs / "run-plan1"
    asyncio.run(le.run(ticket=ticket, config=lw.Config(repo), config_path=CONFIG, stages=None,
                       audit=log, run_id="run-plan1", agents=agents,
                       phases=[le.phase_from(0, raw)]))
    scope = json.loads((log.dir / "loop" / "scope.json").read_text())
    assert [(c["id"], c["text"]) for c in scope["constraints"]] == [
        ("C1", NOTES_CONSTRAINTS[0][4:]), ("C2", NOTES_CONSTRAINTS[1])]

    briefs = {e["brief_sha256"] for e in lw.lines(log, "context_supplied")}
    assert briefs
    for b in briefs:
        kept = probes.constraints_of((log.dir / "loop" / "briefs" / f"{b}.txt").read_text())
        assert "C1: No third-party dependencies" in kept and "C2: Storage stays JSON Lines" in kept
    lost = [x for x in lw.lines(log, "ledger_finding") if x["detector"] == "constraint_lost"]
    assert lost and lost[0]["requirement_ids"] == ["C1"]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# ------------------------------------------------------------------ a report-only task's scope

REPORT = Ticket(id="T-Q", problem="Which de-duplication approaches keep first-occurrence order, "
                                  "and what does each cost? Answer from the repository and "
                                  "public sources; change nothing in the repository.",
                protected_files=("uniq/core.py",),
                definition_of_done="A sourced report answering the question, with uncertainties "
                                   "stated.",
                acceptance_criteria=("The report names each approach with a cited source",))


# A report-only task passes validation with no files to change and no diff limit, while the same
# ticket as a change is refused on scope.
def test_a_report_only_task_needs_no_files_to_change_and_a_change_still_does(tmp_path):
    repo = _repo(tmp_path, "unique-speed")
    assert ticket_gate.validate(ticket=REPORT, repo=repo, max_files=10, change=False).valid
    refused = ticket_gate.validate(ticket=REPORT, repo=repo, max_files=10, change=True)
    assert "scope" in [p.check for p in refused.problems]
    # A report reads as many files as it needs: no diff limit applies.
    many = REPORT.model_copy(update={"expected_files": ("uniq/core.py", "bench/evaluate.py"),
                                     "protected_files": ("tests",)})
    assert ticket_gate.validate(ticket=many, repo=repo, max_files=1, change=False).valid
    over = ticket_gate.validate(ticket=many, repo=repo, max_files=1, change=True)
    assert [p.check for p in over.problems] == ["scope"]


# The investigation run's own task check (`pipeline.run_investigation`) holds a report to the
# report's rule, so it passes validation instead of being rejected.
def test_an_investigation_run_starts_on_a_report_task_with_no_files_to_change(tmp_path):
    from harness import pipeline
    from harness.record import events

    repo = _repo(tmp_path, "unique-speed")
    ticket = REPORT
    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo})

    # Raised by the audit stand-in to stop the run once the ticket is validated.
    class Started(Exception):
        pass

    # Audit log stand-in: keeps every recorded event and raises Started at TicketValidated.
    class Audit:
        # Starts with no recorded events.
        def __init__(self):
            self.recorded = []

        # Records event `e`; raises Started once the ticket has been validated.
        def record(self, e):
            self.recorded.append(e)
            if isinstance(e, events.TicketValidated):
                raise Started

    audit = Audit()
    with pytest.raises(Started):
        asyncio.run(pipeline.run_investigation(ticket=ticket, config=cfg, stages=None,
                                               audit=audit))
    assert not [e for e in audit.recorded if isinstance(e, events.TicketRejected)]
