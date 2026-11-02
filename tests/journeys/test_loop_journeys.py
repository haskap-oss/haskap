# tests/journeys/test_loop_journeys.py
# Purpose: Runs the report loop workflows (science, science with random data, research)
#   and long-horizon continuation journeys as real sandboxed runs on local stand-ins.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The candidate workflows run as sandboxed journeys composed with others
# elsewhere (optimization then refinement: test_mo_qr_journey; long-horizon:
# test_approval_ready_path and test_composed_plan_journey; diagnose:
# test_loop_stacks), and their workflow-specific findings at engine level
# (tests/loops/test_loop_workflows_run.py and the loop engine tests). Each run
# here is started from a team set up on the UI's own setup path for a loop stack
# and executed by the real `harness run` in its sandbox: the loop engine, agent
# calls through the SDK and the egress proxy to the provider stand-ins, confined
# builders, Haskap's measurements in fresh confined copies, the completeness
# check, independent reviews, the gate and the post-run integrity validation
# (tests/support/loop_journeys.py). Only the providers' answers are scripted.
# The report runs, science-random aside, visit pairwise different states.

from __future__ import annotations

import json
import os

import pytest

from harness.runtime import confine, sandbox
from tests.support import loop_journeys as lj
from tests.support import testroot

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

EXPECTED = {
    "science": ("completed", "awaiting_review"),
    "science-random": ("negative_result", "awaiting_review"),
    "research": ("completed", "awaiting_review"),
}
# What each run visited, in this process; in the session's shared root too
# (scripts/run_tests.py shares this file's runs out among its processes).
VISITED: dict[str, set[str]] = {}


# Returns: True when the audit has at least one build and every build's revert-and-rerun
#   is recorded as exempted.
def builds_exempted(audit) -> bool:
    built = {e.get("branch") for e in audit if e["event"] == "build"}
    exempt = {e.get("branch") for e in audit if e["event"] == "efficacy_exempted"}
    return bool(built) and built <= exempt


# Returns: The rows of run_dir/audit.jsonl.
def _audit(run_dir):
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Each report loop reaches its expected outcome with integrity passed and only the
# approved plan's transitions; the science runs replicate their measurements, the critic
# judges the named commit, and their builds are exempt from revert-and-rerun.
@pytest.mark.parametrize("name", list(EXPECTED))
def test_each_loop_workflow_runs_end_to_end(tmp_path, name):
    out = lj.JOURNEYS[name](tmp_path / name)
    try:
        audit = _audit(out["run_dir"])
        [end] = [e for e in audit if e["event"] == "loop_outcome"]
        [ticket] = [e for e in audit if e["event"] == "ticket_outcome"]
        assert (end["kind"], ticket["status"]) == EXPECTED[name], end
        [post] = [e for e in audit if e["event"] == "postrun_result"]
        assert post["state"] == "passed", [e for e in audit if e["event"] == "postrun_failed"]
        decisions = [e for e in audit if e["event"] == "loop_decision"]
        # The executed transitions are the approved plan's, and only those.
        plan = json.loads((out["run_dir"] / "workflow.json").read_text())["stack"]["plan"]
        [phase] = [p for p in plan["phases"] if p.get("loop")]
        declared = {(a, t.get("to") or t.get("else")) for a, st in phase["loop"]["states"].items()
                    for t in st.get("next") or []}
        assert {(d["from_state"], d["to_state"]) for d in decisions} <= declared
        if name.startswith("science"):
            reps = [e for e in audit if e["event"] == "measurement" and e["purpose"] == "replication"]
            assert reps and all(e["exit_code"] == 0 for e in reps)
            # The design's answer was asked on its commit (no answer file), and
            # the critic judged that commit, which the record names.
            assert not [e for e in audit if e["event"] == "ledger_finding"
                        and e["detector"] == "unsupported_claim"]
            critic = [e for e in audit if e["event"] == "context_supplied" and e.get("role") == "evaluator"]
            assert critic and critic[0]["commit"], critic
        if name in ("science", "science-random"):
            # Research code: judged by its measurements, recorded as such.
            ex = [e for e in audit if e["event"] == "efficacy_exempted"]
            assert builds_exempted(audit) and {e["reason"] for e in ex} == {"report_loop"}, ex
        _differs_from_the_runs_before(
            name, {d["from_state"] for d in decisions} | {d["to_state"] for d in decisions})
    finally:
        out["world"].close()


# A stack naming a retired blueprint or the earlier build's components is shown with why
# it cannot start, is not substituted, and is refused by the workflow check.
@pytest.mark.parametrize("ids", [["reproduce-result"], ["research", "implementation", "review"]],
                         ids=["retired-blueprint", "retired-components"])
