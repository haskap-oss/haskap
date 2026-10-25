# tests/planning/test_planner_loop_tasks.py
# Purpose: Checks that the Task Planner writes the tasks the loop workflows need (evaluator,
#   rubric, constraints), that Start and the task check accept or refuse them, and that the
#   constraints reach the loop.
# Used by: pytest (scripts/run_tests.py collects it); BENCH, PAGING and _commit are also imported
#   by tests/ui/test_planner_loop_task_ui.py.
# A measured optimisation's fixed evaluator, a quality refinement's rubric and a long-horizon
# project's constraints come out of the planner's answer as the ticket's `## Evaluator`,
# `## Rubric` and `## Constraints`, with the files that score the work protected; Start accepts
# them; the constraints reach the loop's frozen scope and every brief; an evaluator or rubric that
# is not in the repository is refused at the task check with a plain reason; a report-only task
# needs no files to change. In-process turns use a stand-in planner answer (`spec._ask` replaced)
# on the synthetic loop fixtures (tests/fixtures/loops). The second half runs the real server and
# the sandboxed turn on each plan's runtime (pinned Codex, pinned Claude Code, the GLM Coding Plan
# through Claude Code, and the Kimi Code CLI stand-in) against stand-in providers: the strict
# answer schema they are given carries the loop fields and the answer comes back as the same
# ticket.

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.agents.schemas import SpecOut
from harness.config import load_config
from harness.decide import spec_session, ticket_doc, ticket_gate
from harness.loop import engine as le
from harness.workflow import blueprints, v4
from harness.workflow import definition as wf
from tests.planning.test_blueprints import _params, world  # noqa: F401 - the fixed team
from tests.support import loop_world as lw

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


# Builds the ready planner answer for TASKS[kind], with ticket fields overridden by `ticket`.
def _answer(kind: str, **ticket) -> SpecOut:
    t = TASKS[kind]
    return SpecOut.model_validate({
        "ready": True, "reply": "Ticket ready.", "ticket": {**t["ticket"], **ticket},
        "setup": {"stack": t["stack"], "builders": 1, "verification": ["the loop's own checks"]}})


# Runs one Task Planner turn through `spec.advance`, answered by `answer`; starts a new session
# unless `session` is given.
# Returns: the session after the turn, with `.seen` set to the transcripts the planner was asked.
# Side effects: replaces spec._ask and spec.planner_chain; writes tickets under `tmp`/tickets.
def _turn(monkeypatch, tmp: Path, repo: Path, answer: SpecOut,
          session: spec_session.Session | None = None) -> spec_session.Session:
    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo})
    if session is None:
        session = spec_session.Session(session_id=spec_session.new_session_id(),
                                       objective="Make it so.", repo_path=str(repo))
        spec_session.append(session, "human", "Make it so.")
    seen: list[str] = []

    # Stand-in planner call: records the transcript and returns the scripted answer.
    async def ask(*a, session, **k):
        seen.append(spec_mod.transcript(session))
        return answer, None

    monkeypatch.setattr(spec_mod, "_ask", ask)
    monkeypatch.setattr(spec_mod, "planner_chain", lambda s: [])
    out = asyncio.run(spec_mod.advance(session=session, config=cfg, config_path=CONFIG,
                                       tickets_root=tmp / "tickets"))
    out.seen = seen
    return out


# ------------------------------------------------------------------ each loop task, written and started

