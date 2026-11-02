# tests/subscriptions/test_request_estimate.py
# Purpose: Checks a run's model-request figures, kept apart: the expected use, the
#   initial allowance derived from it, and the worst case, held as behaviour across
#   every catalogue workflow, loop lengths, early exits, retries, compositions and
#   resumes (harness.workflow.estimate, harness.subscription.request_budget).
# Used by: pytest (scripts/run_tests.py collects it).
# Synthetic definitions and records only.

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from harness.subscription import request_budget, request_limit
from harness.workflow import blueprints, estimate

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"
LOOPS = sorted(b for b, x in blueprints.blueprints().items() if x.loop is not None)
STACKS = [
    ["prepare", "implement", "independent-review"],
    ["test-design", "implement", "browser-validation", "independent-review"],
    ["prepare-delegated"],
    ["prepare", "long-horizon", "independent-review"],
    ["test-design", "long-horizon", "independent-review"],
    ["prepare", "long-horizon", "quality-refinement", "browser-validation", "independent-review"],
    ["measured-optimization", "quality-refinement", "independent-review"],
    ["evidence-research", "long-horizon", "independent-review"],
    ["computational-research", "illustrate"],
    ["computational-research", "illustrate", "author-paper"],
]
# Every blueprint on its own, as well (one a stack cannot hold alone is
# left out by ``_workflows``).
SINGLE = [[b] for b in sorted(blueprints.blueprints()) if b not in LOOPS]
# Each loop alone and with the review (the catalogue refuses some of these).
EACH_LOOP = [*([b, "independent-review"] for b in LOOPS), *([b] for b in LOOPS)]


# Autouse fixture: clears the request settings variable and resets the request limit
# before and after each test.
@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from harness.runtime import request_settings

    monkeypatch.delenv(request_settings.ENV, raising=False)
    request_limit.reset()
    yield
    request_limit.reset()


# Returns the shipped pipeline config.
def _cfg():
    from harness.config import load_config

    return load_config(CONFIG)


# Returns version 4 workflow parameters for the blueprint stack which, with more
# applied.
# Errors: Through v4.build_parameters when the catalogue refuses the stack.
def _params(which, **more) -> dict:
    from harness.workflow import v4

    p = v4.build_parameters(_cfg(), list(which))
    p.update(more)
    return p


# Returns every single blueprint and each loop alone and with the review that the
# catalogue accepts, plus the named STACKS, which must all be accepted.
# Returns: A list of (name, parameters).
def _workflows() -> list[tuple[str, dict]]:
    out = []
    for which in [*SINGLE, *EACH_LOOP]:
        try:
            out.append(("+".join(which), _params(which)))
        except Exception:  # noqa: BLE001,S112 - a stack this catalogue refuses is not a workflow
            continue
    # The named stacks are workflows of this catalogue: one it refused fails
    # here instead of dropping out of the estimate's coverage.
    return out + [("+".join(which), _params(which)) for which in STACKS]


WORKFLOWS = _workflows()


# Returns the loop blueprints in the parameters' stack.
def _loops_of(params) -> list[str]:
    return [x for x in params.get("stack") or [] if x in LOOPS]


# Returns a copy of the recorded calibration with some counts replaced.
def _cal(**over) -> dict:
    cal = json.loads(json.dumps(estimate.RECORDED))
    for k, v in over.items():
        if isinstance(v, dict):
            cal[k] = {**cal[k], **v}
        else:
            cal[k] = v
    return cal


# Returns loop_bounds giving every loop in params n iterations.
def _loop_bounds(params, n: int) -> dict:
    return {b: {"iterations": n} for b in _loops_of(params)}


# Checks that the workflows under test include build, investigate and loop kinds and
# every loop blueprint.
def test_the_workflows_under_test_cover_every_kind():
    kinds = {}
    from harness.workflow import stack

    for _name, p in WORKFLOWS:
        kinds.setdefault(stack.workflow_team(p).workflow, []).append(p)
    assert {"build", "investigate", "loop"} <= set(kinds), kinds.keys()
    assert {b for _n, p in WORKFLOWS for b in _loops_of(p)} == set(LOOPS)


# Checks that every agent-calling loop state is in LOOP_CALLS, and that a loop missing
# from it makes the run use the fallback with no figure invented.
def test_every_loop_state_that_calls_an_agent_is_counted_and_an_uncounted_one_falls_back(
        monkeypatch):
    for bid in LOOPS:
        spec = blueprints.blueprints()[bid].loop
        calls = {s for s, x in spec.states.items() if x.agent}
        assert {row[0] for row in estimate.LOOP_CALLS[bid]} == calls, bid
    # A loop the model cannot list: no figure is made up, the fallback applies.
    monkeypatch.delitem(estimate.LOOP_CALLS, "long-horizon")
    d = {"version": 4, "parameters": _params(["long-horizon", "independent-review"])}
    info = request_budget.for_new_run(d, _cfg())
    assert info["fallback"] and info["expected"] is None and info["worst_case"] is None


