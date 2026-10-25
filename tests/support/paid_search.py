# tests/support/paid_search.py
# Purpose: Approves a paid search backend as a run approves it, for tests of what a search sends and costs.
# Used by: tests/research_vision/test_research_search.py, tests/research_vision/test_research_tools.py,
#   tests/research_vision/test_research_in_run.py.
# What decides whether a paid search may be sent is tested in tests/spending/test_dispatch_gate.py.

from __future__ import annotations


# Turns paid search on in the saved search settings (Settings, Web search) and gives `backend` a
# run authorization for paid search with 5.00 USD approved (harness.runtime.dispatch_gate).
# Returns: backend.
# Side effects: writes the search settings in the test's data directory.
def approve(backend):
    from harness.runtime import dispatch_gate
    from harness.runtime import search_settings as ss

    ss.save({"paid_enabled": True})
    backend.authorization = dispatch_gate.Authorization(paid_search=True, approved_usd=5.0)
    return backend
