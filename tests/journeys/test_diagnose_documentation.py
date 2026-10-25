# tests/journeys/test_diagnose_documentation.py
# Purpose: Runs Diagnose and repair on a task that asks for documentation and checks
#   that a reproduction that edits the README is refused and that Documentation runs
#   only on the repair.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A real sandboxed run on the stand-ins (the world of tests/support/loop_journeys.py:
# the real UI server, a team set up on the UI's setup path, the real
# `harness run`; only the providers' answers are scripted), on the cart-discount
# fixture with a task that says to document the fix in the README. The
# builder's first reproduction also edits README.md: Haskap refuses it (never
# run, no measurement) and files it as a failed check, "Reproduction refused: it
# changes more than tests (README.md) ...". The second adds tests only: Haskap
# runs it on the original version, where it fails (a measurement).
# Documentation does not run on either reproduction (its rule is recorded as not
# applying: "reproduction build: tests only") and runs on the repair, whose
# README it updates; the run completes. Activity and Review say each
# reproduction as Haskap's check recorded it. HASKAP_TEST_SHOTS names a directory
# for the screenshots (-standin).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import loop_journeys as lj
from tests.support.journey_world import JourneyWorld, Scripted, Seen, say
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("diagnose-documentation")
FIX = lj.FIX / "cart-discount"
B = FIX / "builder"
REPRO = "tests/test_discount_repro.py::test_ac1_ten_percent_off_keeps_the_cents"
# The fixture's task, asking for the fix to be documented in the README (synthetic).
TICKET = (FIX / "ticket.md").read_text().replace(
    "2. Totals that were right stay right.",
    "2. Totals that were right stay right.\n3. The fix is documented in the README.")
DOCS = ("\n## Discounts\n\nA percentage discount keeps the cents: 10% off 19.99 totals "
        "17.99 (`cart.py`).\n")


# Scripted Documentation role, answering only when the finish schema asks for
# statements: first appends a section to README.md in its copy, then finishes.
# Returns: The scripted answer, or None when the request is not Documentation's.
def documentation(s: Seen):
    props = lj.finish_props(s)
    if not {"statements", "unchanged_because"} <= props:
        return None
    if s.results == 0:
        return say("terminal", command=lj.write_files({"README.md": (FIX / "repo" / "README.md")
                                                       .read_text() + DOCS}))
    return say("finish", message="done",
               files=[{"path": "README.md", "change": "updated",
                       "reason": "the discount now keeps the cents"}],
               statements=[{"file": "README.md", "statement": "a percentage discount keeps the cents",
                            "source": "cart.py"}],
               checks=[], uncertainties=[], outside_docs=[], unchanged_because="")


