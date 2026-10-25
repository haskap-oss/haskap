# tests/execution/test_browser_steps.py
# Purpose: Checks the browser tool's `op: steps` call, which runs several browser actions in
#   order in one tool call.
# Used by: pytest (scripts/run_tests.py collects it).
# A steps call records each step in the session's steps.json as it would be recorded alone,
# so Haskap's replay runs the same, and every assertion is still executed and judged by the
# worker, never by the model.

from __future__ import annotations

import json

import pytest

from harness.agents.browser_tool import MAX_STEPS, BrowserExecutor, HaskapBrowserAction
from tests.planning.test_browser_value import (  # noqa: F401 - the static site
    STEPS,
    site,
)

pytestmark = pytest.mark.browser


# Builds a BrowserExecutor for the static site with artifacts under `art`.
def _ex(tree, rec, art):
    return BrowserExecutor(str(tree), str(art), rec, 120, [1280, 800])


# Reads a session's recorded steps and its assertions.
# Returns: (steps.json list, assertions from session.json keyed by id).
def _session(art) -> tuple[list, dict]:
    return (json.loads((art / "steps.json").read_text()),
            {a["id"]: a for a in json.loads((art / "session.json").read_text())["assertions"]})


# The ten STEPS sent as two steps calls record the same steps and verdicts as ten single
# calls, and the observation reports each step and carries the screenshots.
def test_one_call_runs_the_steps_and_records_each_as_alone(site, tmp_path):  # noqa: F811
    tree, rec = site
    one = _ex(tree, rec, tmp_path / "one")
    for step in STEPS:
        one(HaskapBrowserAction(**step))
    one.close()
    batched = _ex(tree, rec, tmp_path / "batched")
    obs = batched(HaskapBrowserAction(op="steps", steps=STEPS[:4]))
    obs2 = batched(HaskapBrowserAction(op="steps", steps=[{"op": "screenshot", "name": "filled"}, *STEPS[4:],
                                                          {"op": "screenshot", "name": "end"}]))
    batched.close()
    steps_one, judged_one = _session(tmp_path / "one")
    steps_b, judged_b = _session(tmp_path / "batched")
    # The same steps on the record, and the same verdicts, in two calls instead of ten.
    assert [s["op"] for s in steps_b] == [s["op"] for s in steps_one[:4]] + ["screenshot"] \
        + [s["op"] for s in steps_one[4:]] + ["screenshot"]
    keep = ("kind", "selector", "expected", "actual", "passed", "match")
    assert [{k: a.get(k) for k in keep} for a in judged_b.values()] \
        == [{k: a.get(k) for k in keep} for a in judged_one.values()]
    assert {k: a["passed"] for k, a in judged_b.items()} == {
        "A1": True, "A2": True, "A3": True, "A4": False, "A5": False, "A6": False}
    # The model reads each step's outcome, and the screenshot it took.
    assert "step 4:" in obs.text and not obs.is_error
    assert "assertion A4 FAILED" in obs2.text and "assertion A1 PASSED" in obs2.text
    assert not obs2.is_error                  # an assertion that did not hold is a result
    assert len(obs2.shot_paths) == 2 and len(obs2.to_llm_content) == 3     # text and both images


# A failed assertion does not stop a steps call, but a failing action stops it and the
# remaining steps are not run.
def test_the_steps_stop_at_an_action_that_fails(site, tmp_path):  # noqa: F811
    tree, rec = site
    ex = _ex(tree, rec, tmp_path / "art")
    obs = ex(HaskapBrowserAction(op="steps", steps=[
        {"op": "goto", "path": "/"},
        {"op": "assert_visible", "selector": "#nothing-here"},       # a result: the steps go on
        {"op": "click", "selector": "#no-such-button"},              # an action failing: they stop
        {"op": "fill", "selector": "#typed", "text": "never typed"}]))
    ex.close()
    steps, judged = _session(tmp_path / "art")
    assert [s["op"] for s in steps] == ["goto", "assert_visible", "click"]
    assert obs.is_error and "stopped: step 3 failed, so the 1 after it were not run" in obs.text
    assert next(iter(judged.values()))["passed"] is False


# A single action outside a steps call is answered without step numbering.
def test_a_single_action_is_answered_as_before(site, tmp_path):  # noqa: F811
    tree, rec = site
    ex = _ex(tree, rec, tmp_path / "art")
    obs = ex(HaskapBrowserAction(op="assert_visible", selector="#nothing-here"))
    assert not obs.is_error and "step" not in obs.text and "assertion A1 FAILED" in obs.text
    obs = ex(HaskapBrowserAction(op="click", selector="#no-such-button"))
    assert obs.is_error and "step" not in obs.text
    ex.close()


# A steps call longer than MAX_STEPS or containing a nested steps op is refused, and an
# empty steps call is an error.
def test_a_steps_call_is_bounded_and_not_nested():
    with pytest.raises(ValueError):
        HaskapBrowserAction(op="steps", steps=[{"op": "back"}] * (MAX_STEPS + 1))
    with pytest.raises(ValueError):
        HaskapBrowserAction(op="steps", steps=[{"op": "steps"}])
    ex = BrowserExecutor("/nonexistent", "/nonexistent", None, 1, [1, 1])
    assert ex(HaskapBrowserAction(op="steps", steps=[])).is_error
