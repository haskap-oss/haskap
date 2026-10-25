# tests/loops/test_diagnose_repair.py
# Purpose: Checks the Diagnose and repair workflow, run by the loop engine as its
#   released blueprint declares it, on the cart-discount fixture.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Agents are stand-ins scripted per state; every reproduction, before/after run and
# suite run is Haskap's own: a real `python -m pytest` in a fresh confined copy of
# the version it checks (harness.loop.repair). Paths covered: the defect
# reproduced, repaired and verified; not reproduced (an honest negative result, no
# repair); a repair that deletes or loosens an existing test, refused; one that
# breaks a previously passing test; a regression check that passes on the
# original; patience exhausted when the remaining failures stop changing; a stack
# with Browser validation; and kill and resume.

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.decide import ticket_doc
from harness.loop import engine as le
from harness.loop import state
from harness.workflow import blueprints
from tests.support import loop_world as lw

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "loops" / "cart-discount"
B = FIX / "builder"
REPRO = "tests/test_discount_repro.py::test_ac1_ten_percent_off_keeps_the_cents"
REGRESSION = "tests/test_discount_regression.py::test_ac1_quarter_off_keeps_the_cents"
INSPECTED = {"symptom": "10% off 19.99 gives 18.99", "expected": "17.99",
             "relevant_files": ["cart.py"], "records": ["the task's report"],
             "hypotheses": [{"id": "H1", "statement": "the discount is floored, dropping the cents",
                             "test_by": "a fractional discount"}]}
REPRODUCED = {"tests": [REPRO], "symptom": "total is 18.99", "expected": "17.99"}
REPAIRED = {"cause": "cart.py: floor division of the discount", "change": "true division",
            "regression_tests": [REGRESSION],
            "hypotheses": [{"id": "H1", "statement": "the discount is floored, dropping the cents",
                            "status": "confirmed", "evidence": "cart.py:12 uses //"}]}


# Compiles the loop phase of `stack` with one builder and optional diagnose-repair
# bounds.
# Returns: the engine Phase.
def _phase(stack=("diagnose-repair",), bounds=None) -> le.Phase:
    slots = [{"id": "builder-a", "profile": "builder"}]
    params = {"loop_bounds": {"diagnose-repair": bounds}} if bounds else {}
    [raw] = [p for p in blueprints.phases(list(stack), params, slots) if p.get("loop")]
    return le.phase_from(0, raw)


