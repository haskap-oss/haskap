# tests/security/test_confinement_checks_strict.py
# Purpose: Checks that the confinement's own checks accept only what proves confinement: a
#   refused signal to another user's process is no proof (confine.self_check), a package
#   index value with credentials but no scheme is not passed on (confine), a sandbox flag
#   among the command's own arguments does not count (confine_check.jailed), and PID 1
#   must be bwrap itself (sandbox.verify).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
from pathlib import Path

import pytest

from harness.runtime import confine, confine_check, sandbox


# Returns the pid of a process of another user (root's, typically), or None.
def _foreign_pid() -> int | None:
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            uid = next(int(line.split()[1]) for line in (d / "status").read_text().splitlines()
                       if line.startswith("Uid:"))
        except (OSError, StopIteration, ValueError):
            continue
        if uid not in (os.getuid(), os.geteuid()):
            return int(d.name)
    return None


# A refused signal to a process of another user does not pass the signal check: ordinary
# permission rules refuse it with or without a Landlock domain.
def test_a_refused_signal_to_another_users_process_is_no_proof(monkeypatch):
    pid = _foreign_pid()
    if pid is None:
        pytest.skip("no process of another user is visible here")

    # Stands in for the kernel refusing the signal, as it does for another user's process.
    def refused(target, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(confine.os, "getppid", lambda: pid)
    monkeypatch.setattr(confine.os, "kill", refused)
    problems = confine.self_check(network=True)
    assert any("another user" in p for p in problems), problems


# A package index URL carrying a user and token is dropped from what a confined process is
# given, with or without "://".
@pytest.mark.parametrize("value", ["https://user:tok@pkgs.example/simple",
                                   "user:tok@pkgs.example/simple"])
def test_an_index_with_credentials_is_not_passed_on(value):
    env = confine.untrusted_environment({"UV_INDEX": value, "PIP_INDEX_URL": value,
                                         "PATH": "/usr/bin"})
    assert env == {"PATH": "/usr/bin"}
    assert confine.untrusted_environment({"UV_INDEX": "https://pkgs.example/simple"}) == {
        "UV_INDEX": "https://pkgs.example/simple"}


# Sandbox flags written only after "--" (the command's own arguments) do not make a
# runtime's argv a sandbox.
def test_flags_after_the_separator_do_not_count():
    home = str(Path(os.path.expanduser("~")))
    argv = ["bwrap", "--chdir", "/w", "--", "tool", "--unshare-pid", "--unshare-ipc",
            "--die-with-parent", "--tmpfs", home]
    with pytest.raises(confine_check.ConfinementRefused):
        confine_check.jailed(argv)
    ok = ["bwrap", "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--tmpfs", home,
          "--", "tool"]
    assert confine_check.jailed(ok) == ok


# A PID 1 whose program name only ends in "bwrap" is not the sandbox.
def test_pid_1_must_be_bwrap_itself(monkeypatch):
    real = os.readlink
    monkeypatch.setattr(sandbox.os, "readlink",
                        lambda p: "/tmp/x/notbwrap" if p == "/proc/1/exe" else real(p))
    assert any("PID 1 is /tmp/x/notbwrap" in p for p in sandbox.verify())