# Builds the world and runs Diagnose and repair with Independent review on the
# cart-discount fixture with the documentation-asking task.
# Returns: {"world", "run_id", "run_dir"}; the caller closes the world.
# Errors: Closes the world and re-raises on any failure while setting up or running.
def journey(root: Path) -> dict:
    seen: dict = {}
    repro = (B / "test_discount_repro.py").read_text()
    fixed = {"cart.py": (B / "cart-fixed.py").read_text(),
             "tests/test_discount_regression.py": (B / "test_discount_regression.py").read_text()}

    # Scripted builder: the first reproduction writes the test and a README note, the
    #   retry restores the README, and the repair writes the fix and its regression
    #   test.
    # Returns: The terminal commands to run.
    def build(s: Seen) -> list[str]:
        if "loop step: reproduce" in s.text:
            if lj._first_requests(seen, "reproduce", s) == 1:
                # The first reproduction also notes the defect in the README.
                return [lj.write_files({"tests/test_discount_repro.py": repro,
                                        "README.md": "# cart\n\nKnown defect: discounts drop the "
                                                     "cents.\n"})]
            # The retry starts from the first attempt: it takes the README out again.
            return [lj.write_files({"tests/test_discount_repro.py": repro,
                                    "README.md": (FIX / "repo" / "README.md").read_text()})]
        return [lj.write_files(fixed)]

    hyp = {"id": "H1", "statement": "the discount is floored, dropping the cents",
           "evidence": "cart.py uses // for the discount", "status": "open",
           "test_by": "a discount with cents"}
    answers = {
        "DiagnosisOut": lambda s: {"symptom": "10% off 19.99 totals 18.99", "expected": "17.99",
                                   "relevant_files": ["cart.py"], "records": ["the task's report"],
                                   "hypotheses": [hyp]},
        "ReproductionOut": lambda s: {"tests": [REPRO], "symptom": "total is 18.99",
                                      "expected": "17.99", "hypotheses": [hyp]},
        "RepairOut": lambda s: {
            "cause": "cart.py: the discount is floor-divided", "change": "true division",
            "regression_tests": ["tests/test_discount_regression.py::test_ac1_quarter_off_keeps_the_cents"],
            "hypotheses": [{**hyp, "status": "confirmed"}]},
    }
    script = Scripted()
    script.custom += [documentation, lj.LoopScript(build=build, answers=answers)]
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        lj.seed(w, lj.tree(FIX / "repo"))
        sid = lj.task(w, TICKET, "Fix the discount that drops the cents, and document it")
        d = lj.team(w, sid, ["diagnose-repair", "independent-review"], edit=lj.reviewers_elsewhere)
        run_id, run_dir = lj.run(w, d)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir}
    except BaseException:
        w.close()
        raise


# Module-scoped fixture: the journey() run; its world is closed after the module.
@pytest.fixture(scope="module")
def dr_run(tmp_path_factory):
    out = journey(tmp_path_factory.mktemp("dr-docs") / "w")
    try:
        yield out
    finally:
        out["world"].close()


# Returns: The rows of run_dir/audit.jsonl.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Returns: The "facts" of the loop's last state version.
def _facts(run_dir: Path) -> dict:
    from harness.loop import state

    return state.read(run_dir, state.versions(run_dir)[-1]["version"])["facts"]


# Returns: The round number at the end of a candidate id ("...-b<round>").
def _round(cid: str) -> int:
    return int(cid.rsplit("-b", 1)[1])


# Documentation's rule is recorded as not applying on both reproductions and applies on
# the repair because the task asks; the first reproduction is refused and never run, and
# the second is measured.
def test_documentation_runs_on_the_repair_never_on_a_reproduction(dr_run):
    run_dir = dr_run["run_dir"]
    audit = _audit(run_dir)
    [end] = [e for e in audit if e["event"] == "loop_outcome"]
    [ticket] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert (end["kind"], ticket["status"]) == ("completed", "awaiting_approval"), end
    tries = _facts(run_dir)["reproduction_attempts"]
    repro_rounds = [_round(a["candidate_id"]) for a in tries]
    assert len(repro_rounds) == 2, tries
    rules = {e["round"]: e for e in audit if e["event"] == "documentation_rule"}
    builds = sorted(e["round"] for e in audit if e["event"] == "build")
    [repair_round] = [r for r in builds if r not in repro_rounds]
    # Each reproduction: the rule recorded as not applying, with the build's
    # contract as the reason (the task does ask for documentation), and no call.
    for r in repro_rounds:
        assert rules[r]["applies"] is False and rules[r]["reasons"] == [], rules[r]
        assert rules[r]["detail"] == "reproduction build: tests only", rules[r]
        skips = [e["condition"] for e in audit if e["event"] == "stage_skipped"
                 and e["stage"] == "document" and e["round"] == r]
        assert skips == ["not on this build: reproduction build: tests only"], skips
    updates = {e["round"]: e for e in audit if e["event"] == "documentation_update"}
    assert set(updates) == {repair_round}, updates
    # The repair: the rule holds because the task asks, and its README is in the candidate.
    assert rules[repair_round]["applies"] and [c["clause"] for c in rules[repair_round]["reasons"]] \
        == ["task_asks"], rules[repair_round]
    assert updates[repair_round]["outcome"] == "updated" and updates[repair_round]["files"] == ["README.md"]
    [repair_build] = [e for e in audit if e["event"] == "build" and e["round"] == repair_round]
    assert "README.md" in repair_build["files"], repair_build
    started = [e for e in audit if e["event"] == "role_started" and e["role"] == "documentation"]
    assert started and {e.get("round") for e in started} <= {repair_round}, started
    # The first reproduction (the builder's own README edit) was refused and
    # never run; the second ran on the original version and failed there.
    assert tries[0]["refused"] and not tries[0]["measurement_id"], tries[0]
    assert "it changes more than tests (README.md)" in tries[0]["why"], tries[0]
    assert tries[1]["reproduced"] and tries[1]["measurement_id"], tries[1]
    # The loop's own row for the refused one never says it ran on the original version.
    from harness.loop import state

    doc = state.read(run_dir, state.versions(run_dir)[-1]["version"])
    [row] = [c for c in doc["candidates"] if c["candidate_id"] == tries[0]["candidate_id"]]
    assert row["outcome"] == "reproduction" and "run on the original" not in row["why"], row
    assert row["why"].startswith("the reproduction; refused: it changes more than tests"), row
    reps = [e for e in audit if e["event"] == "measurement" and e["purpose"] == "reproduction"]
    assert [m["measurement_id"] for m in reps] == [tries[1]["measurement_id"]]


