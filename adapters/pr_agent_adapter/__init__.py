# adapters/pr_agent_adapter/__init__.py
# Purpose: The adapter for pr-agent (catalog_upstream/pr-agent, MIT), run unmodified in its documented
#   plain-diff mode on the run's change: it reviews or describes it with the run's model and
#   writes its result to files, never to a code host (Haskap publishes).
# Used by: harness.entries.registry (this folder is the entry's adapter).
