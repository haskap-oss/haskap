# tests/security/test_credential_leak.py
# Purpose: Checks that a provider key never reaches a process the harness
#   starts, whatever order the start-up code runs in.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A key the operator exported is in os.environ before main() is entered, and
# preflight runs the target's test command (operator-configured, arbitrary code
# in the target repository). So the test runs the real preflight path against a
# target whose test command records its own environment and looks for the
# value; anything that shells out before the environment is hardened fails it.
# Separately, subprocess environments strip known credential names even when
# nothing hardened os.environ.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Distinctive enough that finding it anywhere is unambiguous, and shaped like
# a real key so a length- or prefix-based filter would not pass it by accident.
# A provider key name Haskap knows (credentials.PROVIDER_NAMES) that no
# configuration here uses.
SENTINEL_NAME = "MOONSHOT_API_KEY"
SENTINEL_VALUE = "sk-test-leak-canary-" + "z" * 40

# Saves and restores the process-global credential registry, secret store and
# os.environ around a test; function scope.
@pytest.fixture
def clean_credential_state():
    from harness.runtime import credentials

    secrets = dict(credentials._SECRETS)
    names = set(credentials._CREDENTIAL_NAMES)
    environ = dict(os.environ)
    yield
    credentials._SECRETS.clear()
    credentials._SECRETS.update(secrets)
    credentials._CREDENTIAL_NAMES.clear()
    credentials._CREDENTIAL_NAMES.update(names)
    os.environ.clear()
    os.environ.update(environ)


