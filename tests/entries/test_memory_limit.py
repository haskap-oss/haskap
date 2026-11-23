# tests/entries/test_memory_limit.py
# Purpose: The memory limit of a container entry (harness.runtime.memory_limit): the slice
#   its scope is made in is the one Haskap already runs in, so every limit above it still
#   holds; the scope's command holds it to its limit with no swap and runs the jail in place;
#   unit names are Haskap's own. (A container entry ended at its limit for real, and one
#   refused where it cannot be limited, are in tests/entries/test_needs_jailed.py.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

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


def test_no_scope_outside_the_users_manager(monkeypatch):
    monkeypatch.setattr(memory_limit, "current_slice", lambda: "")
    with pytest.raises(memory_limit.Unavailable):
        memory_limit.argv(512, memory_limit.unit_name("e"))


def test_only_haskaps_own_units_are_read():
    assert memory_limit._cgroup("sshd") is None
    assert memory_limit._cgroup("haskap-entry-x-../../etc") is None


# A browser process spawned out of its jail's groups (posix_spawn with SETSID) is still held to
# the polled limit: the jail's policy mark finds it.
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
