# tests/extract/test_fidelity.py
# Purpose: The fidelity suite of mini-swe-agent, for real: every case runs the original,
#   unmodified, in its own bubblewrap jail through harness.entries.run, the instrumented
#   clone the same way, and the extracted spec on the reference executor, against the same
#   scripted model; every case agrees and the clone measures full branch coverage of the
#   spec (every reachable arm taken, none declared unreachable taken, none undeclared).
#   Also that a wrong spec (a changed submission rule, an off-by-one limit) is caught, and
#   the suite's own pieces: settings reach the original as documented options, and the
#   comparison form of messages.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from harness.entries.contract import LaunchPlan
from harness.extract import agentspec, clone, fidelity

CFG = clone.load_config("mini-swe-agent")


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return clone.entry_python(CFG.entry) is not None and _bwrap_works()


def _no_sleep(_s: float) -> None:
    return None


# (Its jail's PYTHONPATH joined with this system's separator: ";" on Windows.)
def test_settings_reach_the_original_as_documented_options(tmp_path):
    suite = fidelity.load_suite(CFG.fidelity)
    doc = agentspec.load(CFG.spec)

    class Inner:
        def prepare(self, ctx):
            return LaunchPlan(argv=("py", "-m", "minisweagent.run.mini", "-l", "0"),
                              env={"PYTHONPATH": "/shim"}, chdir=Path("/ws"), ro=(Path("/i"),))

    class Ctx:
        outputs_dir = tmp_path / "out"

    w = fidelity._Wrapped(Inner(), suite, doc, {"cost_limit": 0.3, "step_limit": 2},
                          tmp_path / "clone", tmp_path / "observe")
    plan = w.prepare(Ctx())
    assert plan.argv == ("py", "-m", "minisweagent.run.mini", "-l", "0.3",
                         "-c", "agent.step_limit=2")
    assert plan.env["PYTHONPATH"] == os.pathsep.join(
        (str(tmp_path / "clone" / "src"), str(tmp_path / "observe"), "/shim"))
    assert plan.env["HX_OBSERVE_FILE"] == str(tmp_path / "out" / fidelity.OBSERVE_FILE)
    assert plan.ro == (Path("/i"), tmp_path / "clone", tmp_path / "observe")
    plain = fidelity._Wrapped(Inner(), suite, doc, {}, None, None).prepare(Ctx())
    assert plain.argv == ("py", "-m", "minisweagent.run.mini", "-l", "0")
    assert "HX_OBSERVE_FILE" not in plain.env


def test_the_comparison_form_of_messages():
    n = fidelity.normalize([
        {"role": "assistant", "content": "x", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
         "extra": {"cost": 1}, "provider_specific_fields": {}},
        {"role": "tool", "content": [{"type": "text", "text": "out"}], "tool_call_id": "c1"},
        {"role": "exit", "content": "litellm.NotFoundError: ...",
         "extra": {"exit_status": "NotFoundError", "submission": "", "traceback": "..."}},
        {"role": "exit", "content": "done", "extra": {"exit_status": "Submitted",
                                                      "submission": "done"}}])
    assert n == [{"role": "assistant", "content": "x", "tool_calls": [["c1", "bash", "{}"]]},
                 {"role": "tool", "content": "out", "tool_call_id": "c1"},
                 {"role": "exit", "exit_status": "NotFoundError", "submission": ""},
                 {"role": "exit", "exit_status": "Submitted", "submission": "done",
                  "content": "done"}]


def test_every_case_has_a_known_setting_and_an_expectation():
    suite = fidelity.load_suite(CFG.fidelity)
    settings = agentspec.load(CFG.spec)["metadata"]["haskap"]["settings"]
    assert len(suite.cases) == len({c.id for c in suite.cases})
    for case in suite.cases:
        assert set(case.settings) <= set(settings), case.id
        assert case.expect.get("exit_status"), case.id


@pytest.mark.slow
@pytest.mark.skipif(not _ready(), reason="mini-swe-agent is not installed here, or no sandbox")
def test_the_whole_suite_agrees_with_full_branch_coverage(tmp_path):
    made = clone.make_clone(CFG, tmp_path / "clone")
    assert clone.verify_clone(CFG, made) == []
    report = fidelity.run_suite(CFG, made, tmp_path, sleep=_no_sleep)
    failing = {c.case: c.problems for c in report.cases if not c.ok}
    assert failing == {}
    assert report.coverage.missing == []
    assert report.coverage.forbidden == []
    assert report.coverage.undeclared == []
    assert report.taken == report.reachable == 40
    assert clone.upstream_untouched(CFG) == ""


@pytest.mark.slow
@pytest.mark.skipif(not _ready(), reason="mini-swe-agent is not installed here, or no sandbox")
def test_a_wrong_spec_is_caught(tmp_path):
    doc = agentspec.load(CFG.spec)
    bad = copy.deepcopy(doc)
    comps = bad["$referenced_components"]
    comps["run"]["metadata"]["haskap"]["submitting_output_kept"] = True
    comps["format_errors"]["metadata"]["haskap"]["rules"][0]["when"] = (
        "0 < max_consecutive_format_errors < n_consecutive_format_errors")
    made = clone.make_clone(CFG, tmp_path / "clone")
    report = fidelity.run_suite(CFG, made, tmp_path, doc=bad, sleep=_no_sleep,
                                only=["submit-midway", "repeated-format-errors"])
    problems = {c.case: " ".join(c.problems) for c in report.cases}
    assert "extracted vs original: message 4 differs" in problems["submit-midway"]
    assert "exit_status 'NotFoundError' != 'RepeatedFormatError'" in problems[
        "repeated-format-errors"]
    assert "agent.format_errors:repeated 1 vs 0" in problems["repeated-format-errors"]
    assert not report.ok
