# adapters/lychee_adapter/__init__.py
# Purpose: The adapter for lychee (catalog_upstream/lychee, Apache-2.0 OR MIT), a link checker run as
#   itself from its project's own pinned release build in its offline mode: it checks every
#   link between the working copy's own files (Markdown, HTML and others), read-only,
#   including links to headings, and writes what it finds as JSON. It calls no model.
