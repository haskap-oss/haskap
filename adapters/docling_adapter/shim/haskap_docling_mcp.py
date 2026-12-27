# adapters/docling_adapter/shim/haskap_docling_mcp.py
# Purpose: Docling's MCP server (docling-mcp, unmodified, in the installation's "mcp" layer) in a
#   run of its agent mode, over stdio: its conversions made here by the pinned Docling on the run's
#   models folder (haskap_docling_tool.py), and the documents it saves in the run's own cache
#   folder. Its settings are the manifest's (pack.mcp).
# Used by: the docling entry's agent mode (manifest pack.mcp).

import os
import sys
from pathlib import Path

from haskap_docling_tool import run, settings

settings()
os.environ["CACHE_DIR"] = str(Path(os.environ["DOCLING_ARTIFACTS_PATH"]).parent / "mcp")
sys.argv[1:] = ["--transport", "stdio", "conversion", "generation", "manipulation"]
run("docling-mcp-server", "docling_mcp.servers.mcp_server")
