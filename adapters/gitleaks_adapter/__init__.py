# adapters/gitleaks_adapter/__init__.py
# Purpose: The adapter for gitleaks (catalog_upstream/gitleaks, MIT), a secrets scanner run as itself
#   from its project's own pinned release: it scans the run's working copy, read-only,
#   with its own default rules, and writes what it finds as SARIF. It calls no model.
