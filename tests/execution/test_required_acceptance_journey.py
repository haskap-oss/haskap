# tests/execution/test_required_acceptance_journey.py
# Purpose: Checks that a failing required acceptance test blocks a successful ending: the change
#   goes back to the builders, or a test asking more than its criterion gets one recorded
#   correction; a builder's test file at an acceptance test's path still counts beside it, and
#   Start refuses a task whose criteria the plan cannot show.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs on the stand-ins (real UI, real sandboxed run, real pytest runs, scripted models:
# tests/support/testfirst_world.py) in trial mode (two rounds). A test engineer that keeps the
# failing test, a "correction" that deletes it, and the gate's rules for a failing acceptance
# test are covered in tests/review_gate/test_required_evidence.py.
# HASKAP_TEST_SHOTS names a directory for screenshots of the run pages (stand-in).

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.execution import test_test_first_journey as _tf
from tests.support.shots import shots_folder

# The test-first world's fixture and helpers (a real UI, sandboxed runs, scripted models).
world = _tf.world
_one, _run_task = _tf._one, _tf._run_task

pytestmark = [pytest.mark.slow]

AC2_TEST = "tests/test_acceptance_wordcount.py::test_the_command_prints_the_most_frequent_first"
SHOTS = shots_folder("required-acceptance-journey")


# Returns the events with the given event name.
def _of(events, name):
    return [e for e in events if e["event"] == name]


# Saves screenshots of the run page (header, completeness box) and its Activity, desktop and
# phone, when a shots folder is set and headless Chrome exists.
# Side effects: PNG files under SHOTS; fails the test on page errors.
def _shots(world, run_dir: Path, name: str) -> None:
    if not SHOTS.parts:
        return
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    for size, (w, h) in {"desktop": (1280, 900), "phone": (390, 844)}.items():
        page = Page(run_dir.parent.parent / f"chrome-{name}-{size}", w, h)
        try:
            signin.open_signed_in(page, world, f"/#run/{run_dir.name}")
            page.js("await until(() => document.querySelector('[data-part=completeness]'), 30000);"
                    " await document.fonts.ready; await new Promise(r => setTimeout(r, 400)); return 1")
            page.js("selectTab('review'); return 1")
            page.shot(SHOTS / f"{name}-run-{size}-standin.png")
            page.js("document.querySelector('[data-part=completeness]').scrollIntoView(); return 1")
            page.shot(SHOTS / f"{name}-completeness-{size}-standin.png")
            page.goto(page.js("return location.href").split("#")[0] + f"#run/{run_dir.name}/activity")
            page.js("await until(() => document.querySelector('li.tl'), 20000);"
                    " await new Promise(r => setTimeout(r, 400)); return 1")
            page.js("const r = [...document.querySelectorAll('li.tl')].find(li => /back to the "
                    "builders|corrected|correction/.test(li.textContent)); if (r) "
                    "r.scrollIntoView({block: 'center'}); return 1")
            page.shot(SHOTS / f"{name}-activity-{size}-standin.png")
            fixed = page.js("const r = [...document.querySelectorAll('li.tl')].find(li => /The test "
                            "engineer (corrected|checked)/.test(li.textContent)); if (r) "
                            "r.scrollIntoView({block: 'center'}); return r ? r.textContent : ''")
            if fixed:
                page.shot(SHOTS / f"{name}-activity-correction-{size}-standin.png")
            assert not page.errors, page.errors
        finally:
            page.close()


# A required acceptance test failing on the round 1 change fails the gate on
# required_check:acceptance_criteria and goes back with the failure; the round 2 change passes,
# and only then does the run await approval.
def test_a_failing_acceptance_test_goes_back_to_the_builders_and_the_fixed_change_passes(world):
    (world["switches"] / "bugged").write_text("1")
    run_dir, events = _run_task(world["state"])
    gates = _of(events, "gate")
    assert [g["round"] for g in gates] == [1, 2], [e["event"] for e in events]
    # Round 1: the acceptance test failed on the selected change, a required check.
    assert "required_check:acceptance_criteria" in gates[0]["failures"]
    first = _of(events, "completeness")[0]
    assert first["blocking"] == ["AC2"] and first["acceptance"]["failed"] == [AC2_TEST]
    sent = _one(events, "gate_sent_back")
    assert sent["round"] == 1 and sent["next_round"] == 2
    assert set(sent["failures"]) - {"human_approval"} == {"required_check:acceptance_criteria"}
    assert any(AC2_TEST in f for f in sent["findings"]), sent["findings"]
    assert any("criterion, unchanged:" in f for f in sent["findings"])
    assert _one(events, "repair_baseline")["chosen_by"] == "gate"
    # Not "awaiting approval" until a change passed it.
    last = _of(events, "completeness")[-1]
    assert last["complete"] and not last["blocking"]
    assert gates[1]["failures"] == ["human_approval"] or gates[1]["passed"]
    assert _one(events, "ticket_outcome")["status"] == "awaiting_approval"
    assert not _of(events, "acceptance_tests_repaired")
    _shots(world, run_dir, "bugged")


