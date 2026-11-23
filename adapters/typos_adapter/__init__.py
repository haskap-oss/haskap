# adapters/typos_adapter/__init__.py
# Purpose: The adapter for typos (catalog_upstream/typos, MIT OR Apache-2.0), a source code
#   spell checker run as itself from its project's own pinned release build: it checks the
#   words and file names of the working copy, read-only, and writes what it finds as SARIF.
#   It calls no model.