# Checks for each workflow, loop length and round count that every part's low, calls and
# high are ordered and that expected use is positive and at most the worst case.
@pytest.mark.parametrize("name,params", WORKFLOWS, ids=[n for n, _ in WORKFLOWS])
def test_expected_lies_between_the_fewest_and_the_worst_case_at_every_loop_length(name, params):
    cfg = _cfg()
    lengths = range(1, 9) if _loops_of(params) else [None]
    rounds = range(1, 5) if params.get("max_rounds") else [None]
    for n in lengths:
        for r in rounds:
            p = dict(params)
            if n is not None:
                p["loop_bounds"] = _loop_bounds(params, n)
            if r is not None:
                p["max_rounds"] = r
            parts = estimate.call_model(p)
            assert parts, name
            for x in parts:
                assert 0 <= x["low"] <= x["calls"] + 1e-9 <= x["high"] + 1e-9, (name, n, r, x)
            exp = estimate.expected_requests(p)["requests"]
            worst = estimate.worst_case(p, cfg)
            assert worst is not None and 0 < exp <= worst, (name, n, r, exp, worst)


# Checks that longer loop bounds never lower the figures, that shared checks do not grow
# with them, and that expected use grows less than if every iteration went on.
@pytest.mark.parametrize("name,params", [w for w in WORKFLOWS if _loops_of(w[1])],
                         ids=[n for n, p in WORKFLOWS if _loops_of(p)])
def test_maximum_iterations_are_not_expected_iterations(name, params):
    # Longer bounds never lower the figures, the worst case grows with the
    # bound, and the expected use levels off: the likely iterations, not the
    # bound, unless every recorded iteration went on.
    cfg = _cfg()
    prev = (0, 0)
    for n in range(1, 9):
        p = {**params, "loop_bounds": _loop_bounds(params, n)}
        exp = estimate.expected_requests(p)["requests"]
        worst = estimate.worst_case(p, cfg)
        assert exp >= prev[0] and worst >= prev[1], (name, n, exp, worst, prev)
        prev = (exp, worst)
    # A loop stack reviews its final candidate, not every iteration: the
    # shared checks' expected share does not grow with the loops' bounds.
    shared = [sum(p["requests"] for p in estimate.expected_requests(
        {**params, "loop_bounds": _loop_bounds(params, n)})["parts"] if p["type"] == "shared")
        for n in (2, 8)]
    assert shared[0] == shared[1], (name, shared)
    one = estimate.expected_requests({**params, "loop_bounds": _loop_bounds(params, 1)})
    eight = estimate.expected_requests({**params, "loop_bounds": _loop_bounds(params, 8)})
    always = _cal(loops={b: (10_000, 0) for b in LOOPS}, completion=(10_000, 10_000))
    certain = estimate.expected_requests({**params, "loop_bounds": _loop_bounds(params, 8)},
                                         cal=always)
    per_iteration = any(row[1] == "each" and row[3] for b in _loops_of(params)
                        for row in estimate.LOOP_CALLS[b])
    assert eight["requests"] <= certain["requests"], name
    if per_iteration:
        assert eight["requests"] - one["requests"] < certain["requests"] - one["requests"], name


# Checks estimate.iterations: 1 at likelihood 0, the bound at 1, monotone between, and
# what is left after iteration k never above a fresh start or the bound.
def test_likely_iterations_follow_the_likelihood_of_going_on():
    for bound in range(1, 12):
        assert estimate.iterations(0.0, bound) == 1
        assert estimate.iterations(1.0, bound) == pytest.approx(bound)
        last = 0.0
        for p in [i / 20 for i in range(21)]:
            it = estimate.iterations(p, bound)
            assert last - 1e-12 <= it <= bound and it >= 1
            last = it
            # Given the loop reached iteration k, what is left never exceeds
            # a fresh start's and never exceeds the bound.
            for k in range(bound + 1):
                total = estimate.iterations(p, bound, k)
                assert max(k, 1) <= total <= bound + 1e-9
                assert total - max(k, 1) <= estimate.iterations(p, bound) + 1e-9


# Checks that expected use rises with the recorded likelihood of loops and branches, and
# that an early exit costs less than going on but no less than the mandatory work.
@pytest.mark.parametrize("name,params", [w for w in WORKFLOWS if _loops_of(w[1])],
                         ids=[n for n, p in WORKFLOWS if _loops_of(p)])
