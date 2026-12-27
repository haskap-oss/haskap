#!/usr/bin/env python3
# adapters/docling_adapter/shim/haskap_docling_tools_command.py
# Purpose: `docling-tools` in a run of Docling's agent mode: its own command, unmodified, whichn#   fetches a further model into the run's models folder (haskap_docling_tool.py).
# Used by: the docling entry's agent mode (manifest pack.adapter_tools).

from haskap_docling_tool import run

run("docling-tools", "docling.cli.tools")