# A test that also asserts how the command is written fails every round at the same assertion;
# at the last gate it gets one recorded correction against AC2's unchanged text, and the
# corrected test runs again on the selected candidate and passes.
def test_a_test_asking_more_than_its_criterion_is_corrected_on_the_record_and_run_again(world):
    (world["switches"] / "overreach").write_text("1")
    run_dir, events = _run_task(world["state"])
    runs = _of(events, "acceptance_tests_run")
    # Rounds 1 and 2 failed at the same assertion; the first went back to the builders.
    assert [r["round"] for r in runs[:2]] == [1, 2]
    assert all(r["results"][AC2_TEST] == "failed" for r in runs[:2])
    assert _one(events, "gate_sent_back")["round"] == 1
    fixed = _one(events, "acceptance_tests_repaired")
    assert fixed["at_gate"] and fixed["round"] == 2 and fixed["rejected"] == ""
    assert fixed["candidate_id"] == runs[1]["candidate_id"]
    [c] = fixed["corrections"]
    assert c["test"] == AC2_TEST and c["kind"] == "persistent" and c["changed"]
    assert "failed at the same assertion" in c["why"] and "rounds 1, 2" in c["why"]
    assert "argparse" in c["diff"] and c["diff"].count("\n-") >= 1
    assert c["before_sha256"] != c["after_sha256"]
    # The criterion it names, quoted unchanged from the task.
    plan_criteria = next(t for e in _of(events, "plan") for t in e["tickets"])["acceptance_criteria"]
    assert c["criteria"] == ["AC2"] and c["criteria_text"] == {"AC2": plan_criteria[1]}
    assert c["base_before"] == "failed" and c["base_after"] == "failed"   # still fails on the base
    # Run afresh on the selected candidate with the corrected tests, and recorded so.
    again = runs[-1]
    assert again["tests_commit"] == fixed["commit"] and again["results"][AC2_TEST] == "passed"
    assert again["candidate_id"] == fixed["candidate_id"]
    first, last = _of(events, "completeness")[-2:]
    assert first["blocking"] == ["AC2"] and last["complete"]
    ev = next(e for c in last["criteria"] if c["id"] == "AC2" for e in c["evidence"]
              if e["kind"] == "test")
    assert ev["result"] == "passed" and ev["corrected"]["at_gate"] and ev["corrected"]["changed"]
    assert last["criteria"][1]["text"] == plan_criteria[1]        # the requirement as written
    assert (run_dir / "completeness" / f"{last['candidate_id']}-r2-corrected" / "junit.xml").is_file()
    assert _one(events, "ticket_outcome")["status"] == "awaiting_approval"
    _shots(world, run_dir, "corrected")


