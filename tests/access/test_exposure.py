# tests/access/test_exposure.py
# Purpose: Checks that a reviewer's exposure is derived from the recorded trace and
#   decides nothing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A reviewer's `checked` list is its own account of itself. derive_exposure reads a
# different source, the tool-call spans, and keeps three facts apart: a command
# attempted, an observation returned, and a test run confirmed by the runner's own
# summary. It also keeps the SDK clipping an observation before the model saw it
# apart from the trace recorder capping what it wrote down. These tests pass it
# the same field dicts the recorder hands the tracer.

from __future__ import annotations

import json

from harness.decide.gate import evaluate, resolve_consensus
from harness.models import Diff, ReviewVerdict, Role, Verdict
from harness.review.exposure import SDK_CLIP_NOTICE, derive_exposure


# Builds one recorded tool-call span dict for `tool` with `action` as JSON input,
# `output`, `outcome` and the trace-truncation flag.
def _call(tool, action: dict, output: str | None = "ok", *, outcome="ok",
          trace_cut=False):
    return {
        "tool_name": tool,
        "tool_input": json.dumps(action),
        "tool_output": output,
        "latency_ms": 1.0,
        "outcome": outcome,
        "attributes": {"harness.tool.output_truncated": trace_cut},
    }


# Checks that a command whose call errored with no output counts as attempted,
# not observed.
def test_an_attempted_command_is_not_an_observed_one():
    calls = [
        _call("terminal", {"command": "cat src/a.py"}, "def f(): ..."),
        _call("terminal", {"command": "cat src/b.py"}, None, outcome="error"),
    ]
    e = derive_exposure(calls)
    assert e.tool_calls == 2
    assert e.commands_attempted == 2 and e.commands_observed == 1


# Checks that a file path inside a shell command is not counted as a viewed file.
def test_a_path_in_a_shell_command_is_not_a_viewed_file():
    e = derive_exposure([_call("terminal", {"command": "grep -n foo src/a.py"}, "1:foo")])
    assert e.files_viewed == () and e.files_view_attempted == ()
    assert e.commands_observed == 1


# Checks that a file view counts as viewed only when contents came back, and each
# path is listed once.
def test_a_view_is_counted_only_when_its_contents_came_back():
    calls = [
        _call("file_editor", {"command": "view", "path": "/snap/src/a.py"}, "1 def f"),
        _call("file_editor", {"command": "view", "path": "/snap/src/b.py"}, None, outcome="error"),
        _call("file_editor", {"command": "view", "path": "/snap/src/a.py"}, "1 def f"),
    ]
    e = derive_exposure(calls)
    assert e.files_view_attempted == ("/snap/src/a.py", "/snap/src/b.py")
    assert e.files_viewed == ("/snap/src/a.py",)


# Checks that pytest commands count as attempted (not `echo pytest`) and only those
# with a runner summary of executed tests count as confirmed.
def test_a_test_run_is_confirmed_only_by_the_runners_summary():
    calls = [
        _call("terminal", {"command": "pytest -q"}, "3 passed in 0.1s"),
        _call("terminal", {"command": "cd workspace && pytest -q t.py"}, "1 failed, 2 passed"),
        _call("terminal", {"command": "python -m pytest"}, "bash: python: command not found"),
        _call("terminal", {"command": "pytest x.py"}, None, outcome="error"),
        _call("terminal", {"command": "echo pytest"}, "pytest"),
    ]
    e = derive_exposure(calls)
    assert e.test_runs_attempted == 4
    assert e.test_runs_confirmed == 2


# Checks that the SDK's clip notice and the recorder's trace cut are counted
# separately.
def test_the_two_truncations_are_kept_apart():
    long_output = "x" * 100 + SDK_CLIP_NOTICE + "y" * 100
    calls = [
        _call("terminal", {"command": "cat big.txt"}, long_output),
        _call("terminal", {"command": "cat other.txt"}, "short", trace_cut=True),
    ]
    e = derive_exposure(calls)
    assert e.observations_clipped_for_reviewer == 1
    assert e.payloads_clipped_in_trace == 1


# Checks that a "message" span (the agent's prose) is not counted as a tool call.
def test_the_agents_prose_is_not_a_tool_call():
    e = derive_exposure([{"tool_name": "message", "tool_input": "thinking aloud",
                          "tool_output": "", "outcome": "ok"}])
    assert e.tool_calls == 0


# Checks that actions with no readable command or path are counted as unparsed and
# not as commands.
def test_an_unreadable_action_is_counted_not_guessed():
    calls = [
        _call("terminal", {}, "?"),
        {"tool_name": "file_editor", "tool_input": "not json and no path key",
         "tool_output": "?", "outcome": "ok", "attributes": {}},
    ]
    e = derive_exposure(calls)
    assert e.unparsed_actions == 2 and e.commands_attempted == 0


