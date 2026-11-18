# adapters/mermaid_cli_adapter/__init__.py
# Purpose: The adapter for Mermaid CLI (catalog_upstream/mermaid-cli, MIT), Mermaid's command-line
#   renderer, run as itself from its pinned npm release and dependency tree on the pinned
#   Node, drawing in the pinned Chrome Headless Shell (the same builds the playwright-test
#   entry pins): it renders Mermaid sources to SVG, PNG and PDF offline. It calls no model.
# Used by: harness.entries.registry (adapters/index.yaml lists "mermaid-cli").
