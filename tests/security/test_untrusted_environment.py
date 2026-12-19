# tests/security/test_untrusted_environment.py
# Purpose: Checks that untrusted processes receive only the allow-listed part of
#   the harness's environment.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Agents' shells, the editor worker, the target's tests and confined git all
# start through harness/runtime/confine.py, which passes an allow-listed
# environment at its exec. A secret the harness was started with (exported in
# the operator's shell under a name the harness does not know) stays out.
# The real agent path is covered in tests/journeys/test_end_to_end.py.

from __future__ import annotations

import os
import subprocess
import sys

from harness.runtime import confine, untrusted

SECRETS = {"CLAUDE_CODE_MESSAGING_TOKEN": "dummy-canary-1", "NPM_TOKEN": "dummy-canary-2",
           "AWS_SECRET_ACCESS_KEY": "dummy-canary-3", "SOMETHING_UNRECOGNISED": "dummy-canary-4"}
KEPT = {"GIT_AUTHOR_NAME": "t", "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C.UTF-8", "PS1": "$ ",
        "PYTHONPATH": "/x"}


# What prints the environment it is given, one NAME=value a line: `env`; on Windows, which has
# no `env`, Python's own.
ENV = (["env"] if sys.platform != "win32" else
       [sys.executable, "-c", "import os\nfor k, v in os.environ.items(): print(f'{k}={v}')"])
# The names a confined command may be given besides PASSED_ENV and LC_*: on Windows, what
# Windows needs to run a program (confine.WINDOWS_PASSED_ENV), and the Node options its jail
# gives every Node program (windows_jail.with_helpers).
PLATFORM_ENV = (confine.WINDOWS_PASSED_ENV | {"NODE_OPTIONS"} if sys.platform == "win32"
                else frozenset())


# Parses `env` output into a name-to-value dict (lines without "=" are skipped).
def _seen(stdout: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in stdout.splitlines() if "=" in line)


# Boundary: confine.command's exec environment. The probe runs `env` under
# confinement with dummy secrets set; none may appear, while the allow-listed
# names keep their values and every name seen is in PASSED_ENV or LC_*.
def test_a_confined_command_gets_only_the_allowed_environment(tmp_path):
    env = {**os.environ, **SECRETS, **KEPT}
    out = subprocess.run(confine.command(ENV, [tmp_path]), env=env,
                         capture_output=True, text=True, check=True).stdout
    seen = _seen(out)
    assert not set(SECRETS) & set(seen), sorted(set(SECRETS) & set(seen))
    kept = dict(KEPT)
    if sys.platform == "win32":
        # Windows' jail puts its Python help first on the PYTHONPATH it is given
        # (windows_jail.with_helpers).
        from harness.runtime import windows_jail

        kept["PYTHONPATH"] = f"{windows_jail.PYTHON_SITE};{KEPT['PYTHONPATH']}"
    assert all(seen.get(k) == v for k, v in kept.items()), seen
    assert "PATH" in seen and set(seen) <= (confine.PASSED_ENV | PLATFORM_ENV
                                            | {k for k in seen if k.startswith("LC_")})


# Boundary: untrusted.run for the target's tests. Dummy secrets set in the
# harness's own environment must not reach `env`, and HOME is not the real one.
def test_the_targets_commands_do_not_see_it(tmp_path, monkeypatch):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    r = untrusted.run(ENV, kind=untrusted.TESTS, cwd=tmp_path, cwd_writable=True, timeout=30)
    seen = _seen(r.stdout)
    assert not set(SECRETS) & set(seen)
    assert seen["HOME"] != os.environ.get("HOME") and "PATH" in seen