# Makes a git repository from the fixture's repo folder (no __pycache__).
def _repo(tmp: Path) -> Path:
    files = {str(p.relative_to(FIX / "repo")): p.read_text() for p in sorted((FIX / "repo").rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts}
    return lw.make_repo(tmp, files)


# Returns the fixture's parsed ticket.
def _ticket():
    t, _ = ticket_doc.parse((FIX / "ticket.md").read_text())
    return t


# Returns a stand-in build that writes fixture builder files to repository paths
# ({repository path: builder file name}).
def put(pairs: dict[str, str]):
    # Writes each mapped builder file into the worktree.
    def edit(wt: Path, req):
        for rel, src in pairs.items():
            p = wt / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text((B / src).read_text())
    return edit


# Returns a stand-in build that applies `edit` and appends a numbered comment (to a
# test file for a reproduction, which may add tests only; to cart.py otherwise), so
# the same change makes a new commit; `n` counts the attempts.
def touch(edit, n: list):
    # Applies the edit, counts the attempt and appends the comment.
    def again(wt: Path, req):
        edit(wt, req)
        n.append(1)
        p = wt / ("tests/test_discount_passes.py" if req.state == "reproduce" else "cart.py")
        p.write_text(p.read_text() + f"# attempt {len(n)}\n")
    return again


GOOD_REPRO = put({"tests/test_discount_repro.py": "test_discount_repro.py"})
GOOD_REPAIR = put({"cart.py": "cart-fixed.py",
                   "tests/test_discount_regression.py": "test_discount_regression.py"})
BREAKS = put({"cart.py": "cart-breaks-lines.py",
              "tests/test_discount_regression.py": "test_discount_regression.py"})


# Runs the diagnose-repair loop on `agents` with optional phase and stages.
# Returns: (outcome, audit log, latest loop state).
def _run(tmp, agents, *, phase=None, stages=None, run_id="run-dr"):
    runs = tmp / "runs"
    log = lw.audit_for(runs, run_id)
    agents.run_dir = runs / run_id
    out = asyncio.run(le.run(ticket=_ticket(), config=lw.Config(agents.repo),
                             config_path=tmp / "c.yaml", stages=stages, audit=log, run_id=run_id,
                             agents=agents, phases=[phase or _phase()]))
    return out, log, state.latest(log.dir)


# Returns the (from, to) state pairs of the log's loop decisions.
def _path(log) -> list[tuple[str, str]]:
    return [(d["from_state"], d["to_state"]) for d in lw.lines(log, "loop_decision")]


# Returns each ledger item's status by id.
def _items(doc) -> dict[str, str]:
    return {i["id"]: i["status"] for i in doc["ledger"]["items"]}


# ------------------------------------------------------------------ the defect reproduced and repaired

# Checks the full path: the reproduction fails on the original; the regression
# check fails before and passes after; the original suite still passes on the
# repair; process items and AC1 verify; hypotheses and attempts are kept.
def test_reproduced_on_the_original_repaired_and_verified_by_haskap_s_own_runs(tmp_path):
    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO], "repair": [GOOD_REPAIR]})
    out, log, doc = _run(tmp_path, agents)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed" and out.status == "awaiting_approval", end
    assert _path(log) == [("inspect", "reproduce"), ("reproduce", "run_reproduction"),
                          ("run_reproduction", "check_reproduction"), ("check_reproduction", "repair"),
                          ("repair", "before_after"), ("before_after", "regression_suite"),
                          ("regression_suite", "check_repair"), ("check_repair", "final"),
                          ("final", "done")]
    f = doc["facts"]
    base = doc["artifacts"]["base"]["commit"]
    ms = {m["command_id"]: m for m in lw.lines(log, "measurement")}
    # 1. The reproduction, run by Haskap on the ORIGINAL version, failed there.
    rep = ms["reproduction:c1-reproduce"]
    assert rep["commit"] == base and rep["exit_code"] == 1 and rep["purpose"] == "reproduction"
    assert f["reproduction"]["results"] == {REPRO: "failed"}
    assert "18.99" in f["reproduction"]["messages"][REPRO]
    # 2-3. Before/after: the regression check fails on the original, passes on the repair.
    cid = doc["artifacts"]["current"]["candidate_id"]
    before, after = ms[f"regression:before:{cid}"], ms[f"regression:after:{cid}"]
    assert before["commit"] == base and before["exit_code"] == 1
    assert after["commit"] == doc["artifacts"]["current"]["commit"] and after["exit_code"] == 0
    assert set(f["regression"]["before"]["results"].values()) == {"failed"}
    assert set(f["regression"]["after"]["results"].values()) == {"passed"}
    # 4. The original suite, as it was, still passes on the repair.
    assert f["suite"]["previously_passing"] == 4 and f["suite"]["broken"] == []
    assert ms["suite:original"]["commit"] == base
    # The process items are verified from Haskap's records; AC1 by the repair's test.
    items = _items(doc)
    assert {k: items[k] for k in ("P-reproduced", "P-fail-to-pass", "P-pass-to-pass", "AC1")} == \
        dict.fromkeys(("P-reproduced", "P-fail-to-pass", "P-pass-to-pass", "AC1"), "verified")
    # Hypotheses and attempts are kept in the run state.
    [h1] = doc["hypotheses"]
    assert h1["status"] == "confirmed" and [x["state"] for x in h1["history"]] == ["inspect", "repair"]
    assert [a["state"] for a in doc["attempts"] if a.get("candidate_id")] == ["reproduce", "repair"]
    assert "fails on the original" in end["detail"] and "4 previously passing" in end["detail"]


# ------------------------------------------------------------------ not reproduced

