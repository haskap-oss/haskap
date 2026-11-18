# adapters/mlt_adapter/__init__.py
# Purpose: The adapter for MLT (catalog_upstream/mlt, LGPL-2.1), a pack that gives a host agent MLT's
#   `melt`, with its FFmpeg and ffprobe, run on MLT's own pinned image through Haskap's
#   container engine: the host writes the edit as an MLT XML project and melt renders it.
# Used by: harness.entries.registry (this folder is the entry's adapter).