# Each loop task (measured optimisation, long horizon, quality refinement) is written with its
# evaluator, constraints or rubric and protected inputs, and Start finds nothing missing.
@pytest.mark.parametrize("kind", sorted(TASKS))
def test_a_planner_turn_writes_each_loop_task_and_start_accepts_it(
        monkeypatch, tmp_path, world, kind):  # noqa: F811
    t = TASKS[kind]
    repo = _repo(tmp_path, t["fixture"])
    s = _turn(monkeypatch, tmp_path, repo, _answer(kind))
    assert s.status == "ready" and s.ticket_path, [x.text for x in s.turns[-2:]]
    text = Path(s.ticket_path).read_text()
    ticket, _ = ticket_doc.parse(text)
    want = t["ticket"]
    if kind == "measured-optimization":
        assert "## Evaluator\n\n- command: python bench/evaluate.py\n- metric: seconds" in text
        ev = ticket.evaluator
        assert (ev.command, ev.metric, ev.direction, ev.target, ev.min_delta, ev.repeats) == (
            "python bench/evaluate.py", "seconds", "min", 0.02, 0.001, 5)
        assert list(ev.files) == EVALUATOR["files"] and list(ev.tests) == EVALUATOR["tests"]
        # What scores the work is protected though the planner did not list it.
        assert set(ticket.protected_files) >= {*EVALUATOR["files"], *EVALUATOR["tests"]}
        assert ticket.constraints == ("No third-party dependencies.",)
    if kind == "long-horizon":
        # In the person's words, numbered by Haskap (a "C1:" the planner wrote is not doubled).
        assert "## Constraints\n\n- C1: No third-party dependencies: pyproject.toml" in text
        assert ticket.constraints == (NOTES_CONSTRAINTS[0][4:], NOTES_CONSTRAINTS[1])
        assert ticket.evaluator is None and ticket.rubric == ""
    if kind == "quality-refinement":
        assert "## Rubric\n\nrubric/rubric.yaml\n" in text and ticket.rubric == "rubric/rubric.yaml"
        # The rubric and the checks its mechanical criteria run.
        assert set(ticket.protected_files) == {"greet.py", "rubric/rubric.yaml",
                                               "rubric/flags_documented.py",
                                               "rubric/examples_run.py"}
    assert ticket.acceptance_criteria == tuple(want["acceptance_criteria"])
    assert s.recommendation["stack"] == t["stack"]

    # Start: what the stack needs of its task is there, and nothing is refused.
    assert blueprints.ticket_problems(t["stack"], ticket) == []
    d = _definition(world, t["stack"])
    said = v4.availability_problems(d, world["rts"], tickets_root=tmp_path / "tickets",
                                    ticket_path=s.ticket_path)
    assert said == [], [(p.path, p.message) for p in said]


# A measured-optimisation task written without an evaluator is ready, but Start says the stack
# needs a fixed evaluator.
def test_without_the_planner_s_loop_inputs_start_says_what_the_task_lacks(
        monkeypatch, tmp_path, world):  # noqa: F811
    repo = _repo(tmp_path, "unique-speed")
    s = _turn(monkeypatch, tmp_path, repo, _answer("measured-optimization", evaluator=None,
                                                   protected_files=[]))
    assert s.status == "ready"
    d = _definition(world, TASKS["measured-optimization"]["stack"])
    said = [p.message for p in v4.availability_problems(
        d, world["rts"], tickets_root=tmp_path / "tickets", ticket_path=s.ticket_path)]
    assert any("needs a fixed evaluator" in m for m in said), said


# ------------------------------------------------------------------ the task check

# A made-up evaluator file or rubric is refused at the task check with a plain reason, and no
# ticket is written.
def test_an_evaluator_or_rubric_that_is_not_in_the_repository_is_refused_at_the_task_check(
        monkeypatch, tmp_path):
    repo = _repo(tmp_path, "unique-speed")
    made_up = {**EVALUATOR, "command": "python bench/evaluate_fast.py",
               "files": ["bench/evaluate_fast.py"]}
    s = _turn(monkeypatch, tmp_path, repo, _answer("measured-optimization", evaluator=made_up))
    assert s.status != "ready" and not s.ticket_path
    assert not list((tmp_path / "tickets").glob("*T-UNIQ*.md")), "no ticket was written"
    said = s.turns[-1]
    assert said.who == "system"
    [line] = [x for x in said.text.splitlines() if x.startswith("- evaluator_missing:")]
    assert "bench/evaluate_fast.py which is not in the repository" in line
    assert "never one that does not exist" in line

    repo2 = _repo(tmp_path / "r2", "readme-rubric")
    s2 = _turn(monkeypatch, tmp_path / "r2", repo2,
               _answer("quality-refinement", rubric="rubric/quality.yaml"))
    assert s2.status != "ready" and not s2.ticket_path
    assert "rubric_missing: the rubric rubric/quality.yaml is not in the repository" in \
        s2.turns[-1].text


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