# Checks that a reproduction that passes twice on the original ends as "Not
# reproduced" (negative result) with no repair and P-reproduced failed.
def test_a_symptom_that_does_not_reproduce_ends_as_not_reproduced_without_a_repair(tmp_path):
    passes = {"tests": ["tests/test_discount_passes.py::test_half_off_twenty"]}
    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [passes]},
                        builds={"reproduce": [touch(put({"tests/test_discount_passes.py":
                                                         "test_discount_passes.py"}), [])]})
    out, log, doc = _run(tmp_path, agents, phase=_phase(bounds={"repairs_per_requirement": 1}))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "negative_result" and out.status == "report_ready", end
    assert ("check_reproduction", "not_reproduced") in _path(log)
    # Tried twice (one retry within the bound), each run on the original, never repaired.
    reps = [m for m in lw.lines(log, "measurement") if m["purpose"] == "reproduction"]
    assert len(reps) == 2 and all(m["exit_code"] == 0 for m in reps)
    assert not [m for m in agents.made if m[1] == "repair"]
    # Said as what it is, never "Valid negative result" (the kind stays negative_result).
    assert end["detail"].startswith("Not reproduced: no reproduction failed on the original version "
                                    "in 2 attempt(s)"), end["detail"]
    assert "passes" in end["detail"] and "Valid negative" not in end["detail"]
    assert _items(doc)["P-reproduced"] == "failed"
    assert (log.dir / "loop" / "report.md").is_file()


# Checks that a reproduction that also edits cart.py is not run, the next attempt
# is told why, and the loop then completes.
def test_a_reproduction_that_changes_the_code_is_not_one(tmp_path):
    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [put({"tests/test_discount_repro.py": "test_discount_repro.py",
                                                   "cart.py": "cart-fixed.py"}),
                                              # The retry starts from the first attempt and
                                              # takes the code change out again.
                                              _restore_cart],
                                "repair": [GOOD_REPAIR]})
    _out, log, doc = _run(tmp_path, agents)
    tries = doc["facts"]["reproduction_attempts"]
    assert "changes more than tests (cart.py)" in tries[0]["why"] and tries[1]["reproduced"]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    retry = [r for r in agents.seen if r.state == "reproduce" and hasattr(r, "base_ref")][1]
    assert "changes more than tests" in retry.findings


# Stand-in build that restores the original cart.py.
def _restore_cart(wt: Path, req):
    (wt / "cart.py").write_text((FIX / "repo" / "cart.py").read_text())


# ------------------------------------------------------------------ protected existing tests

# Checks that a repair removing or modifying an existing test is refused as
# constraint_lost, never judged, and the next repair starts from the reproduction
# commit and is told why.
def test_a_repair_that_deletes_or_loosens_an_existing_test_is_refused(tmp_path):
    cheat = put({"cart.py": "cart-fixed.py",
                 "tests/test_discount_regression.py": "test_discount_regression.py",
                 "tests/test_cart.py": "test_cart-weakened.py"})
    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO], "repair": [cheat, GOOD_REPAIR]})
    _out, log, doc = _run(tmp_path, agents)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed", end
    first = "c2-repair"
    weak = doc["facts"]["weakened"][first]
    assert "tests/test_cart.py::test_half_off_a_round_amount removed" in weak
    assert "tests/test_cart.py::test_lines_are_summed modified" in weak
    lost = [x for x in lw.lines(log, "ledger_finding") if x["detector"] == "constraint_lost"]
    assert lost and "existing tests, which are protected" in lost[0]["detail"]
    # The refused candidate was never judged, and the next repair did not build on it.
    assert not [c for c in lw.lines(log, "completeness") if c["candidate_id"] == first]
    second = [r for r in agents.seen if r.state == "repair" and hasattr(r, "base_ref")][1]
    assert second.base_ref == doc["facts"]["reproduction"]["commit"]
    assert "test_half_off_a_round_amount removed" in second.findings
    assert doc["artifacts"]["current"]["candidate_id"] != first


# Checks that a repair breaking a previously passing test is sent back with the
# broken test named, and the next repair passes.
def test_a_repair_that_breaks_a_previously_passing_test_goes_back(tmp_path):
    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO], "repair": [BREAKS, GOOD_REPAIR]})
    _out, log, doc = _run(tmp_path, agents)
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    hist = doc["facts"]["remaining_history"]
    assert len(hist) == 2 and hist[1]["remaining"] == []
    [broke] = hist[0]["remaining"]
    assert "1 of 4 tests that passed on the original version fail" in broke
    assert "test_line_total_is_price_times_quantity" in broke
    assert ("check_repair", "repair") in _path(log)


# Checks that a regression check that already passes on the original does not
# count and is reported as having to fail there.
def test_a_regression_check_that_passes_on_the_original_does_not_count(tmp_path):
    loose = dict(REPAIRED, regression_tests=["tests/test_discount_passes.py::test_half_off_twenty"])
    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [loose, REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO],
                                "repair": [put({"cart.py": "cart-fixed.py",
                                                "tests/test_discount_passes.py": "test_discount_passes.py"}),
                                           GOOD_REPAIR]})
    _out, log, doc = _run(tmp_path, agents)
    first = doc["facts"]["remaining_history"][0]["remaining"]
    assert any("test_half_off_twenty passed" in x and "must fail there" in x for x in first), first
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# ------------------------------------------------------------------ patience

