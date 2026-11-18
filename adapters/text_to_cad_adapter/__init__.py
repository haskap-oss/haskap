# adapters/text_to_cad_adapter/__init__.py
# Purpose: The adapter for text-to-cad (catalog_upstream/text-to-cad, MIT), a skill pack that brings an
#   engine: its CAD skill run on a host agent (Claude Code or Codex) with its `cad` command and
#   warm CAD server (build123d on OpenCASCADE) and its MCP transport, from a hash-locked
#   Python environment instead of its own `curl ... | sh` setup, which Haskap refuses.
# Used by: harness.entries.registry (this folder is the entry's adapter).
