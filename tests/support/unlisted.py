# tests/support/unlisted.py
# Purpose: Lets an adapter that adapters/index.yaml no longer lists be tested as it was: its
#   manifest loaded by registry.load_one, and, for one test, the registry answering for it as
#   for a listed entry, so its own runs, checks and launches are exercised unchanged.
# Used by: tests/entries/test_zipline_reloaded_adapter.py,
#   tests/entries/test_tradingagents_adapter.py, tests/entries/test_batch3_packs.py,
#   tests/entries/test_remote_entries.py, tests/entries/test_gastown_adapter.py,
#   tests/entries/test_meter_service.py, tests/entries/test_orchestrator_wrappers_sealed.py.
#
# Unlisted (adapters kept, not in the catalog): finance is not Haskap's; Gas Town does not
# work on the ChatGPT plan (adapters/index.yaml).

from __future__ import annotations

import pytest

from harness.entries import registry

UNLISTED = ("knowledge-work-finance", "knowledge-work-legal", "tradingagents",
            "zipline-reloaded", "gastown")


# Returns: The entry ``entry_id`` (listed or not), or None when it does not load.
def entry(entry_id: str):
    try:
        return registry.load_one(entry_id)
    except ValueError:
        return None


# For the test's duration, registry.entries() and registry.get() (with no base) also answer
# for ``ids``, each loaded by registry.load_one.
def list_for_test(monkeypatch: pytest.MonkeyPatch, *ids: str) -> None:
    real = registry._checkout_entries()
    extra = tuple((i, registry.load_one(i)) for i in ids if i not in dict(real))
    monkeypatch.setattr(registry, "_checkout_entries", lambda: real + extra)