# The refusal is a check_failed ledger finding in plain words, and Activity shows it as
# failed, never as "without evidence".
def test_the_refusal_is_a_failed_check_in_plain_words(dr_run):
    from harness.ui import reader

    run_dir = dr_run["run_dir"]
    [f] = [e for e in _audit(run_dir) if e["event"] == "ledger_finding"
           and "P-reproduced" in e["requirement_ids"]]
    assert f["detector"] == "check_failed", f
    assert f["detail"].startswith("Reproduction refused: it changes more than tests (README.md); "
                                  "a reproduction adds tests only"), f["detail"]
    lv = reader.live_view(run_dir)
    [line] = [t for t in lv["timeline"] if t.get("loop_event") == "ledger_finding"
              and "README.md" in t["words"]]
    assert line["words"].startswith("Reproduction refused: it changes more than tests (README.md)"), line
    assert "without evidence" not in line["words"] and line["state"] == "failed", line


# Activity and Review say the refused reproduction was never run on the original version
# and the second one failed there as expected.
def test_activity_and_review_say_each_reproduction_as_recorded(dr_run):
    from harness.ui import reader

    run_dir = dr_run["run_dir"]
    tries = _facts(run_dir)["reproduction_attempts"]
    refused, reproduced = (_round(a["candidate_id"]) for a in tries)
    lv = reader.live_view(run_dir)
    checks = {(t["round"], t["check"]): t for t in lv["timeline"] if t["kind"] == "check"
              and t.get("expected") == "reproduction"}
    # Refused: never run on the original version, so never "failed as expected";
    # the refusal itself is said once, by its check's finding (a failed check).
    assert checks[(refused, "tests")]["said"] == ("Tests on the reproduction build; it was "
                                                 "refused, so Haskap never ran it on the original "
                                                 "version"), checks[(refused, "tests")]
    assert "not applicable" not in checks[(refused, "efficacy")]["said"]
    said = [t for t in lv["timeline"] if "Reproduction refused" in (t.get("words") or t.get("said") or "")]
    assert [t["state"] for t in said] == ["failed"], said
    # The build's line says it was not run there, never "run on the original version".
    [row] = [c for r in lv["execution"]["rounds"] for c in r["candidates"] if c["round"] == refused]
    assert not [x for x in row["reasons"] if "run on the original" in x], row["reasons"]
    # Reproduced: Haskap's run on the original recorded the failure.
    assert checks[(reproduced, "tests")]["said"] == \
        "The reproduction failed on the original version, as expected"
    assert checks[(reproduced, "tests")]["state"] == "done"
    review = {c["round"]: c for c in lv["candidates"] if c["reproduction"]}
    assert set(review) == {refused, reproduced}, review
    r1, r2 = review[refused]["reproduction_said"], review[reproduced]["reproduction_said"]
    assert r1["tests"]["state"] == "failed" and r1["tests"]["label"].startswith("Reproduction refused")
    assert r2["tests"]["state"] == "passed" and tries[1]["measurement_id"] in r2["tests"]["detail"]
    assert not any("as expected" in json.dumps(x) for x in (r1, checks[(refused, "tests")]))


