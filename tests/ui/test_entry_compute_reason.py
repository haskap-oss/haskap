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

