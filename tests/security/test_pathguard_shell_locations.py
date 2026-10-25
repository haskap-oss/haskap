# tests/security/test_pathguard_shell_locations.py
# Purpose: Checks that the path guard judges what a command line does with the shell
#   itself: a cd (or the root written alone) out of a reviewer's sandbox, a relative path
#   after a cd, a redirection glued to a word, a second command on its own line, and a
#   command line longer than 4096 characters (harness.runtime.pathguard).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# Runs pathguard.main in-process on the event for the tool call with the given HARNESS_*
# settings (HARNESS_CONFIG always set), restoring stdin and the environment; returns the
# exit code (0 allow, 2 deny).
def _decide(tool_input: dict, working_dir: Path, env: dict[str, str],
            tool_name: str = "terminal") -> int:
    from harness.runtime import pathguard

    event = {"event_type": "PreToolUse", "tool_name": tool_name,
             "tool_input": tool_input, "working_dir": str(working_dir)}
    env = {"HARNESS_CONFIG": str(ROOT / "config/example-scratch.yaml"), **env}
    saved = {k: os.environ.get(k) for k in env}
    saved_stdin = sys.stdin
    os.environ.update(env)
    sys.stdin = io.StringIO(json.dumps(event))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return pathguard.main([])
    finally:
        sys.stdin = saved_stdin
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# Provides a reviewer's sandbox folder holding src/stats.py; function scope.
@pytest.fixture
def sandbox(tmp_path):
    d = tmp_path / "snap"
    (d / "src").mkdir(parents=True)
    (d / "src" / "stats.py").write_text("x = 1\n")
    return d


# Boundary: a reviewer's sandbox. A cd out of it (to the root, home or the previous
# directory), a climb above it after `cd ..` from a subfolder, and the root named alone
# are refused.
@pytest.mark.parametrize("command,start", [
    ("cd / && cat etc/hostname", ""),
    ("cd /\ncat etc/hostname", ""),
    ("ls /", ""),
    ("find /. -name passwd", ""),
    ("cd && cat .bashrc", ""),
    ("cd - && ls", ""),
    ("cd .. && cat ../outside.txt", "src"),
])
def test_a_cd_or_the_root_out_of_the_sandbox_is_refused(sandbox, command, start):
    env = {"HARNESS_SANDBOX_ROOT": str(sandbox)}
    assert _decide({"command": command}, sandbox / start, env) == 2, command


# A cd within the sandbox, and division in code or prose, are still allowed.
@pytest.mark.parametrize("command", [
    "cd src && cat stats.py",
    "echo n // 2",
    "cat <<'EOF' > src/f.py\nratio = total / count\nEOF",
    'python3 -c "print(4 / 2)"',
])
def test_work_inside_the_sandbox_is_still_allowed(sandbox, command):
    env = {"HARNESS_SANDBOX_ROOT": str(sandbox)}
    assert _decide({"command": command}, sandbox, env) == 0, command


# A relative path used after a cd that certainly happened (an unbroken && chain, a line
# continued after &&, pushd, builtin cd, a quoted folder name) is judged from the folder
# the cd went to: `cd src && python -m pytest ../tests` stays inside.
@pytest.mark.parametrize("command", [
    "cd src && python -m pytest -q ../tests",
    "cd src && ls .. && cat ../src/stats.py",
    "cd src &&\ncat ../src/stats.py",
    "pushd src && cat ../src/stats.py && popd",
    "builtin cd src && cat ../src/stats.py",
    'cd "src" && cat ../src/stats.py',
    "cd src && echo x > ../out.txt",
])
def test_a_relative_path_after_a_cd_is_judged_from_where_it_went(sandbox, command):
    env = {"HARNESS_SANDBOX_ROOT": str(sandbox)}
    assert _decide({"command": command}, sandbox, env) == 0, command


# Boundary: a cd that may not have happened, or did not happen in this shell, moves
# nothing: after ;, ||, a pipe, &, a subshell, a group, CDPATH, a cd to a variable
# ($HOME) or a broken && chain, or when the same text is also used elsewhere on the line
# (before the cd, on a later line, in a here-document body), a ".." path is judged from
# the sandbox root as well, so these leave it and are refused, as are a cd out of the
# sandbox and a climb out of it from where the cd went.
@pytest.mark.parametrize("command", [
    "cd .. && cat ../../etc/passwd",
    "cd src && cat ../../outside.txt",
    "cd src; cat ../outside.txt",
    "cd src\ncat ../outside.txt",
    "cd src || cat ../outside.txt",
    "cd src | cat ../outside.txt",
    "cd src & cat ../outside.txt",
    "(cd src) && cat ../outside.txt",
    "{ cd src; } && cat ../outside.txt",
    "true || cd src && cat ../outside.txt",
    "cd src && true || cat ../outside.txt",
    "cat ../outside.txt; cd src && cat ../outside.txt",
    "cd src && cat ../outside.txt\ncat ../outside.txt",
    "cd src && cat <<'EOF' > ../notes.txt\nthen ../outside.txt\nEOF",
    "export CDPATH=/; cd etc && cat ../outside.txt",
    "cd $HOME && cat ../outside.txt",
    "cd src && cd .. && cat ../outside.txt",
])
def test_a_cd_that_may_not_have_happened_moves_nothing(sandbox, command):
    env = {"HARNESS_SANDBOX_ROOT": str(sandbox)}
    assert _decide({"command": command}, sandbox, env) == 2, command