def test_expected_is_monotone_in_loop_and_branch_likelihood_and_early_exits_lower_it(
        name, params):
    params = {**params, "loop_bounds": _loop_bounds(params, 6)}
    loops = _loops_of(params)
    last = first = -1
    for went in (0, 1, 3, 10, 30, 100):
        # More recorded iterations that went on: a loop is likelier to go on.
        got = estimate.expected_requests(
            params, cal=_cal(loops={b: (went, 5) for b in loops}))["requests"]
        assert got >= last, (name, went, got, last)
        first, last = (got if first < 0 else first), got
    per_iteration = any(row[1] == "each" and row[3] for b in loops
                        for row in estimate.LOOP_CALLS[b])
    assert last > first or not per_iteration, (name, first, last)
    branches = sorted({row[4] for b in loops for row in estimate.LOOP_CALLS[b] if row[4]}
                      | {"documentation", "dependency_check", "test_correction"})
    for br in branches:
        rare = estimate.expected_requests(params, cal=_cal(branches={br: (0, 50)}))["requests"]
        often = estimate.expected_requests(params, cal=_cal(branches={br: (50, 50)}))["requests"]
        assert rare <= often, (name, br)
    # An early exit (every recorded loop stopped after its first iteration)
    # costs less than a run that went on, and no less than its mandatory work.
    early = estimate.expected_requests(params, cal=_cal(loops={b: (0, 100) for b in loops}))
    mandatory = sum(p["requests"] for p in early["parts"] if p["type"] == "mandatory")
    assert mandatory <= early["requests"] <= last


# Checks that a composed stack counts shared checks and research once and that a loop
# handed a candidate builds no first one of its own.
@pytest.mark.parametrize("composed,a,b", [
    (["prepare", "long-horizon", "quality-refinement", "browser-validation", "independent-review"],
     ["prepare", "long-horizon", "browser-validation", "independent-review"],
     ["quality-refinement", "browser-validation", "independent-review"]),
    (["measured-optimization", "quality-refinement", "independent-review"],
     ["measured-optimization", "independent-review"],
     ["quality-refinement", "independent-review"]),
    (["prepare", "long-horizon", "independent-review"],
     ["prepare-delegated"], ["long-horizon", "independent-review"]),
    (["evidence-research", "long-horizon", "independent-review"],
     ["evidence-research"], ["long-horizon", "independent-review"]),
])
def test_a_composition_counts_shared_work_once(composed, a, b):
    c, pa, pb = _params(composed), _params(a), _params(b)
    for n in (1, 3, 6):
        c, pa, pb = ({**p, "loop_bounds": _loop_bounds(p, n)} for p in (c, pa, pb))
        ec, ea, eb = (estimate.expected_requests(p) for p in (c, pa, pb))

        # Returns, per role, the requests of the parts a composed run runs once (shared
        # checks, research and preparation).
        def once(e):
            # What each part would run on its own that the composed run runs
            # once: the shared checks of a verdict, research and preparation.
            got: dict = {}
            for p in e["parts"]:
                if p["type"] == "shared" or p["part"].startswith("research and preparation"):
                    got[p["role"]] = got.get(p["role"], 0) + p["requests"]
            return got

        oa, ob = once(ea), once(eb)
        both = sum(min(oa[r], ob[r]) for r in oa.keys() & ob.keys())
        assert ec["requests"] <= ea["requests"] + eb["requests"] - both + 1, (n, ec, ea, eb)
        parts = estimate.call_model(c)
        for role in estimate.SHARED:
            assert sum(1 for p in parts if p["role"] == role and p["type"] == "shared") <= 1
        assert sum(1 for p in parts if p["part"].startswith("research and preparation")) <= 1
        # A loop handed a candidate does not build its own first one.
        if "quality-refinement" in composed and composed[0] != "quality-refinement":
            assert not [p for p in parts if p["blueprint"] == "quality-refinement"
                        and p["part"].endswith(": produce")]


