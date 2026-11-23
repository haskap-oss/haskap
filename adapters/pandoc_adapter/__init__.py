# adapters/pandoc_adapter/__init__.py
# Purpose: The adapter for pandoc (catalog_upstream/pandoc, GPL-2.0-or-later), a document
#   converter run as itself from its project's own pinned release build: it turns the working
#   copy's Markdown (or a file the task names) into a Word document, a self-contained HTML
#   page or an EPUB book, read-only, in pandoc's own sandbox mode (no file is read but the
#   inputs, nothing is fetched, no filter runs). It calls no model.
