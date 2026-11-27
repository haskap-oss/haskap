# adapters/gemini_cli_adapter/__init__.py
# Purpose: The adapter for Gemini CLI (catalog_upstream/gemini-cli, Apache-2.0), Google's
#   terminal coding agent, run as itself from its pinned npm release: its own tools, every shell
#   command checked by Haskap through a BeforeTool hook in its system settings, its Gemini API
#   client answered by Haskap's proxy on every connection.
# Used by: harness.entries.registry (adapters/index.yaml lists "gemini-cli").
