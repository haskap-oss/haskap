# adapters/axe_core_adapter/__init__.py
# Purpose: The adapter for axe-core (catalog_upstream/axe-core, MPL-2.0), Deque's accessibility rules
#   engine, run unmodified in the pinned Chrome Headless Shell through Puppeteer: it checks
#   the pages of the working copy (or of the results it is given) and writes its findings as
#   SARIF 2.1.0, so it can act as a check. It calls no model.
# Used by: harness.entries.registry (this folder is the entry's adapter).
