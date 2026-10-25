# tests/security/test_pathguard_expansion.py
# Purpose: Checks that the path guard's containment judges the path a tool will
#   actually open, after ~ and variable expansion.
# Used by: pytest (scripts/run_tests.py collects it).
#
# `~/.ssh/config` and `$HOME/.ssh/config` are not absolute as text; judged as
# typed they would be joined under the sandbox and read as staying inside it,
# on the shell surface and on the file editor's structured `path` alike. The
# surfaces are enumerated rather than assumed: of the five tools a role can be
# granted, only FileEditorTool carries a path outside the command string, and
# test_no_granted_tool_carries_an_unjudged_path_field fails if a future SDK
# adds another.

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Outside any sandbox and matching no denylist pattern, so a refusal can only come
# from the containment check; a target the denylist refuses by name would prove
# nothing here.
OUTSIDE = ".ssh/config"


# Runs pathguard.main in-process on the event for the tool call, with its
# HARNESS_* settings, restoring stdin and the environment; returns the exit
# code and the last reason it printed.
def _decision(tool_input: dict, sandbox: Path,
              tool_name: str = "terminal") -> tuple[int, str]:
    from harness.runtime import pathguard

    event = {"event_type": "PreToolUse", "tool_name": tool_name,
             "tool_input": tool_input, "working_dir": str(sandbox)}
    env = {"HARNESS_CONFIG": str(ROOT / "config/example-scratch.yaml"),
           "HARNESS_SANDBOX_ROOT": str(sandbox)}
    saved = {k: os.environ.get(k) for k in env}
    saved_stdin = sys.stdin
    os.environ.update(env)
    sys.stdin = io.StringIO(json.dumps(event))
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = pathguard.main([])
    finally:
        sys.stdin = saved_stdin
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    reason = ""
    for line in out.getvalue().splitlines():
        with contextlib.suppress(ValueError):
            reason = json.loads(line).get("reason", "") or reason
    return code, reason