# Checks that a payload cut mid-JSON (the recorder caps payloads at 8 KB) still
# yields the viewed path, which the module reads by regex.
def test_a_clipped_action_payload_is_still_read_by_key():
    body = json.dumps({"command": "view", "path": "/snap/src/a.py", "file_text": "z" * 50})[:-30]
    e = derive_exposure([{"tool_name": "file_editor", "tool_input": body,
                          "tool_output": "ok", "outcome": "ok", "attributes": {}}])
    assert e.files_viewed == ("/snap/src/a.py",)


# Proves exposure is observational: no exposure, zero tool calls and many reach
# the same consensus and gate result, and the gate reports no reviewer_exposure
# finding.
def test_exposure_changes_no_decision():
    from pathlib import Path

    from harness.config import load_config

    gate = load_config(Path("config/pipeline.yaml")).gate

    diff = Diff(patch="p", files=("src/a.py",), lines_changed=1)

    # Returns a passing ReviewVerdict for `role` with the given exposure.
    def verdict(role, exposure):
        return ReviewVerdict(
            role=role, verdict=Verdict.PASS, reasoning="r",
            model="openai/gpt-5.6-terra", family="openai", diff_sha256=diff.sha256,
            exposure=exposure,
        )

    none = derive_exposure([])
    some = derive_exposure([_call("terminal", {"command": "pytest -q"}, "2 passed")])
    for exposure in (None, none, some):
        consensus = resolve_consensus(branch="b", verdicts=[
            verdict(Role.SECURITY_REVIEWER, exposure),
            verdict(Role.ARCHITECTURE_REVIEWER, exposure)])
        result = evaluate(
            diff=diff,
            outcome=consensus,
            check_results={"tests": True, "secrets_scan": True,
                           "dependency_scan": True, "efficacy": True},
            human_approved=True, config=gate,
        )
        assert consensus.approved is True and result.passed is True
        assert "reviewer_exposure" not in [f.check for f in result.findings]


# Checks that collection-only, "no tests ran", skipped-only and deselected-only
# summaries are attempted runs but not confirmed ones, since no test body ran.
def test_collection_and_no_execution_output_is_not_a_confirmed_run():
    calls = [
        _call("terminal", {"command": "pytest --collect-only -q"}, "collected 3 items\n"),
        _call("terminal", {"command": "pytest missing_selection"},
              "no tests ran in 0.01s"),
        _call("terminal", {"command": "pytest -q tests/"}, "3 skipped in 0.02s"),
        _call("terminal", {"command": "pytest -q -k nothing"}, "5 deselected in 0.01s"),
        _call("terminal", {"command": "pytest -q tests/"}, "collected 0 items\n"),
    ]
    e = derive_exposure(calls)
    assert e.test_runs_attempted == 5
    assert e.test_runs_confirmed == 0


# Checks that a summary with any passed, failed, error or xfailed case confirms the
# run, and "0 passed, 0 failed" does not.
def test_a_run_with_any_executed_case_is_confirmed():
    calls = [
        _call("terminal", {"command": "pytest -q"}, "1 passed, 3 skipped in 0.1s"),
        _call("terminal", {"command": "pytest -q"}, "2 failed, 1 passed in 0.1s"),
        _call("terminal", {"command": "pytest -q"}, "1 error in 0.1s"),
        _call("terminal", {"command": "pytest -q"}, "1 xfailed in 0.1s"),
        _call("terminal", {"command": "pytest -q"}, "0 passed, 0 failed"),
    ]
    e = derive_exposure(calls)
    assert e.test_runs_confirmed == 4


# Checks that a pytest summary wrapped in ANSI colour codes, as the SDK's terminal
# returns it, is still read: the "m" ending a colour code must not hide the count.
def test_a_coloured_pytest_summary_is_a_confirmed_run():
    coloured = "\x1b[32m\x1b[1m4 passed\x1b[0m\x1b[32m in 0.01s\x1b[0m\n\x1b[?2004h\n[Command finished with exit code 0]"
    e = derive_exposure([_call("terminal", {"command": "python -m pytest -q"}, coloured)])
    assert e.test_runs_attempted == 1 and e.test_runs_confirmed == 1
    skipped_only = "\x1b[33m\x1b[1m3 skipped\x1b[0m in 0.01s"
    e2 = derive_exposure([_call("terminal", {"command": "pytest -q"}, skipped_only)])
    assert e2.test_runs_confirmed == 0