# Provides a git repository whose test command writes the environment it was
# given to env.txt (a file, because the harness keeps only the tail of captured
# output); returns (repo, command, env file). Function scope.
@pytest.fixture
def target(tmp_path):
    repo = tmp_path / "target"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    dump = repo / "dump_env.py"
    dump.write_text(
        "import os, pathlib\n"
        "pathlib.Path(__file__).with_name('env.txt').write_text(\n"
        "    '\\n'.join(f'{k}={v}' for k, v in os.environ.items()))\n"
        "print('no tests ran')\n", encoding="utf-8"
    )
    for args in (["init", "-q", "."], ["config", "user.email", "t@t.t"],
                 ["config", "user.name", "t"], ["add", "-A"],
                 ["commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True,
                       capture_output=True)
    return repo, f"{sys.executable} {dump}", repo / "env.txt"


# Returns the environment the target's test command wrote; asserts it ran.
def _dumped(env_file: Path) -> str:
    assert env_file.exists(), "the target's test command never ran"
    return env_file.read_text(encoding="utf-8")


# ------------------------------------------------------- preflight and command dispatch


# Boundary: command dispatch. By the time any command function runs (cmd_audit,
# replaced by a spy), main() has removed the key from os.environ.
def test_the_environment_is_hardened_before_the_command_is_dispatched(
        tmp_path, monkeypatch, clean_credential_state):
    from harness import cli

    monkeypatch.setenv(SENTINEL_NAME, SENTINEL_VALUE)

    seen: dict[str, str | None] = {}

    # Spy for cmd_entries: records the key's value as the command sees it.
    def _spy(args):
        seen["value"] = os.environ.get(SENTINEL_NAME)
        return 0

    monkeypatch.setattr(cli, "cmd_entries", _spy)
    # cmd_entries is replaced by the spy, so only main()'s own hardening can have
    # removed the key.
    cli.main(["entries", "list"])
    assert "value" in seen, "the command never ran"
    assert seen["value"] is None, (
        "the credential was still in os.environ when the command was dispatched")


# Start-up says how many credentials the person exported were moved, and only those: the
# earlier-named service key (one inherited from an older process) is not counted, and a sandboxed
# process, whose every key was handed in, says nothing. Every one is still out of os.environ
# when the command runs, and a handed-in provider key is still usable from the store.
def test_only_credentials_the_person_exported_are_counted_as_moved(
        monkeypatch, capsys, clean_credential_state):
    from harness import cli
    from harness.runtime import credentials

    seen: list[dict] = []
    monkeypatch.setattr(cli, "cmd_entries", lambda args: seen.append(
        {n: os.environ.get(n) for n in (SENTINEL_NAME, *credentials.SESSION_NAMES)}) or 0)
    service_keys = credentials.SESSION_NAMES

    def started(sandboxed: bool, provider_key: bool) -> str:
        if sandboxed:
            monkeypatch.setenv("HASKAP_SANDBOX", "1")
        else:
            monkeypatch.delenv("HASKAP_SANDBOX", raising=False)
        for name in service_keys:
            monkeypatch.setenv(name, "service-key-" + name)
        if provider_key:
            monkeypatch.setenv(SENTINEL_NAME, SENTINEL_VALUE)
        capsys.readouterr()
        cli.main(["entries", "list"])
        return capsys.readouterr().out

    assert "exported credential" not in started(sandboxed=False, provider_key=False)
    assert "moved 1 exported credential(s) out of the environment" in started(
        sandboxed=False, provider_key=True)
    assert "exported credential" not in started(sandboxed=True, provider_key=True)
    assert credentials.secret_for(SENTINEL_NAME) == SENTINEL_VALUE
    assert len(seen) == 3 and all(v is None for s in seen for v in s.values()), (
        "a credential was still in os.environ when the command was dispatched")


# ------------------------------------- the guarantee that does not need order

# Boundary: run_tests' child environment. With the key still in os.environ
# (harden_environment deliberately not called) and its name registered, the
# test command must not receive it.
def test_a_subprocess_gets_no_credential_even_when_nothing_hardened(
        target, clean_credential_state):
    from harness.runtime.credentials import note_credential_names
    from harness.runtime.testing import run_tests

    repo, command, env_file = target
    os.environ[SENTINEL_NAME] = SENTINEL_VALUE
    note_credential_names([SENTINEL_NAME])

    assert os.environ.get(SENTINEL_NAME) == SENTINEL_VALUE, (
        "precondition: the credential is still in os.environ")
    run_tests(command=command, cwd=repo, timeout=120)

    assert SENTINEL_VALUE not in _dumped(env_file)


# subprocess_env strips a registered credential from an explicit base mapping
# too, and keeps ordinary settings.
def test_an_explicit_base_is_not_trusted_either(clean_credential_state):
    from harness.runtime.credentials import note_credential_names
    from harness.runtime.run_env import subprocess_env

    note_credential_names([SENTINEL_NAME])
    env = subprocess_env({SENTINEL_NAME: SENTINEL_VALUE, "KEEP": "yes"})
    assert SENTINEL_NAME not in env
    assert env["KEEP"] == "yes", "stripping credentials removed ordinary config"


# --------------------------------------------------- where the names come from

# harden_environment registers a credential name even when it is not set.
def test_a_name_that_is_not_set_is_still_registered(clean_credential_state):
    from harness.runtime.credentials import credential_names, harden_environment

    harden_environment(["NEVER_SET_PROVIDER_KEY"])
    assert "NEVER_SET_PROVIDER_KEY" in credential_names()


# The suite still gets PATH, HOME and a variable its own command sets, but not
# another variable from the harness's environment.
def test_ordinary_environment_still_reaches_the_suite(target,
                                                      clean_credential_state):
    from harness.runtime.testing import run_tests

    repo, command, env_file = target
    os.environ["HASKAP_NOT_A_SECRET"] = "stray"
    # (A variable set for one command: POSIX sh's prefix; cmd.exe's `set`, on Windows.)
    setting = "SUITE_SETTING=keep-me " if sys.platform != "win32" else "set SUITE_SETTING=keep-me&& "
    if sys.platform == "win32":
        # (cmd.exe in Windows' sandbox starts a program by its name on PATH, never by a full
        # path: a command of cmd.exe's own names it so, and Haskap's interpreter is on PATH.)
        command = f'python "{repo / "dump_env.py"}"'
    run_tests(command=f"{setting}{command}", cwd=repo, timeout=120)
    dumped = _dumped(env_file)
    assert "SUITE_SETTING=keep-me" in dumped
    assert "PATH=" in dumped and "HOME=" in dumped
    assert "HASKAP_NOT_A_SECRET" not in dumped


# subprocess_env strips the Gemini and Google key names, Google application
# credentials and any *_API_KEY, whether or not a configuration names them; under a
# test it adds only HASKAP_TEST_MODE.
def test_a_removed_provider_s_keys_still_never_reach_a_subprocess():
    from harness.runtime import run_env
    from harness.runtime.run_env import subprocess_env

    env = subprocess_env(base={"PATH": "/usr/bin", "GEMINI_API_KEY": "g", "GOOGLE_API_KEY": "k",
                               "GOOGLE_APPLICATION_CREDENTIALS": "/creds.json",
                               "SOMEONES_API_KEY": "s", "KEEP_ME": "1"}, harness_tools=False)
    # (On Windows also where Windows is, which every program there needs: run_env.WINDOWS_SYSTEM_ENV.)
    system = set(run_env.WINDOWS_SYSTEM_ENV) if sys.platform == "win32" else set()
    assert set(env) - system == {"PATH", "KEEP_ME", "HASKAP_TEST_MODE"}
    assert env["HASKAP_TEST_MODE"] == "1"
