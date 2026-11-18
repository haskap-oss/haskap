# adapters/docling_adapter/__init__.py
# Purpose: The adapter for Docling (catalog_upstream/docling, MIT), which converts documents to Markdown
#   and structured JSON: its manifest, its runner (runner.py) and the small program that
#   converts a folder through its documented Python API inside its jail
#   (shim/haskap_docling_convert.py).
# Used by: nothing imports it: harness.entries.run loads runner.py from its file.