# A builder's own test file at the acceptance test's path, with a test of the same name, runs
# beside it as __own.py: both count, and the collision is recorded and shown on the run page
# in a real browser (required only when HASKAP_BROWSER_TESTS=required).
def test_a_builder_test_file_at_an_acceptance_test_path_still_counts_beside_it(world):
    (world["switches"] / "collide").write_text("1")
    run_dir, events = _run_task(world["state"])
    build = _of(events, "build")[-1]
    assert "tests/test_acceptance_wordcount.py" in build["files"] and build["tests_passed"]
    done = _of(events, "completeness")[-1]
    assert done["collisions"] == [{"path": "tests/test_acceptance_wordcount.py",
                                   "own_as": "tests/test_acceptance_wordcount__own.py"}]
    ev = {(e["test"], e["origin"]): e for c in done["criteria"] for e in c["evidence"]
          if e["kind"] == "test"}
    name = "::test_counts_words_ignoring_case"
    # The acceptance test, under its recorded id, and the builder's same-named test beside it.
    assert ev[("tests/test_acceptance_wordcount.py" + name, "acceptance")]["result"] == "passed"
    own = ev[("tests/test_acceptance_wordcount__own.py" + name, "candidate")]
    assert own["result"] == "passed" and own["file"] == "tests/test_acceptance_wordcount.py"
    assert done["acceptance"]["total"] == 3 and done["acceptance"]["failed"] == []
    junit = (run_dir / "completeness" / f"{done['candidate_id']}-r1" / "junit.xml").read_text()
    assert "test_acceptance_wordcount__own" in junit and 'name="test_runs_of_spaces' in junit
    assert done["complete"] and _one(events, "ticket_outcome")["status"] == "awaiting_approval"
    from harness.ui import completeness_view

    r = completeness_view.of(run_dir)
    assert r["collisions"] == done["collisions"]
    line = next(x for c in r["criteria"] for x in c["evidence"] if "__own.py" + name in x)
    assert "it is in tests/test_acceptance_wordcount.py, which has the path of an acceptance" in line
    # The run page says it, in a real browser.
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        if os.environ.get("HASKAP_BROWSER_TESTS") == "required":
            pytest.fail("no headless Chrome here")
        return
    for size, (w, h) in {"desktop": (1280, 900), "phone": (390, 844)}.items():
        page = Page(run_dir.parent.parent / f"chrome-collide-{size}", w, h)
        try:
            signin.open_signed_in(page, world, f"/#run/{run_dir.name}")
            # The criteria are the Review tab's checklist.
            said = page.js("await until(() => document.querySelector('[data-part=completeness]'), 30000);"
                           " selectTab('review');"
                           " const p = document.querySelector('[data-part=completeness-collision]');"
                           " if (p) p.scrollIntoView({block: 'center'}); return p ? p.textContent : ''")
            assert said == ("The change has its own tests/test_acceptance_wordcount.py, the path of an "
                            "acceptance test file: both ran, the change’s tests as "
                            "tests/test_acceptance_wordcount__own.py."), said
            if SHOTS.parts:
                SHOTS.mkdir(parents=True, exist_ok=True)
                page.shot(SHOTS / f"collision-completeness-{size}-standin.png")
            assert not page.errors, page.errors
        finally:
            page.close()


# Start on a task whose criterion asks for a review of each milestone, with a plan that reviews
# only the finished change, starts nothing and says why (criteria_infeasible).
def test_start_refuses_a_task_whose_criteria_the_plan_cannot_show(world):
    from harness.decide import ticket_doc
    from harness.models import CriterionCheck, Ticket

    st = world["state"]
    ticket = Ticket(id="T-1", problem="Build a wordcount package.", definition_of_done="d",
                    new_files=("wordcount/__init__.py",),
                    acceptance_criteria=("Counting 'A b a' gives a: 2 and b: 1",
                                         "Each milestone is independently reviewed"),
                    criteria_checks=(CriterionCheck(id="AC1", verify_by="tests"),
                                     CriterionCheck(id="AC2", verify_by="records:review",
                                                    scope="each_milestone")))
    path = st.tickets_root / "0042-T-1.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ticket_doc.render(ticket))
    params = st.setup("", stack=["prepare", "test-design", "implement", "independent-review"])["parameters"]
    # The team from the saved profiles, every role on an API key: the
    # allowance approved, as the setup page asks before Start.
    params["allowance_approved"] = True
    # The run starts in the trial mode: its allowance and rounds that mode's.
    from harness.config import load_config

    trial = load_config(st.config_path, mode="trial")
    params["run_usd"], params["max_rounds"] = trial.budget.run_usd, trial.max_rounds
    checked = st.workflow_check(parameters=params, mode="trial", version=4)
    assert checked["ok"], [(p["path"], p["message"]) for p in checked["problems"]]
    before = {p.name for p in st.runs_root.iterdir()} if st.runs_root.exists() else set()
    got = st.start_run(ticket_path=path.name, mode="trial", workflow=checked["definition"],
                       request_id="req-infeasible")
    assert got.get("kind") == "criteria_infeasible", got
    assert got["error"].startswith("Nothing was started: this plan cannot show every acceptance "
                                   "criterion met. AC2 asks for an independent review of each "
                                   "milestone, but this plan reviews only the finished change")
    assert "Task Planner" in got["recovery"]
    after = {p.name for p in st.runs_root.iterdir()} if st.runs_root.exists() else set()
    assert after == before, "a run was started"
