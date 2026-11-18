# adapters/graphviz_adapter/__init__.py
# Purpose: The adapter for Graphviz (catalog_upstream/graphviz, EPL-2.0), the graph layout and drawing
#   tools, run as itself from its project's own pinned build: its dot program renders DOT
#   sources to SVG, PNG and PDF offline, with every layout engine it ships. It calls no
#   model.
# Used by: harness.entries.registry (adapters/index.yaml lists "graphviz").
