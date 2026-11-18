# adapters/gpt_researcher_adapter/__init__.py
# Purpose: The adapter for GPT Researcher (catalog_upstream/gpt-researcher, Apache-2.0), a research agent:
#   its manifest, its runner (runner.py) and the retriever plugin it is configured to use
#   inside its jail (shim/haskap_gptr_retriever.py).
# Used by: nothing imports it: harness.entries.run loads runner.py from its file.
