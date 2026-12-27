#!/usr/bin/env python3
# adapters/frontend_slides_adapter/shim/open_file.py
# Purpose: `open` for Frontend Slides' own scripts/export-pdf.sh in a run, which opens the PDF it
#   made on the person's screen: a run has none, so it says where the person finds it.
# Used by: the frontend-slides entry's runs (manifest pack.adapter_tools).

import sys

print(f"The person opens {' '.join(sys.argv[1:])} from the run's page.")