# Boundary: redirections glued to a word. Every redirection target (>, >>, >|, <, 2>,
# &>, >&) is a file the shell opens and is judged, glued or spaced: outside the sandbox
# it is refused.
@pytest.mark.parametrize("command", [
    "echo hi>/tmp/review-out.txt",
    "echo hi >/tmp/review-out.txt",
    "printf x>../outside.txt",
    "python -m pytest -q 2>/tmp/err.txt",
    "python -m pytest -q &>/tmp/all.txt",
    "echo hi>>/tmp/review-out.txt",
    "echo hi>|/tmp/review-out.txt",
    "echo hi >&/tmp/review-out.txt",
    "wc -l</etc/passwd",
    "echo hi>$HOME/out.txt",
    "echo hi>//newfile",
    "cd src && echo hi>../../out.txt",
])
def test_a_redirection_glued_to_a_word_is_judged(sandbox, command):
    env = {"HARNESS_SANDBOX_ROOT": str(sandbox)}
    assert _decide({"command": command}, sandbox, env) == 2, command


# Redirections inside the sandbox or to the named devices, descriptor copies and a ">"
# inside quotes are still allowed.
@pytest.mark.parametrize("command", [
    "echo hi>src/out.txt",
    "python -m pytest -q 2>/dev/null>src/log.txt",
    "python -m pytest -q 2>&1 | tail -n 5",
    "echo hi >&2",
    "echo 'a>/tmp/x'",
])
def test_a_redirection_inside_the_sandbox_is_still_allowed(sandbox, command):
    env = {"HARNESS_SANDBOX_ROOT": str(sandbox)}
    assert _decide({"command": command}, sandbox, env) == 0, command


# A redirection into a denylisted file is refused even when the name has no "/" and no
# leading "." (uv.lock, Jenkinsfile in config/pipeline.yaml), glued or spaced.
@pytest.mark.parametrize("command", ["echo x>uv.lock", "echo x > Jenkinsfile",
                                     "echo x>.env"])
def test_a_redirection_into_a_denylisted_name_is_refused(tmp_path, command):
    env = {"HARNESS_CONFIG": str(ROOT / "config/pipeline.yaml")}
    assert _decide({"command": command}, tmp_path, env) == 2, command


# Boundary: a "#" inside a word does not start a comment (the shell starts one only at a
# word's start), so it cannot hide the cd after it.
def test_a_hash_inside_a_word_does_not_hide_the_rest_of_the_line(sandbox):
    env = {"HARNESS_SANDBOX_ROOT": str(sandbox)}
    assert _decide({"command": "echo a#b; cd / && cat etc/passwd"}, sandbox, env) == 2


# Floor division written without a space (`ordered[n //2]`) is not a path under "//",
# while a real path written with "//" is still judged.
def test_floor_division_without_a_space_is_not_a_path(sandbox):
    env = {"HARNESS_SANDBOX_ROOT": str(sandbox)}
    body = "cat <<'EOF' > src/m.py\nmid = ordered[n //2]\nEOF"
    assert _decide({"command": body}, sandbox, env) == 0
    assert _decide({"command": "cat //etc/passwd"}, sandbox, env) == 2


# A protected input changed by a command on the second line of the command string is
# refused, as on the first.
def test_a_protected_input_changed_on_a_second_line_is_refused(tmp_path):
    (tmp_path / "data.csv").write_text("a,b\n")
    env = {"HARNESS_PROTECTED": json.dumps(["data.csv"])}
    assert _decide({"command": "echo hi\nrm data.csv"}, tmp_path, env) == 2
    assert _decide({"command": "echo hi\ncat data.csv"}, tmp_path, env) == 0


# A denylisted path in a command line longer than 4096 characters is refused, and a
# command line longer than the guard reads is refused whole.
def test_a_long_command_line_is_judged_not_skipped(tmp_path):
    from harness.runtime import pathguard

    padding = "x" * 5000
    write = f"echo {padding} > .github/workflows/ci.yml"
    assert _decide({"command": write}, tmp_path, {}) == 2
    assert _decide({"command": f"echo {padding} > notes.txt"}, tmp_path, {}) == 0
    huge = "echo " + "y" * (pathguard._MAX_COMMAND + 1)
    assert _decide({"command": huge}, tmp_path, {}) == 2
