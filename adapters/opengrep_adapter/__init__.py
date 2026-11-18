# adapters/opengrep_adapter/__init__.py
# Purpose: The adapter for opengrep (catalog_upstream/opengrep, LGPL-2.1-only), the open fork of Semgrep
#   Community Edition, run unmodified from its project's own pinned, signed release build:
#   it scans the run's working copy, read-only, with Haskap's own bundled rule set
#   (rules/haskap-security.yaml) and writes what it finds as SARIF. It calls no model.