# Writes a synthetic lineage of length runs of params, each finishing per_run iterations
# of loop (a milestone plan first), with its records and an empty request ledger.
# Returns: The last run's folder.
def _lineage(root: Path, length: int, params: dict, loop: str, per_run: int) -> Path:
    runs = root / "runs"
    prev, k, last = "", 0, None
    for i in range(length):
        d = runs / f"run-{i}"
        d.mkdir(parents=True)
        rows = [{"event": "run_start", "run_id": d.name, **({"resumed_from": prev} if prev else {})}]
        if i == 0:
            rows.append({"event": "role_ended", "role": "builder", "outcome": "ok", "round": None})
        for _ in range(per_run):
            k += 1
            rows += [{"event": "loop_decision", "blueprint": loop, "iteration": k},
                     {"event": "role_ended", "role": "builder", "outcome": "ok", "round": k}]
        (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        (d / "workflow.json").write_text(json.dumps({"version": 4, "parameters": params}))
        # Its request ledger, as every run keeps one (a run with none is unknown).
        (d / "request_ledger.jsonl").write_text(json.dumps({"op": "limit", "limit": None}) + "\n")
        prev, last = d.name, d
    return last


# Checks that a resume expects no more than a fresh start, less the further the lineage
# got, and is allowed only what is left of the task's authorization.
@pytest.mark.parametrize("length", [1, 2, 3, 5])
@pytest.mark.parametrize("per_run", [0, 1, 2])
def test_a_resume_expects_only_what_is_left_whatever_the_lineage_length(
        tmp_path, length, per_run):
    params = _params(["long-horizon", "independent-review"])
    d = {"version": 4, "parameters": params}
    cfg = _cfg().model_copy(update={"runs_root": tmp_path / "runs"})
    fresh = request_budget.for_new_run(d, cfg)
    last = _lineage(tmp_path, length, params, "long-horizon", per_run)
    # The lineage used up to 10 of the task's authorization in its first run.
    request_limit.attach(tmp_path / "runs/run-0")
    request_limit.configure(limit=fresh["limit"], run_dir=tmp_path / "runs/run-0")
    g, _ = request_limit.reserve(min(10, fresh["limit"]))
    request_limit.settle(g, min(10, fresh["limit"]))
    request_limit.reset()
    plan = {"rest_open": True, "items": [], "estimate": {"requests_high": None}}
    got = request_budget.for_resume(plan, last, d, cfg)
    # Only what is left: never more than a fresh start, less the further it got.
    assert got["expected"] <= fresh["expected"], (got, fresh)
    assert got["worst_case"] <= fresh["worst_case"]
    if length * per_run:
        shorter = _lineage(tmp_path / "s", max(1, length - 1), params, "long-horizon", per_run)
        before = request_budget.for_resume(plan, shorter, d, cfg)
        assert got["expected"] <= before["expected"] or length == 1
    # The allowance is what is left of the task's, never a fresh one.
    assert got["limit"] == fresh["limit"] - min(10, fresh["limit"]) and got["kind"] == "rest"
    assert f"about {got['expected']} expected for the rest" in request_budget.line(got)


# Checks that a completed loop leaves nothing of it expected, the later loop counts in
# full, and a loop that ended without completing leaves nothing after it.
def test_an_ended_loop_leaves_nothing_of_it_to_expect(tmp_path):
    params = _params(["prepare", "long-horizon", "quality-refinement", "browser-validation",
                      "independent-review"])
    total = estimate.expected_requests(params)
    lh = sum(p["requests"] for p in total["parts"] if p["blueprint"] == "long-horizon")
    prog = {"calls": {"rnd_compare": 1, "builder": 4},
            "calls_in": {None: {"rnd_compare": 1, "builder": 1}, "long-horizon": {"builder": 3}},
            "iterations": {"long-horizon": 3}, "ended": {"long-horizon": "completed"}, "rounds": 3}
    rest = estimate.expected_requests(params, progress=prog)
    assert not [p for p in rest["parts"] if p["blueprint"] == "long-horizon" and p["calls"]]
    qr = lambda e: sum(p["requests"] for p in e["parts"]
                       if p["blueprint"] == "quality-refinement")
    # The later loop now runs for certain: its share is no longer discounted;
    # nothing else is added, and the finished loop is gone.
    assert qr(rest) >= qr(total)
    assert rest["requests"] <= total["requests"] - lh + (qr(rest) - qr(total)) + 1
    # One that ended without completing: nothing after it runs.
    stopped = estimate.expected_requests(
        params, progress={**prog, "ended": {"long-horizon": "resources_exhausted"}})
    assert qr(stopped) == 0


# Checks for each margin and ceiling that the allowance is the expected use plus the
# margin in tens, between the floor and the ceiling, and that unlisted definitions get
# the fallback.
@pytest.mark.parametrize("margin,ceiling", [(0, 500), (50, 500), (50, 60), (100, 120), (25, 30)])
def test_the_allowance_derives_from_expected_within_the_floor_and_the_ceiling(
        monkeypatch, margin, ceiling):
    from harness.runtime import request_settings

    monkeypatch.setenv(request_settings.ENV, json.dumps({"margin_pct": margin,
                                                         "ceiling": ceiling}))
    floor = request_settings.MINIMUM
    cfg = _cfg()
    for name, p in WORKFLOWS:
        info = request_budget.for_new_run({"version": 4, "parameters": p}, cfg)
        e, w, n = info["expected"], info["worst_case"], info["limit"]
        derived = max(floor, math.ceil(e * (100 + margin) / 1000) * 10)
        assert n == min(derived, ceiling), (name, info)
        assert min(floor, ceiling) <= n <= ceiling and e <= w, (name, info)
        # From the expected use, not the worst case.
        assert info["derived"] == derived and (derived > ceiling) == ("held to" in info["basis"])
    for d in (None, {"version": 2}, {"version": 4, "parameters": None}):
        info = request_budget.for_new_run(d, cfg)
        assert info["fallback"] and info["limit"] == min(100, ceiling)


# Web searches are counted from the agent's profile and run mode: the legacy global switch
# changes nothing, a run-level disable counts none, and an enabled research run counts half
# the allowed searches.
def test_searches_are_counted_only_when_the_run_may_search():
    from harness.runtime import search_settings

    # Search parts of a team of research and implementation with a limit of 20 searches.
    def searched(**more) -> list[dict]:
        p = _params(["evidence-research"], search_limit=20, **more)
        return [x for x in estimate.call_model(p) if x["kind"] == "search"]

    [part] = searched()
    assert (part["calls"], part["high"]) == (10, 20)
    assert search_settings.save({"enabled": True})["ok"]
    assert searched(search_mode="disable") == []
    assert searched(search_mode="enable") == [part]


# Returns the parameters of the Design a CAD part workflow (its shipped body) with its review's
# revisions set to revisions and, when cad is False, its Builder's output an ordinary file
# instead of CAD source (no CAD check then).
def _cad_design(revisions: int = 2, cad: bool = True) -> dict:
    from harness.workflow import builtin_workflows, custom_workflows

    body = json.loads(json.dumps(builtin_workflows.listing()["cad-design"]["body"]))
    body["stages"][1]["revisions"] = revisions
    if not cad:
        body["stages"][0]["outputs"] = [{"kind": "files", "required": True, "path": "cad/model.py",
                                         "format": ""}]
    return custom_workflows.to_parameters(body, _cfg(), saved={})


# A workflow made agent by agent is counted from its own steps: each step's agent once, the
# rounds its review may send the work back (expected at the recorded likelihood of a revision,
# at most its revisions), the rounds Haskap's CAD check may send it back, and the final checks;
# so the Design a CAD part workflow's allowance covers a revision of its model, and more revisions or
# a CAD check expect more.
def test_agent_steps_are_counted_from_their_steps_review_rounds_and_the_cad_check():
    cfg = _cfg()
    p = _cad_design()
    by_slot = {}
    for x in estimate.call_model(p):
        by_slot.setdefault(x["slot"], []).append(x)
    builder, reviewer = by_slot["step-s1"], by_slot["step-s2"]
    assert not [x for x in by_slot if str(x).startswith("step-s")][2:], by_slot.keys()
    # Low: each step once; high: the review's 2 revisions, the CAD check's 2 rounds and the final
    # checks' 2 repairs for the Builder, the revisions and the repairs for the Reviewer.
    assert (sum(x["low"] for x in builder), sum(x["high"] for x in builder)) == (1, 7), builder
    assert (sum(x["low"] for x in reviewer), sum(x["high"] for x in reviewer)) == (1, 5), reviewer
    assert {x["role"] for x in builder} == {"builder"} and {x["role"] for x in reviewer} == {"evaluator"}
    assert 1 < sum(x["calls"] for x in reviewer) < sum(x["calls"] for x in builder) < 7
    # A CAD candidate is judged by its CAD Reviewer and Haskap's CAD check, not the code
    # independent reviewers, so the estimate counts neither of them.
    assert not {"security_reviewer", "architecture_reviewer"} & {x["role"] for x in estimate.call_model(p)}
    info = request_budget.for_new_run({"version": 4, "parameters": p}, cfg)
    assert not info["fallback"] and info["limit"] >= 60 and info["expected"] <= info["worst_case"], info
    exp = [estimate.expected_requests(_cad_design(n))["requests"] for n in (0, 2, 3)]
    assert exp[0] < exp[1] < exp[2], exp
    # The same steps writing an ordinary file (not CAD source) are a code change, which is reviewed
    # by the independent reviewers a CAD candidate has no use for; it costs more, not less.
    assert estimate.expected_requests(_cad_design(cad=False))["requests"] > exp[1]
