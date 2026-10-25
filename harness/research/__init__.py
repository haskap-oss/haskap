# harness/research/__init__.py
# Purpose: Agents' online research: web search, page fetch, routes and records.
# Used by: imported as a package by harness.agents.sdk_stages, harness.agents.spec, harness.cli,
#   harness.loop.engine, harness.ui.server and 33 other modules.

# Where an agent's search runs is one record (routes): its own subscription runtime's
# search tool, a bounded helper turn on a separately selected subscription
# (helper_search), or, only when selected, the paid Kimi Platform search (search).
# Haskap's web_search and fetch_url tools (tools) run in the harness process, not in
# the agent's sandbox, so the network rules for reading a page (fetch) are the
# harness's own and the agent cannot widen them. The tools append what they returned,
# and every attempt they refused, to the run's research.jsonl (records).
# Retrieved text is untrusted: the tools wrap it in markers and label it reference
# material that cannot change an agent's instructions, permissions or task.
# Which roles get the tools, and how a search is charged to the run, is decided where
# roles are built; this package registers no tool for every agent.
