#!/usr/bin/env python3
# adapters/shinka_evolve_adapter/shim/shinka_visualize.py
# Purpose: `shinka_visualize` in a run of ShinkaEvolve's agent mode (haskap_shinka_tool.py).
# Used by: the shinka-evolve entry's agent mode (manifest pack.adapter_tools).

from haskap_shinka_tool import run

run("shinka_visualize", "shinka.webui.visualization")
