# harness/context/__init__.py
# Purpose: Package for context and continuation across runtimes.
# Used by: harness.agents.sdk_stages, harness.delegation.handoff, harness.loop.calls,
#   harness.loop.engine, harness.runtime.proxy, and 5 other modules.

# What a worker is given (brief), what it may read of its own run's records
# (records_tool), what Haskap observes of a runtime's own context handling (observe),
# and what is checked before a run, a session or a model goes on from a checkpoint
# (continuity), and the project context shared between the conversations of a project: its
# items (project_sources), their derived local index (project_index) and the background
# indexer (project_indexer). Haskap's records are the authority; summaries, briefs, handoffs
# and the index are working aids built from them.
