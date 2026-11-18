# adapters/lighthouse_ci_adapter/__init__.py
# Purpose: The adapter for Lighthouse CI (catalog_upstream/lighthouse-ci, Apache-2.0), Google's
#   Lighthouse in continuous integration, run unmodified on a static site in the pinned Chrome
#   Headless Shell: it measures each page's performance, accessibility, best practices and
#   SEO, asserts them against its own recommended preset, and writes the failed assertions as
#   SARIF 2.1.0, so it can act as a check. It calls no model.
# Used by: harness.entries.registry (this folder is the entry's adapter).