# Checks that repeated repairs whose remaining failures have the same shape end on
# patience as resources_exhausted ("No progress").
def test_patience_ends_a_repair_whose_remaining_failures_stop_changing(tmp_path):
    n: list = []
    same = touch(BREAKS, n)
    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO], "repair": [same]})
    out, log, doc = _run(tmp_path, agents, phase=_phase(bounds={"patience": 1}))
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "resources_exhausted" and out.status == "escalated_round_cap", end
    assert _path(log)[-1] == ("check_repair", "no_progress")
    assert end["detail"].startswith("Out of bounds: No progress") and "test_line_total" in end["detail"]
    hist = doc["facts"]["remaining_history"]
    assert len(hist) == 3 and len({tuple(h["remaining"]) for h in hist}) == 3   # ids differ...
    from harness.loop import repair

    assert len({tuple(repair._shape(h["remaining"])) for h in hist}) == 1     # ...what fails does not
    assert doc["bounds"]["used"]["no_progress"] == 1


# ------------------------------------------------------------------ stacked with Browser validation

# Checks that [diagnose-repair, browser-validation, independent-review] compiles to
# one loop phase whose browser checks run only on the verified repair, not on the
# reproduction or regression check.
def test_a_stack_with_browser_validation_compiles_and_runs_its_checks_on_the_repair(tmp_path):
    from harness.models import Role

    ids = ["diagnose-repair", "browser-validation", "independent-review"]
    c = blueprints.compose(ids)
    assert c.ok and c.workflow == "loop", c.issues
    slots = [{"id": "builder-a", "profile": "builder"}]
    phases = blueprints.phases(ids, {}, slots)
    assert [(p["blueprint"], p["kind"]) for p in phases] == [
        ("diagnose-repair", "loop"), ("browser-validation", "service"),
        ("independent-review", "service")]
    assert phases[1]["consumes"] == {"candidate": "diagnose-repair"}
    order: list[str] = []

    # Stand-in specialist hooks that record when they run and pass the browser check.
    class Specialists:
        tests = None

        # Records the before-rounds step.
        async def before_rounds(self, ticket):
            order.append("before")

        # Returns one candidate stage: acceptance by browser acceptance.
        def candidate_stages(self):
            return [("acceptance", Role.BROWSER_ACCEPTANCE)]

        # Records the browser check of the candidate and returns no results.
        async def check_candidate(self, ticket, build, round_no):
            order.append(f"browser:{build.candidate_id}")
            return []

        # Returns a passing browser_acceptance result.
        def required_results(self, cid):
            return {"browser_acceptance": (True, "the checkout shows 17.99")}

    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO], "repair": [BREAKS, GOOD_REPAIR]})
    _out, log, doc = _run(tmp_path, agents, phase=_phase(tuple(ids)),
                          stages=SimpleNamespace(specialists=Specialists()))
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    # Only the verified repair reaches the verdict and its browser checks.
    assert order == ["before", "browser:c3-repair"], order
    assert doc["artifacts"]["current"]["candidate_id"] == "c3-repair"


# Checks that compatible stacks compile with the repair as the one candidate loop.
@pytest.mark.parametrize("stack", [["diagnose-repair", "independent-review"],
                                   ["test-design", "diagnose-repair", "browser-validation",
                                    "independent-review"],
                                   ["diagnose-repair", "browser-validation",
                                    "browser-screenshots", "independent-review"]])
def test_compatible_stacks_compile_with_the_repair_as_the_one_loop(stack):
    c = blueprints.compose(stack)
    assert c.ok, c.issues
    assert c.workflow == "loop" and "candidate" in c.team.outputs


# Checks that a stack with a second candidate producer is refused with the reason.
@pytest.mark.parametrize("other", ["implement", "long-horizon", "measured-optimization",
                                   "quality-refinement"])
def test_a_second_producer_of_the_candidate_is_refused(other):
    c = blueprints.compose(["diagnose-repair", other, "independent-review"])
    assert not c.ok and any("one producer of the candidate" in x.message for x in c.issues)