# The planner's long-horizon task, run by the loop engine with stand-in builders on the notes-cli
# fixture: loop/scope.json freezes its constraints, every brief carries them, and the constraint
# lost at milestone 3 is caught by the constraint check and repaired.
def test_the_planner_s_constraints_reach_the_loop_scope_and_every_brief(monkeypatch, tmp_path):
    f = FIX / "notes-cli"
    repo = _repo(tmp_path, "notes-cli")
    s = _turn(monkeypatch, tmp_path, repo, _answer("long-horizon"))
    ticket, _ = ticket_doc.parse(Path(s.ticket_path).read_text())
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


# ------------------------------------------------------------------ Change task

# Change task shows the planner the task as written, loop inputs included, and the corrected
# evaluator target and constraints replace them in the revised ticket.
def test_change_task_shows_the_planner_its_loop_inputs_and_takes_the_correction(
        monkeypatch, tmp_path):
    repo = _repo(tmp_path, "unique-speed")
    s = _turn(monkeypatch, tmp_path, repo, _answer("measured-optimization"))
    text = Path(s.ticket_path).read_text()
    spec_session.reopen_for_change(s, sha256="ab" * 32, ticket_text=text, request_id="r2")
    spec_session.append(s, "human", "The target is 0.01 seconds, and keep Python 3.11 support.")
    revised = _answer("measured-optimization", evaluator={**EVALUATOR, "target": 0.01},
                      constraints=["No third-party dependencies.", "Keeps Python 3.11 support."])
    s = _turn(monkeypatch, tmp_path, repo, revised, session=s)
    # What the planner was shown: the task as written, its loop inputs included.
    assert "## Evaluator" in s.seen[-1] and "- target: 0.02" in s.seen[-1]
    assert "## Constraints" in s.seen[-1]
    assert s.status == "ready" and len(s.ticket_versions) == 1
    v2, _ = ticket_doc.parse(Path(s.ticket_path).read_text())
    assert v2.evaluator.target == 0.01 and v2.constraints[-1] == "Keeps Python 3.11 support."
    assert ticket_doc.revision_of(Path(s.ticket_path).read_text())["sha256"] == "ab" * 32


# ================================================================== the pinned runtimes, the real server path

from harness.runtime import confine, sandbox
from tests.support import planner_world as pw
from tests.support import probes
from tests.support.claude_standin import needs_claude_code
from tests.support.plan_standin import needs_codex

# The Kimi Code planner's dormant path, exercised against stand-ins only
# (docs/providers-policy.md), as tests/planning/test_task_planner_plans.py does.
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

CAN, WHY = sandbox.available()
CONNECTIONS = [pytest.param("chatgpt", marks=needs_codex()),
               pytest.param("claude-code", marks=needs_claude_code()),
               "kimi-code"]
BENCH = {"bench/__init__.py": "",
         "bench/evaluate.py": "import json, os\n\njson.dump({'seconds': 0.1}, open(os.path.join("
                              "os.environ['HASKAP_OUT'], 'metrics.json'), 'w'))\n",
         "bench/pages.json": "[3, 2]\n"}
PAGING = {"id": "T-1", "problem": "src/paginate.py:total_pages is slow on long lists. Make it "
                                  "faster on the fixed benchmark without changing its answers.",
          "expected_files": ["src/paginate.py"],
          "definition_of_done": "1. total_pages answers as before. 2. bench/evaluate.py reports "
                                "seconds at or below the target.",
          "acceptance_criteria": [("total_pages answers as before on every case in "
                                  "test_paginate.py"),
                                  "bench/evaluate.py reports at most 0.05 seconds"],
          "new_files": [], "new_symbols": [], "external_names": [], "protected_files": [],
          "limitations": [], "constraints": ["No third-party dependencies."],
          "evaluator": {"command": "python bench/evaluate.py", "metric": "seconds",
                        "direction": "min", "target": 0.05, "min_delta": 0.001, "repeats": 3,
                        "files": ["bench/evaluate.py", "bench/pages.json", "bench/__init__.py"],
                        "tests": ["test_paginate.py"]},
          "rubric": ""}