def test_a_new_run_of_a_stack_that_names_no_workflow_is_refused(tmp_path, ids):
    w = lj.JourneyWorld(tmp_path / "w", script=lj.Scripted(), kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        sid = lj.task(w, lj.REPRODUCE_TICKET, "Reproduce the k-means paper")
        setup = w.state.setup(sid, 1, stack=ids)
        assert not setup["ok"] and setup["stack"] == ids, setup        # not swapped
        rows = setup["stack_view"]["components"]
        assert [r["id"] for r in rows] == ids and not setup["stack_view"]["ok"]
        assert all(f"no workflow {r['id']!r}" in r["problem"] for r in rows), rows
        params = {**w.state.setup(sid, 1)["parameters"], "stack": ids, "allowance_approved": True}
        checked = w.state.workflow_check(parameters=params, version=4)
        said = [p["message"] for p in checked.get("problems", [])
                if p["path"].startswith("parameters.stack")]
        assert not checked["ok"] and said and all(any(i in m for i in ids) for m in said), checked
    finally:
        w.close()


# Records a run's visited states and asserts that they differ from every other report
# run finished in this session (this process, or others through the shared test root);
# science-random is recorded but not compared.
# Errors: AssertionError when two runs visited the same states.
# Side effects: Writes <test root>/loop-journey-states/<name>.json atomically.
def _differs_from_the_runs_before(name: str, states: set[str]) -> None:
    VISITED[name] = states
    if name == "science-random":
        return
    root = testroot.current_root()
    others = {k: v for k, v in VISITED.items() if k not in ("science-random", name)}
    if root is not None:
        shared = root / "loop-journey-states"
        shared.mkdir(exist_ok=True)
        part = shared / f".{name}.{os.getpid()}"
        part.write_text(json.dumps(sorted(states)))
        part.replace(shared / f"{name}.json")
        others.update({f.stem: set(json.loads(f.read_text())) for f in shared.glob("*.json")
                       if f.stem != name})
    for other, theirs in sorted(others.items()):
        assert theirs != states, f"{name} visited the same states as {other}: {sorted(states)}"


# Returns: The skip mark for tests that need the pinned Claude Code stand-in.
def _needs_claude():
    from tests.support.claude_standin import needs_claude_code

    return needs_claude_code()


# Long-horizon on notes-cli: the pinned Claude Code's compaction is followed by a
# re-anchor with the constraints, a usage limit hands milestone 2 to the next chain
# entry with a validated handoff, and the resumed run restores the state and builds only
# milestone 3.
@_needs_claude()
def test_a_loop_continues_across_compaction_a_handoff_and_a_restart(tmp_path):
    out = lj.JOURNEYS["continuation"](tmp_path / "continuation")
    try:
        first, second = _audit(out["first_run_dir"]), _audit(out["run_dir"])
        cond = [e for e in first if e["event"] == "context_condensed"]
        assert cond and cond[0]["observed_by"] == "runtime_event" and cond[0]["trigger"] == "auto"
        anchor = [e for e in first if e["event"] == "context_supplied" and e["kind"] == "reanchor"]
        assert anchor and anchor[0]["included"]["constraints"] == ["C1", "C2"]
        [hand] = [e for e in first if e["event"] == "handoff_supplied"]
        assert (hand["from_route"], hand["to_route"], hand["validated"]) == ("claude-code", "openai", True)
        assert [e for e in first if e["event"] == "context_supplied" and e["kind"] == "handoff"]
        [restored] = [e for e in second if e["event"] == "context_restored"]
        assert restored["validated"] and all(c["ok"] for c in restored["checks"])
        assert len([e for e in first if e["event"] == "build"]) == 2      # M1, M2
        assert len([e for e in second if e["event"] == "build"]) == 1     # M3 only
        [end] = [e for e in second if e["event"] == "loop_outcome"]
        assert end["kind"] == "completed"
        [post] = [e for e in second if e["event"] == "postrun_result"]
        assert post["state"] == "passed"
    finally:
        out["world"].close()


# In [test-design, long-horizon, independent-review] the test engineer runs before the
# loop, its tests fail at the base for the change's reason and count in every
# verification, and a resume replays its finished work without a request.
def test_tests_written_first_run_in_a_long_horizon_stack_and_are_taken_up_on_resume(tmp_path):
    out = lj.JOURNEYS["long-horizon-tests-first-resumed"](tmp_path / "tf")
    try:
        first = _audit(out["first_run_dir"])
        roles = [e for e in first if e["event"] == "role_started" and e.get("role") == "test_engineer"]
        assert roles, "the test engineer ran in the first run"
        loop_at = next(i for i, e in enumerate(first) if e["event"] == "loop_started")
        assert first.index(roles[0]) < loop_at, "before the loop's first state"
        # The tests named for the change were run on the base with the tests
        # written first overlaid: they fail there for what the change must do,
        # never because a file is missing.
        base = [e for e in first if e["event"] == "measurement"
                and e["command_id"] == "tests:named-at-base"]
        assert base and base[0]["exit_code"] != 0
        assert "not found: tests/test_written_first.py" not in (base[0].get("stderr_tail") or "")
        assert "test_written_first" in (out["first_run_dir"] / base[0]["raw_ref"] / "stdout.txt").read_text()
        runs = [e for e in first if e["event"] == "acceptance_tests_run"]
        assert runs and any("test_written_first" in t for e in runs for t in e["results"])
        audit = _audit(out["run_dir"])
        [end] = [e for e in audit if e["event"] == "loop_outcome"]
        assert end["kind"] == "completed", end
        [post] = [e for e in audit if e["event"] == "postrun_result"]
        assert post["state"] == "passed", [e for e in audit if e["event"] == "postrun_failed"]
        # Its tests were required checks of the verification.
        comps = [e for e in audit if e["event"] == "completeness"]
        tests = {x.get("test", "") for c in comps for cr in c["criteria"] for x in cr["evidence"]}
        assert any("test_written_first" in t for t in tests), tests
        # Taken up on resume: replayed, never asked again.
        te = [e for e in audit if e["event"] == "role_ended" and e.get("role") == "test_engineer"]
        assert te and all(e["outcome"] == "replayed" for e in te), te
        assert not [e for e in audit if e["event"] == "plan_call" and e.get("role") == "test_engineer"]
    finally:
        out["world"].close()
