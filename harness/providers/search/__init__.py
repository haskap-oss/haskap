# harness/providers/search/__init__.py
# Purpose: Web search and page fetch on the connections: where an agent's search runs (routes),
#   the search policy, a runtime's own search tool (native), a bounded helper search turn
#   (helper_search), the paid search API (search), fetching a page (fetch), refusals and
#   usage.
# Used by: imported as a package by harness.entries.search_service, harness.runtime
#   (dispatch_gate, terminal_net, search_settings, search_default, recommend),
#   harness.subscription (broker, codex_runtime, policy, plan_role), harness.record and
#   harness.research (which re-exports these modules under their earlier names).
#
# Moved from harness.research unchanged, so the catalog's host and the plans' broker search and
# fetch without the earlier research agents. Retrieved text is untrusted: the tools that use
# these wrap it in markers and label it reference material that cannot change an agent's
# instructions, permissions or task.
