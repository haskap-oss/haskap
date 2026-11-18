# adapters/ppt_master_adapter/__init__.py
# Purpose: The adapter for ppt-master (catalog_upstream/ppt-master, MIT), a skill pack that brings its
#   own Python environment: its presentation skill run on a host agent (Claude Code or Codex),
#   whose scripts turn the slides it writes as SVG into a native PowerPoint deck, with the
#   pinned packages they need on the host's PATH as `python3`.
# Used by: harness.entries.registry (this folder is the entry's adapter).