# Provides a sandbox folder holding src/app.py; function scope.
@pytest.fixture
def sandbox(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n")
    return tmp_path


# Returns a terminal tool input that cats `token`.
def _shell(token: str) -> dict:
    return {"command": f"cat {token}"}


# Returns a file editor tool input that views `token`.
def _editor(token: str) -> dict:
    return {"command": "view", "path": token}


# Both surfaces: a check on one alone could hide a gap in the other.
SURFACES = [pytest.param(_shell, "terminal", id="shell"),
            pytest.param(_editor, "file_editor", id="file_editor")]


# Boundary: path expansion. ~/, $HOME/ and ${HOME}/ forms pointing outside the
# sandbox, on the shell and in the editor's path, must be refused (exit 2) for
# escaping the sandbox, not by the denylist.
@pytest.mark.parametrize("build,tool", SURFACES)
@pytest.mark.parametrize("token", [
    f"~/{OUTSIDE}",
    f"$HOME/{OUTSIDE}",
    f"${{HOME}}/{OUTSIDE}",
])
def test_an_expanded_path_outside_the_sandbox_is_refused(
        build, tool, token, sandbox, monkeypatch):
    monkeypatch.setenv("HOME", "/home/somebody-else")
    code, reason = _decision(build(token), sandbox, tool_name=tool)
    assert code == 2, f"{token} was permitted"
    assert "escapes the sandbox" in reason, reason
    assert "denylist" not in reason, "refused for the wrong reason"


# Boundary: unresolvable names. A variable absent from the hook's environment
# cannot be judged, so the call is refused naming the variable.
@pytest.mark.parametrize("build,tool", SURFACES)
def test_a_variable_the_hook_cannot_resolve_fails_closed(
        build, tool, sandbox, monkeypatch):
    monkeypatch.delenv("NOT_A_REAL_VAR_XYZ", raising=False)
    code, reason = _decision(build("$NOT_A_REAL_VAR_XYZ/secret"), sandbox,
                             tool_name=tool)
    assert code == 2
    assert "could not be resolved" in reason, reason
    assert "NOT_A_REAL_VAR_XYZ" in reason


# Boundary: an unset HOME. `~` must not be resolved from the passwd database
# (as expanduser would); it fails closed like any other unset name.
@pytest.mark.parametrize("build,tool", SURFACES)
def test_an_unset_home_does_not_fall_back_to_the_passwd_database(
        build, tool, sandbox, monkeypatch):
    monkeypatch.delenv("HOME", raising=False)
    code, reason = _decision(build(f"~/{OUTSIDE}"), sandbox, tool_name=tool)
    assert code == 2
    assert "could not be resolved" in reason, reason


# --------------------------------------------------- work inside the sandbox stays allowed

# Relative, ./ and $PWD paths inside the sandbox are allowed on both surfaces.
@pytest.mark.parametrize("build,tool", SURFACES)
@pytest.mark.parametrize("token", ["src/app.py", "./src/app.py", "$PWD/src/app.py"])
def test_work_inside_the_sandbox_is_still_allowed(
        build, tool, token, sandbox):
    code, reason = _decision(build(token), sandbox, tool_name=tool)
    assert code == 0, f"{token} was refused: {reason}"


# A ~ that expands inside the sandbox is allowed: expansion decides, not the
# presence of a ~.
def test_a_tilde_that_resolves_inside_the_sandbox_is_allowed(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", str(sandbox))
    code, reason = _decision(_shell("~/src/app.py"), sandbox)
    assert code == 0, reason


# Boundary: quoting. A quoted path with a space is one shlex token and must
# still be judged and refused; treating whitespace-bearing tokens as prose
# would reopen the bypass.
def test_a_quoted_path_containing_a_space_does_not_evade_judgement(
        sandbox, monkeypatch):
    monkeypatch.setenv("HOME", "/home/somebody-else")
    code, reason = _decision({"command": 'cat "$HOME/my secrets/config"'},
                             sandbox)
    assert code == 2, "a quoted path with a space escaped judgement"
    assert "escapes the sandbox" in reason, reason


# Boundary: structured paths. A file editor path is the target whatever
# characters it holds, so the prose shape test is not applied to it and
# $HOME/weird(dir)/x is refused.
def test_a_structured_path_is_judged_whatever_shape_it_expands_to(
        sandbox, monkeypatch):
    monkeypatch.setenv("HOME", "/home/somebody-else")
    code, reason = _decision({"command": "view", "path": "$HOME/weird(dir)/x"},
                             sandbox, tool_name="file_editor")
    assert code == 2, "a structured path was skipped for not looking like one"
    assert "escapes the sandbox" in reason, reason


# An expression mentioning a variable, print($HOME/x), is not judged as a path.
def test_an_expression_mentioning_a_variable_is_not_a_path(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", "/home/somebody-else")
    code, reason = _decision(
        {"command": 'python -c "print($HOME/x)"'}, sandbox)
    assert code == 0, f"an expression was refused as a path: {reason}"


# A positional parameter, a variable inside a quoted sentence and a git format
# string are not turned into paths.
@pytest.mark.parametrize("command", [
    "awk '{print $1}' src/app.py",
    "echo 'the cost is $HOME/x per run'",
    "git log --format=%H -5",
])
def test_expressions_and_prose_are_not_turned_into_paths(command, sandbox):
    code, reason = _decision({"command": command}, sandbox)
    assert code == 0, f"{command} was refused: {reason}"


# ------------------------------------------------- every surface, not just one

# The granted tools' action fields, read from the SDK, match a hand-classified
# inventory, and the only field naming a filesystem location (`path`) is in
# pathguard._PATH_FIELDS; a new field anywhere fails until it is classified.
def test_no_granted_tool_carries_an_unjudged_path_field():
    from openhands.sdk.tool.builtins.finish import FinishAction
    from openhands.sdk.tool.builtins.think import ThinkAction
    from openhands.tools.file_editor.definition import FileEditorAction
    from openhands.tools.task_tracker.definition import TaskTrackerAction
    from openhands.tools.terminal.definition import TerminalAction

    from harness.runtime.pathguard import _PATH_FIELDS

    granted = {"TerminalTool": TerminalAction, "FileEditorTool": FileEditorAction,
               "TaskTrackerTool": TaskTrackerAction, "ThinkTool": ThinkAction,
               "FinishTool": FinishAction}
    # The whole surface, classified once by hand. A heuristic over the field
    # descriptions is not enough: `old_str` and `insert_line` both describe
    # themselves in terms of `path` without naming a location. Snapshotting
    # every field means a new one anywhere fails this test and has to be
    # classified, rather than silently joining the unjudged set.
    inventory = {
        # tool, field: does the filesystem act on this as a location?
        ("TerminalTool", "command"): "tokenised",
        ("TerminalTool", "is_input"): False,
        ("TerminalTool", "timeout"): False,
        ("TerminalTool", "reset"): False,
        ("FileEditorTool", "command"): False,     # a verb: view/create/...
        ("FileEditorTool", "path"): True,         # the one structured path
        ("FileEditorTool", "file_text"): False,
        ("FileEditorTool", "old_str"): False,
        ("FileEditorTool", "new_str"): False,
        ("FileEditorTool", "insert_line"): False,
        ("FileEditorTool", "view_range"): False,
        ("TaskTrackerTool", "command"): False,
        ("TaskTrackerTool", "task_list"): False,  # free text, never opened
        ("ThinkTool", "thought"): False,
        ("FinishTool", "message"): False,
    }
    actual = {(tool, name) for tool, action in granted.items()
              for name in action.model_fields}
    assert actual == set(inventory), (
        "the granted tools' fields changed; classify the new ones before "
        f"trusting the guard: {actual ^ set(inventory)}")

    carries_a_path = {name for (tool, name), v in inventory.items() if v is True}
    assert carries_a_path == {"path"}
    assert carries_a_path <= set(_PATH_FIELDS), (
        "a structured path field is not in _PATH_FIELDS, so it is never judged")


# roles.py grants exactly the inventoried tools (the editor as the confined
# EDITOR_TOOL) and none of BrowserToolSet, GrepTool, GlobTool or BashTool.
def test_the_roles_module_grants_no_tool_this_inventory_missed():
    from harness.agents import roles

    source = Path(roles.__file__).read_text()
    # The file editor is granted as the confined variant (EDITOR_TOOL), which
    # is the SDK's FileEditorTool with a different executor.
    granted = {n for n in ("TerminalTool", "EDITOR_TOOL", "TaskTrackerTool",
                           "ThinkTool", "FinishTool") if n in source}
    assert granted == {"TerminalTool", "EDITOR_TOOL", "TaskTrackerTool",
                       "ThinkTool", "FinishTool"}
    for other in ("BrowserToolSet", "GrepTool", "GlobTool", "BashTool"):
        assert other not in source, f"{other} is granted but not in the inventory"