# Provides plan_ui_for(route): the real UI server on that plan's stand-in, stopped after the test.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from pw.plan_ui_factory(tmp_path, monkeypatch)


# Writes `files` into `repo` and commits them.
# Side effects: writes files and makes a git commit in `repo`.
def _commit(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    subprocess.run(["git", "-C", str(repo), "add", *files], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org",
                    "commit", "-qm", "bench"], check=True, capture_output=True)


# On each plan's runtime the strict schema given to it holds the evaluator, constraints and rubric
# fields, and the measured-optimisation answer comes back as a ticket the loop accepts.
@pytest.mark.slow
@pytest.mark.toolchain
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
@pytest.mark.parametrize("route", CONNECTIONS)
def test_each_plan_s_runtime_carries_the_loop_inputs_through_the_strict_schema(
        plan_ui_for, monkeypatch, route):
    ui, plan = plan_ui_for(route)
    _commit(ui["repo"], BENCH)
    monkeypatch.setattr(pw, "spec_fields", lambda transcript: {
        "ready": True, "reply": "Ticket ready.", "ticket": PAGING, "notes": "", "refusal": "",
        "setup": {"stack": ["measured-optimization", "independent-review"], "builders": 1,
                  "verification": ["the fixed evaluator"]}})
    sid = pw.open_conversation(ui, "total_pages is slow; make it faster on bench/evaluate.py.")
    done = pw.settle(ui, sid)
    assert done["status"] == "ready" and done["ticket_path"], done.get("turn")
    sent = plan.requests()[-1]["schema"]
    defs = sent.get("$defs") or {}
    ticket = defs.get("TicketOut") or {}
    assert {"constraints", "evaluator", "rubric"} <= set(ticket.get("properties") or {}), sent
    assert set(defs["EvaluatorOut"]["properties"]) == {
        "command", "metric", "direction", "target", "target_ratio", "min_delta", "repeats",
        "files", "tests"}
    parsed, _ = ticket_doc.parse(Path(done["ticket_path"]).read_text())
    assert parsed.constraints == ("No third-party dependencies.",)
    ev = parsed.evaluator
    assert (ev.command, ev.metric, ev.target, ev.repeats) == ("python bench/evaluate.py",
                                                              "seconds", 0.05, 3)
    assert set(parsed.protected_files) >= {"bench/evaluate.py", "bench/pages.json",
                                           "test_paginate.py"}
    assert done["recommendation"]["stack"] == ["measured-optimization", "independent-review"]
    assert blueprints.ticket_problems(done["recommendation"]["stack"], parsed) == []


# A target relative to the baseline ("5x faster") is written as target_ratio 5 with no absolute
# target, through the plan runtime's strict schema (ChatGPT plan and Claude Code).
@pytest.mark.slow
@pytest.mark.toolchain
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
@pytest.mark.parametrize("route", CONNECTIONS[:2])
def test_a_target_relative_to_now_is_a_ratio_the_loop_fixes_from_its_baseline(
        plan_ui_for, monkeypatch, route):
    ui, _plan = plan_ui_for(route)
    _commit(ui["repo"], BENCH)
    ticket = {**PAGING, "evaluator": {**PAGING["evaluator"], "target": None, "target_ratio": 5},
              "acceptance_criteria": [PAGING["acceptance_criteria"][0],
                                      ("bench/evaluate.py reports seconds at most a fifth of the "
                                       "measured baseline")]}
    monkeypatch.setattr(pw, "spec_fields", lambda transcript: {
        "ready": True, "reply": "Ticket ready.", "ticket": ticket, "notes": "", "refusal": "",
        "setup": {"stack": ["measured-optimization", "independent-review"], "builders": 1,
                  "verification": ["the fixed evaluator"]}})
    sid = pw.open_conversation(ui, "total_pages is slow; make it 5x faster on bench/evaluate.py.")
    done = pw.settle(ui, sid)
    assert done["status"] == "ready" and done["ticket_path"], done.get("turn")
    text = Path(done["ticket_path"]).read_text()
    assert "- target_ratio: 5" in text and "- target:" not in text
    ev = ticket_doc.parse(text)[0].evaluator
    assert (ev.target, ev.target_ratio) == (None, 5.0)