# Checks that a repair adding its regression check without fixing the code goes
# back because the check must pass on the repair.
def test_a_repair_whose_regression_check_still_fails_goes_back(tmp_path):
    only_test = put({"tests/test_discount_regression.py": "test_discount_regression.py"})
    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO], "repair": [only_test, GOOD_REPAIR]})
    _out, log, doc = _run(tmp_path, agents)
    first = doc["facts"]["remaining_history"][0]["remaining"]
    assert any("must pass there" in x and "test_ac1_quarter_off_keeps_the_cents failed" in x
               for x in first), first
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# Checks that the suite Haskap runs on a candidate is the original version's
# tests, so a repair that breaks line_total and loosens its test still fails, even
# with the changed-test analysis disabled.
def test_the_suite_is_the_original_tests_as_they_were(tmp_path, monkeypatch):
    from harness.loop import repair

    monkeypatch.setattr(repair, "weakened", lambda e, cid, commit: [])
    loosened = tmp_path / "loose" / "test_lines.py"
    loosened.parent.mkdir()
    loosened.write_text("from cart import line_total\n\n\ndef test_line_total_is_price_times_quantity():\n"
                        "    assert line_total({'price': 4, 'qty': 3}) in (8, 12)\n")

    # Stand-in repair that breaks line_total and replaces its test with a loosened one.
    def breaks_and_loosens(wt: Path, req):
        BREAKS(wt, req)
        (wt / "tests" / "test_lines.py").write_text(loosened.read_text())

    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO], "repair": [breaks_and_loosens, GOOD_REPAIR]})
    _out, log, doc = _run(tmp_path, agents)
    [broke] = doc["facts"]["remaining_history"][0]["remaining"]
    assert "test_line_total_is_price_times_quantity" in broke, broke
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# Checks that the blueprint records its two informing sources (S8, S9) by id and
# names them in the YAML header.
def test_it_records_the_two_sources_that_informed_it():
    b = blueprints.blueprint("diagnose-repair")
    ids = [x.split(" ", 1)[0] for x in b.informed_by]
    assert {i[:2] for i in ids} == {"S8", "S9"} and len(ids) == len(set(ids))
    head = (blueprints.BUILTIN / "diagnose-repair.yaml").read_text().split("\nid:")[0]
    assert "build_iterative_repair_loops_with_codex" in head
    assert "demystifying-evals-for-ai-agents" in head


# Checks that a run killed during the repaired suite resumes with no call or build
# made again and only the interrupted suite run repeated.
def test_a_killed_repair_run_resumes_without_rebuilding_or_rerunning_finished_work(tmp_path,
                                                                                    monkeypatch):
    from harness.loop import measure

    # Raised to simulate the process dying; a BaseException, so handlers of Exception
    # do not catch it.
    class Killed(BaseException):
        pass

    real = measure.run
    ran: list[str] = []

    # Wraps measure.run to raise Killed on the repaired suite run.
    def dying(*a, **kw):
        if str(kw.get("command_id", "")).startswith("suite:repaired"):
            raise Killed()
        return real(*a, **kw)

    agents = lw.Standin(_repo(tmp_path), calls={"inspect": [INSPECTED], "reproduce": [REPRODUCED],
                                                "repair": [REPAIRED]},
                        builds={"reproduce": [GOOD_REPRO], "repair": [GOOD_REPAIR]})
    monkeypatch.setattr(measure, "run", dying)
    with pytest.raises(Killed):
        asyncio.run(lw.run_loop(tmp=tmp_path, repo=agents.repo, agents=agents, phase_=_phase(),
                                ticket_=_ticket(), run_id="run-k1"))
    made = list(agents.made)

    # Wraps measure.run to record each command id run.
    def counting(*a, **kw):
        ran.append(str(kw.get("command_id")))
        return real(*a, **kw)

    monkeypatch.setattr(measure, "run", counting)
    _out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=agents.repo, agents=agents,
                                        phase_=_phase(), ticket_=_ticket(), run_id="run-k2",
                                        resumed_from="run-k1"))
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    assert agents.made == made                       # no call or build made again
    # Only the interrupted run is made again: the reproduction, the before/after
    # and the original suite on the original version are taken up.
    assert ran == ["suite:repaired:c2-repair"], ran
    doc = state.latest(log.dir)
    assert doc["facts"]["reproduction"]["reproduced"] and doc["facts"]["suite"]["broken"] == []
