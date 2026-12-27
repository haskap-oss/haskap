#!/usr/bin/env python3
# adapters/docling_adapter/shim/haskap_docling_command.py
# Purpose: `docling` in a run of Docling's agent mode: its own command line, unmodified, on itsn#   pinned models (haskap_docling_tool.py).
# Used by: the docling entry's agent mode (manifest pack.adapter_tools).

from haskap_docling_tool import run

run("docling", "docling.cli.main")
