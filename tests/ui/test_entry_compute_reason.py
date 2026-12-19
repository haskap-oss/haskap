# tests/ui/test_entry_compute_reason.py
# Purpose: Checks that where an entry cannot run is said with its real reason: when every
#   connection refuses it for the same reason (a piece this computer lacks, such as the virtual
#   display), that reason is said, once, as one sentence; only differing reasons fall back to
#   "It does not work on any connection here yet."
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.entries import registry, support
from harness.ui import entries_routes

REASON = "Godogen needs a virtual display, and Xvfb is not installed here"


def test_one_shared_reason_is_said_and_differing_ones_are_summed_up(monkeypatch):
    m = registry.get("godogen").manifest
    monkeypatch.setattr(support, "refusal", lambda _m, _c, _compute="local": REASON)
    local = entries_routes.compute_of(m)[0]
    assert local["id"] == "local" and local["available"] is False
    assert local["why"] == REASON + "."
    monkeypatch.setattr(support, "refusal", lambda _m, c, _compute="local": f"{REASON} ({c})")
    assert entries_routes.compute_of(m)[0]["why"] == "It does not work on any connection here yet."
    monkeypatch.setattr(support, "refusal", lambda _m, _c, _compute="local": "")
    assert entries_routes.compute_of(m)[0]["available"] is True


# A machine-only entry (ARTEX: compute.local false) says its This PC row runs on a machine you
# add, and its machine row shows the machine's own readiness — not, wrongly, that it works on no
# connection here (its connections all work on a machine, just not on this computer).
def test_a_machine_only_entry_points_at_the_machine(monkeypatch):
    from harness.compute import resources
    from harness.entries import install
    from harness.machines import incus, placement

    m = registry.get("artex").manifest
    assert m.compute.local is False and m.compute.machine is True
    # (A machine runs what was installed here, so this computer is one its platform list names.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    monkeypatch.setattr(resources, "list_resources", list)
    monkeypatch.setattr(placement, "any_ready", lambda: "needs a machine, and none is added")
    rows = entries_routes.compute_of(m)
    local, machine = rows[0], rows[1]
    assert local["id"] == "local" and local["available"] is False
    assert "runs on a machine you add" in local["why"].lower()
    assert machine["kind"] == "machine"
    assert "does not work on any connection" not in machine["why"]
    assert "needs a machine" in machine["why"]

