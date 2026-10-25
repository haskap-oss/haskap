# tests/research_vision/test_search_permit_holds.py
# Purpose: Checks that a billed search is admitted only by a ledger that holds its cost
#   before it is sent; a ledger that can only report its room refuses it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.research import run as research_run
from harness.research import tools


# Builds a RunResearch, installs web_search for one call with ledger, and returns the
# permit function handed to the research tools.
def _permit(tmp_path, monkeypatch, ledger):
    got = {}
    monkeypatch.setattr(tools, "install", lambda setup: got.setdefault("setup", setup) and "h")
    rr = research_run.RunResearch(run_dir=tmp_path, roles={}, backend=None)
    rr.install(web=frozenset({"web_search"}), label="builder", stage="build", role="builder",
               ledger=ledger)
    return got["setup"].permit


# A ledger with room but no holds: two searches at once could both pass, so a billed search is
# refused (permit returns a reason); a free one is admitted.
def test_a_ledger_without_holds_refuses_a_billed_search(tmp_path, monkeypatch):
    # Reports plenty of room and holds nothing.
    class _RoomOnly:
        # Always $100 left in the run.
        def room(self, *, stage, call_id=""):
            return 100.0, "run"

    permit = _permit(tmp_path, monkeypatch, _RoomOnly())
    assert permit("web_search", 0.01)
    assert permit("web_search", 0.0) is None


# A ledger that holds: the search is admitted and its cost held under a search key.
def test_a_ledger_with_holds_admits_and_holds(tmp_path, monkeypatch):
    holds = []

    # Records each hold and admits it.
    class _Holding:
        # Holds usd under key; "" admits.
        def hold_extra(self, *, key, call_id, stage, usd):
            holds.append((key, usd))
            return ""

    permit = _permit(tmp_path, monkeypatch, _Holding())
    assert permit("web_search", 0.01) is None
    assert [u for _k, u in holds] == [0.01]
