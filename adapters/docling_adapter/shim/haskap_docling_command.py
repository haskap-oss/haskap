#!/usr/bin/env python3
# adapters/docling_adapter/shim/haskap_docling_command.py
# Purpose: `docling` in a run of Docling's agent mode: its own command line, unmodified, on its
#   pinned models (haskap_docling_tool.py); `docling convert-remote` sends to the person's own Docling
#   Serve server through Haskap, which asks them first (haskap_docling_service.py).
# Used by: the docling entry's agent mode (manifest pack.adapter_tools).

import os
import sys

from haskap_docling_tool import run

if "convert-remote" in sys.argv[1:]:
    if any(a.split("=")[0] in ("--service-url", "--api-key") for a in sys.argv):
        raise SystemExit("The server and its key are the person's, connected on Docling's page in "
                         "Haskap (Docling Serve): leave --service-url and --api-key out.")
    # (Its main module first: each of the two imports the other.)
    import docling.cli.main
    import docling.cli.remote
    from haskap_docling_service import Relay

    docling.cli.remote.DoclingServiceClient = Relay
    # (Its command wants an address; the real one is the sender's alone.)
    os.environ["DOCLING_SERVICE_URL"] = "http://docling-serve"

run("docling", "docling.cli.main")
