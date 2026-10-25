# tests/providers/test_switch_gate_concurrent_calls.py
# Purpose: Checks that switchgate's broadcast reads its own gate's report, and that
#   concurrent first calls of watch() set up one disconnection watch, not one each.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading

from harness.runtime import switchgate


# A gate whose apply_off reports not ok, after which a concurrent apply_off (another
# route, from the gate's socket) appends an ok report: the broadcast still lists the
# local gate as unconfirmed.
def test_a_concurrent_report_does_not_hide_the_local_gate_s_failure(monkeypatch):
    gate = switchgate.Gate()

    # Files this call's failed report, then the ok one a concurrent call made just after.
    def apply_off(route, timeout=switchgate.APPLY_SECONDS):
        mine = {"pid": 1, "route": route, "state": switchgate.OFF, "ok": False,
                "runtimes_ended": 0}
        gate.applied.append(mine)
        gate.applied.append({"pid": 1, "route": "other", "state": switchgate.ON, "ok": True,
                             "runtimes_ended": 0})
        return mine

    monkeypatch.setattr(gate, "apply_off", apply_off)
    monkeypatch.setattr(switchgate, "local", lambda: gate)
    out = switchgate._broadcast("kimi-code")
    assert any(u.endswith("-local") for u in out["unconfirmed"])


# Eight threads calling watch() for the first time at once: the local gate's hold() is
# called exactly once and all eight callbacks are registered (no disconnection is sent).
def test_concurrent_first_watches_hold_the_dispatcher_once(monkeypatch):
    holds: list[object] = []

    # Stands in for the process's gate, counting hold() calls.
    class _Gate:
        # Counts one hold.
        def hold(self, drop):
            holds.append(drop)
            return "t"

        # Does nothing (already listening).
        def listen(self):
            pass

    n = 8
    barrier = threading.Barrier(n)

    # No supervisor; every thread waits here until all have registered their callback.
    def remote():
        barrier.wait(timeout=10)

    monkeypatch.setattr(switchgate, "_DROPS", {})
    monkeypatch.setattr(switchgate, "_WATCHING", {})
    monkeypatch.setattr(switchgate, "_remote", remote)
    monkeypatch.setattr(switchgate, "_sandboxed", lambda: False)
    monkeypatch.setattr(switchgate, "local", lambda: _Gate())
    monkeypatch.setattr(switchgate, "states", dict)
    threads = [threading.Thread(target=switchgate.watch, args=(lambda r: None,))
               for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(holds) == 1
    assert len(switchgate._DROPS) == n