# ------------------------------------------------------------------ a report-only task's scope

REPORT = {"id": "T-Q", "problem": "Which de-duplication approaches keep first-occurrence order, "
                                  "and what does each cost? Answer from the repository and "
                                  "public sources; change nothing in the repository.",
          "expected_files": [], "new_files": [], "protected_files": ["uniq/core.py"],
          "definition_of_done": "A sourced report answering the question, with uncertainties "
                                "stated.",
          "acceptance_criteria": ["The report names each approach with a cited source"]}


# Builds a ready planner answer for the report-only REPORT ticket on `stack`, fields overridden by
# `ticket`.
def _report(stack, **ticket) -> SpecOut:
    return SpecOut.model_validate({"ready": True, "reply": "Ticket ready.",
                                   "ticket": {**REPORT, **ticket},
                                   "setup": {"stack": stack, "verification": ["the report"]}})


# A report-only task passes validation with no files to change and no diff limit, while the same
# ticket as a change is refused on scope.
def test_a_report_only_task_needs_no_files_to_change_and_a_change_still_does(tmp_path):
    repo = _repo(tmp_path, "unique-speed")
    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo})
    report = spec_mod._to_ticket(_report(["evidence-research"]), repo)
    assert spec_mod.validate(report, cfg, change=False).ticket_problems == ()
    refused = spec_mod.validate(report, cfg, change=True).ticket_problems
    [scope] = [p for p in refused if p.startswith("scope:")]
    assert "changes the repository but names no files" in scope and "report-only" in scope
    # A report reads as many files as it needs: no diff limit applies.
    many = report.model_copy(update={"expected_files": ("uniq/core.py", "bench/evaluate.py"),
                                     "protected_files": ("tests",)})
    assert ticket_gate.validate(ticket=many, repo=repo, max_files=1, change=False).valid
    over = ticket_gate.validate(ticket=many, repo=repo, max_files=1, change=True)
    assert [p.check for p in over.problems] == ["scope"]


# The planner's report-only task (evidence or computational research) is ready with no files to
# change and its protected file kept.
@pytest.mark.parametrize("stack", [["evidence-research"], ["computational-research"]])
def test_the_planner_s_report_only_task_is_accepted_with_no_files_to_change(
        monkeypatch, tmp_path, stack):
    repo = _repo(tmp_path, "unique-speed")
    s = _turn(monkeypatch, tmp_path, repo, _report(stack))
    assert s.status == "ready" and s.ticket_path, s.turns[-1].text
    t, _ = ticket_doc.parse(Path(s.ticket_path).read_text())
    assert t.expected_files == () and t.new_files == () and t.protected_files == ("uniq/core.py",)


# A change task that names no files is sent back to the planner with the scope reason.
def test_the_planner_s_change_with_no_files_is_still_sent_back(monkeypatch, tmp_path):
    repo = _repo(tmp_path, "unique-speed")
    s = _turn(monkeypatch, tmp_path, repo, _report(["implement", "independent-review"]))
    assert s.status != "ready" and not s.ticket_path
    assert "- scope: this task changes the repository but names no files" in s.turns[-1].text


# The investigation run's own task check (`pipeline.run_investigation`) holds a report to the
# report's rule, so it passes validation instead of being rejected.
def test_an_investigation_run_starts_on_a_report_task_with_no_files_to_change(tmp_path):
    from harness import pipeline
    from harness.record import events

    repo = _repo(tmp_path, "unique-speed")
    ticket = spec_mod._to_ticket(_report(["evidence-research"]), repo)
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
