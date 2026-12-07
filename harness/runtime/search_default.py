# harness/runtime/search_default.py
# Purpose: Reads and saves the preferred fallback search connection for new runs.
# Used by: harness.ui.server.
# The fallback (Settings > Web search) is stored as the "fallback" value of
# harness.runtime.search_settings. The UI server puts it into a new run's search_default
# parameter while that connection can be selected; it serves only an agent whose own
# subscription cannot search. Only a subscription route can be the fallback: paid Kimi
# Platform search is refused here and is chosen per run, where the run's API spending cap
# is set. Reading or saving sends nothing to any provider and starts no search.

from __future__ import annotations


# Returns the saved fallback connection id ("" for Automatic: each agent's own connection).
# Inside a run's sandbox this is the value handed in by its supervisor (search_settings.current).
def current() -> str:
    from harness.runtime import search_settings

    return search_settings.current().fallback