# In Chrome, Activity names the refusal and the expected failure once each, and Review
# shows each reproduction's tests row with its state.
@pytest.mark.browser
def test_the_run_page_says_the_refusal_and_the_reproduction(dr_run, tmp_path, monkeypatch):
    from tests.planning.test_specialists import _need_browser
    from tests.support.browser import Page
    from tests.support.signin import open_signed_in

    _need_browser()
    w, rid = dr_run["world"], dr_run["run_id"]
    tries = _facts(dr_run["run_dir"])["reproduction_attempts"]
    refused, reproduced = (_round(a["candidate_id"]) for a in tries)
    w.apply_env(monkeypatch)
    page = Page(tmp_path / "chrome", width=1440, height=960)
    try:
        open_signed_in(page, w.base, f"/#run/{rid}/activity", session=w.ui["session"])
        lines = page.js("""await until(() => document.querySelectorAll('#panel-activity li.tl').length > 10, 30000);
            return [...document.querySelectorAll('#panel-activity li.tl')].map(l => l.innerText)""", timeout=60)
        assert sum("Reproduction refused: it changes more than tests (README.md)" in x
                   for x in lines) == 1, lines
        assert not [x for x in lines if "without evidence" in x], lines
        assert sum("failed on the original version, as expected" in x for x in lines) == 1, lines
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("[...document.querySelectorAll('#panel-activity li.tl')].find(l => l.innerText"
                    ".includes('Reproduction refused')).scrollIntoView({block: 'center'}); return 1")
            page.shot(SHOTS / "dr-docs-activity-desktop-standin.png")
        # Review: each reproduction is an earlier round's candidate, opened in place.
        page.js(f"location.hash = '#run/{rid}/review'; return 1")
        said = {}
        for n in (refused, reproduced):
            said[n] = page.js(f"""const c = await until(() => document.getElementById('cand-r{n}-candidate-a'), 30000);
                document.querySelector('[data-part=earlier-rounds]').open = true; c.open = true;
                await until(() => c.querySelector('[data-part=reproduction-tests]'), 30000);
                await new Promise(r => setTimeout(r, 500));
                const row = c.querySelector('[data-part=reproduction-tests]');
                return {{state: row.dataset.state, text: row.innerText,
                  regression: c.querySelector('[data-part=reproduction-regression]').innerText}}""",
                              timeout=60)
            if SHOTS.name:
                page.js(f"document.querySelector('#cand-r{n}-candidate-a [data-part=reproduction-tests]').scrollIntoView({{block: 'center'}}); return 1")
                page.shot(SHOTS / f"dr-docs-review-r{n}-desktop-standin.png")
        assert said[refused]["state"] == "failed" and "Reproduction refused" in said[refused]["text"], said
        assert "as expected" not in said[refused]["text"] and "not applicable" not in said[refused]["regression"]
        assert said[reproduced]["state"] == "passed" and "as expected" in said[reproduced]["text"], said
        assert tries[1]["measurement_id"] in said[reproduced]["text"], said
        assert not page.errors, page.errors
    finally:
        page.quit()
