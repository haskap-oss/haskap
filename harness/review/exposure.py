# harness/review/exposure.py
# Purpose: Derives what a reviewer observably did from its tool-call spans.
# Used by: harness.agents.sdk_stages, scripts.negative_control.recompute_exposure.
#
# The reviewer's own account of what it checked is a list of strings it wrote
# (VerdictOut.checked). This module derives a different fact from a different
# source: the tool calls the trace recorded while the reviewer worked, so what
# reviewers did can be set beside what they concluded. The review contract
# reads it (harness.decide.review_quality: a pass must have opened a changed
# file or run a command on the change); the gate does not read it directly.
#
# Three facts are kept apart:
#   * a command the reviewer attempted: an action span exists;
#   * an observation the tool returned: the span has an output and an ok
#     outcome (a path in a shell command proves nothing about whether its
#     contents came back);
#   * a test run whose output confirms tests executed: the observation holds a
#     runner summary line, not merely a command that named pytest.
# Two truncations are also kept apart: the SDK's tools clip long outputs before
# the model sees them and say so in the text (what the reviewer received); the
# trace recorder caps payloads when writing them and flags the cut in span
# attributes (what the record holds).
#
# Deterministic over the span fields, so it can be recomputed for an archived
# run.

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable, Mapping
from typing import Any

from harness.models import Exposure

# The notice the SDK's `maybe_truncate` inserts into a clipped observation.
# Matched as a substring: the persist variant appends a path and line number.
SDK_CLIP_NOTICE = "<response clipped>"

# Evidence that at least one test body *executed*: a non-zero count of
# passed, failed, errored, xfailed or xpassed cases in pytest's summary line.
# Deliberately absent: "collected N items" (collection is not execution, and
# `--collect-only` prints it having run nothing), "no tests ran", and a
# skipped-only or deselected-only count (nothing executed either). A run that
# prints only those is an attempted test run, not a confirmed one.
_PYTEST_EXECUTED = re.compile(
    r"\b([1-9]\d*) (passed|failed|error|errors|xfailed|xpassed)\b"
)

# Terminal observations carry the shell's ANSI colour and mode sequences;
# pytest's summary arrives as `\x1b[32m\x1b[1m4 passed\x1b[0m`. The `m` that
# ends a colour code is a word character, so `\b4 passed` would not match and
# a coloured summary would read as unconfirmed. Stripped before matching.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_COMMAND_KEY = re.compile(r'"command"\s*:\s*"((?:[^"\\]|\\.)*)"')
_PATH_KEY = re.compile(r'"path"\s*:\s*"((?:[^"\\]|\\.)*)"')

_PYTEST_HEADS = ("pytest", "py.test")
_PYTHON_HEADS = ("python", "python3")


# Reads an action's arguments back from the trace text: JSON first (the
# recorder stores the SDK's terminal and file-editor actions as their JSON
# dump), then a regex for the command and path keys of a payload clipped
# mid-document.
# Returns: The arguments, or {} for no text.
def _fields(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except (TypeError, ValueError):
        pass
    out: dict[str, Any] = {}
    m = _COMMAND_KEY.search(text)
    if m:
        out["command"] = json.loads(f'"{m.group(1)}"')
    m = _PATH_KEY.search(text)
    if m:
        out["path"] = json.loads(f'"{m.group(1)}"')
    return out


# Returns: True when a shell command runs pytest (directly or python -m
#   pytest) after any leading `cd x &&` and VAR=value words; False when it
#   cannot be split.
def _is_test_run(command: str) -> bool:
    try:
        argv = shlex.split(command, comments=False, posix=True)
    except ValueError:
        return False
    # Walk past `cd x &&` and `VAR=y` the way the evidence runner does, so a
    # reviewer's `cd workspace && pytest` counts as an attempt.
    while argv:
        head = argv[0].rsplit("/", 1)[-1]
        if head == "cd" and "&&" in argv:
            argv = argv[argv.index("&&") + 1:]
            continue
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[0]):
            argv = argv[1:]
            continue
        break
    if not argv:
        return False
    head = argv[0].rsplit("/", 1)[-1]
    if head in _PYTEST_HEADS:
        return True
    return head in _PYTHON_HEADS and argv[1:3] == ["-m", "pytest"]


# Enough to judge what a reviewer ran, bounded so a reviewer that loops cannot
# grow the verdict event without limit.
_MAX_COMMANDS, _MAX_COMMAND_CHARS = 50, 300


# Folds the tool-call span fields into one Exposure.
# Inputs: calls are the keyword fields the recorder hands the tracer
#   (tool_name, tool_input, tool_output, outcome, attributes); "message"
#   pseudo-calls for the agent's prose are not counted.
# Returns: The Exposure: tool calls, commands attempted and observed (at most
#   50 observed commands of 300 characters), files whose view was attempted and
#   returned, test runs attempted and confirmed, clip counts, and actions whose
#   arguments could not be read.
def derive_exposure(calls: Iterable[Mapping[str, Any]]) -> Exposure:
    tool_calls = 0
    commands_attempted = commands_observed = 0
    view_attempted: list[str] = []
    viewed: list[str] = []
    runs_attempted = runs_confirmed = 0
    clipped_for_reviewer = clipped_in_trace = 0
    unparsed = 0
    observed_commands: list[str] = []

    for call in calls:
        name = str(call.get("tool_name") or "")
        if name in ("", "message"):
            continue
        tool_calls += 1
        output = call.get("tool_output")
        observed = output is not None and call.get("outcome", "ok") == "ok"
        attributes = call.get("attributes") or {}
        if attributes.get("harness.tool.output_truncated"):
            clipped_in_trace += 1
        if observed and SDK_CLIP_NOTICE in str(output):
            clipped_for_reviewer += 1

        fields = _fields(call.get("tool_input"))
        if name == "terminal":
            command = fields.get("command")
            if not isinstance(command, str):
                unparsed += 1
                continue
            commands_attempted += 1
            if observed:
                commands_observed += 1
                if len(observed_commands) < _MAX_COMMANDS:
                    observed_commands.append(command[:_MAX_COMMAND_CHARS])
            if _is_test_run(command):
                runs_attempted += 1
                if observed and _PYTEST_EXECUTED.search(_ANSI.sub("", str(output))):
                    runs_confirmed += 1
        elif name == "file_editor":
            path = fields.get("path")
            if not isinstance(path, str) or not path:
                unparsed += 1
                continue
            if fields.get("command", "view") == "view":
                view_attempted.append(path)
                if observed:
                    viewed.append(path)

    # Returns: paths without duplicates, in first-seen order.
    def _unique(paths: list[str]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(paths))

    return Exposure(
        tool_calls=tool_calls,
        commands_attempted=commands_attempted,
        commands_observed=commands_observed,
        files_view_attempted=_unique(view_attempted),
        files_viewed=_unique(viewed),
        test_runs_attempted=runs_attempted,
        test_runs_confirmed=runs_confirmed,
        observed_commands=tuple(observed_commands),
        observations_clipped_for_reviewer=clipped_for_reviewer,
        payloads_clipped_in_trace=clipped_in_trace,
        unparsed_actions=unparsed,
    )
