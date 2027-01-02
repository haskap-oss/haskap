# tests/entries/test_memory_limit.py
# Purpose: The memory limit of a container entry (harness.runtime.memory_limit): the slice
#   its scope is made in is the one Haskap already runs in, so every limit above it still
#   holds; the scope's command holds it to its limit with no swap and runs the jail in place;
#   unit names are Haskap's own. (A container entry ended at its limit for real, and one
#   refused where it cannot be limited, are in tests/entries/test_needs_jailed.py.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys

import pytest

from harness.runtime import memory_limit


@pytest.mark.parametrize(("text", "want"), [
    ("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-x-1.scope\n", "app.slice"),
    (("0::/user.slice/user-1000.slice/user@1000.service/haskap.slice/haskap-work.slice/"
      "run-p1.scope\n"), "haskap-work.slice"),
    # Not under the user's manager: no slice to make a scope in.
    ("0::/system.slice/cron.service\n", ""),
    ("0::/user.slice/user-1000.slice/session-2.scope\n", ""),
    ("", ""),
])
def test_the_scope_is_made_in_the_slice_haskap_already_runs_in(text, want):
    assert memory_limit.current_slice(text) == want


def test_the_scope_holds_its_limit_with_no_swap_in_this_slice(monkeypatch):
    monkeypatch.setattr(memory_limit, "current_slice", lambda: "haskap-work.slice")
    unit = memory_limit.unit_name("Some_Entry.x")
    assert memory_limit._UNIT.fullmatch(unit) and unit.startswith("haskap-entry-some-entry-x-")
    cmd = memory_limit.argv(512, unit)
    assert cmd[1:4] == ["--user", "--scope", "--quiet"]
    # The manager's variables are for systemd-run alone: removed before the jail starts.
    at = cmd.index("--")
    assert cmd[at + 1:] == ["/usr/bin/env", "-u", "XDG_RUNTIME_DIR",
                            "-u", "DBUS_SESSION_BUS_ADDRESS"]
    assert f"--unit={unit}" in cmd and "--slice=haskap-work.slice" in cmd
    assert "MemoryMax=512M" in cmd and "MemorySwapMax=0" in cmd


# The command runs as it was given (and checked): systemd-run 254 and later would otherwise
# replace ${...} in it.
@pytest.mark.skipif(bool(memory_limit.problem()), reason=memory_limit.problem() or "x")
def test_a_command_in_the_scope_is_run_as_given():
    import os
    import subprocess

    said = "${HOME} $HOME ${path##*/} $$ ${unset_here}"
    out = subprocess.run([*memory_limit.argv(64, memory_limit.unit_name("literal")),
                          "/usr/bin/printf", "%s", said], capture_output=True, text=True,
                         timeout=60, check=True, env={**os.environ, **memory_limit.bus_env()})
    assert out.stdout == said and out.stderr == ""


def test_no_scope_outside_the_users_manager(monkeypatch):
    monkeypatch.setattr(memory_limit, "current_slice", lambda: "")
    with pytest.raises(memory_limit.Unavailable):
        memory_limit.argv(512, memory_limit.unit_name("e"))


def test_only_haskaps_own_units_are_read():
    assert memory_limit._cgroup("sshd") is None
    assert memory_limit._cgroup("haskap-entry-x-../../etc") is None


def test_the_managers_variables_reach_systemd_run_alone_not_the_entry(monkeypatch):
    import dataclasses
    import os
    import socket
    from types import SimpleNamespace

    from adapters._shared.injail import helper_bin
    from harness.entries import broker

    bus = {"XDG_RUNTIME_DIR": "/run/user/1000", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/bus"}
    monkeypatch.setattr(memory_limit, "argv", lambda *_a, **_k: ["systemd-run", "--"])
    monkeypatch.setattr(memory_limit, "Watch", lambda *_a: object())
    monkeypatch.setattr(memory_limit, "bus_env", lambda: dict(bus))
    seen: dict = {}

    class Started(Exception):
        pass

    def popen(cmd, env, **_k):
        seen["start"] = env
        return SimpleNamespace(pid=1)

    def write_env(fd, env):
        os.close(fd)
        seen["entry"] = env
        raise Started

    # (Which form of env_exec starts it is asked of the helper itself, a process: not here.)
    monkeypatch.setattr(helper_bin, "binary", lambda _module: None)
    monkeypatch.setattr(broker.subprocess, "Popen", popen)
    monkeypatch.setattr(broker, "_write_env", write_env)

    @dataclasses.dataclass
    class Layout:
        env_fd: int = -1
        env_python: str = ""
        env_helper: str | None = None
        root: str | None = None
        held: tuple = ()

    got = SimpleNamespace(layout=Layout(), cmd=lambda apart=True: ["/bin/true"], env={"A": "1"},
                          tokens={"T": "hx-t"}, memory_mb=64, tasks_max=0,
                          entry=SimpleNamespace(id="e"), signin=None, stack=None, mac=None,
                          program_env=lambda env: env, hold=lambda _roots: None)
    b = object.__new__(broker.Broker)
    b._shared_roots = list
    b.display_for = lambda _r: None
    b.browser_for = lambda _r, _e: None
    b._exec_guard = lambda _g, _r, _c: None
    b._launch = lambda _r, **_k: got
    ours, theirs = socket.socketpair()
    with ours:
        ours.sendall(b'{"op": "launch"}\n')
        with pytest.raises(Started):
            b._serve(theirs)
    # systemd-run is given the bus; the entry's own environment (its descriptor) is not.
    assert seen["start"] == {**broker.START_ENV, **bus}
    assert seen["entry"]["T"] == "hx-t"
    assert not set(seen["entry"]) & set(memory_limit.BUS_VARS)


# A browser process spawned out of its jail's groups (posix_spawn with SETSID) is still held to
# the polled limit: the jail's policy mark finds it.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="the Mac's polled limit holds POSIX process groups "
                           "(os.getpgrp, os.killpg), which Windows has none of")
def test_polled_limit_counts_marked_processes():
    from harness.runtime.memory_limit import PolledLimit

    rows = {50: {"ppid": 1, "pgrp": 50, "state": "S"},
            51: {"ppid": 50, "pgrp": 50, "state": "S"},
            60: {"ppid": 1, "pgrp": 60, "state": "S"}}      # left the group, parent gone
    asked: list = []

    def marked(mark, got):
        asked.append(mark)
        return {60: got[60]}

    limit = PolledLimit(50, 100, table=lambda: rows, mark="e" * 32, marked=marked)
    assert limit.members() == {50, 51, 60} and asked == ["e" * 32]
    assert PolledLimit(50, 100, table=lambda: rows).members() == {50, 51}
