#!/usr/bin/env python3
# adapters/docling_adapter/shim/haskap_docling_tesseract.py
# Purpose: `tesseract` in a run of Docling's agent mode (its --ocr-engine tesseract starts it): the
#   pinned Tesseract with its own libraries and language data, and nothing else changed.
# Used by: the docling entry's agent mode (manifest pack.adapter_tools).

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.prefix).parent / "tesseract" / "usr"
DATA = ROOT / "share" / "tesseract-ocr" / "5"
env = {**os.environ, "TESSDATA_PREFIX": os.environ.get("TESSDATA_PREFIX") or str(DATA / "tessdata")}
if sys.platform == "win32":
    # The Tesseract project's Windows build: its program and DLLs beside its data.
    raise SystemExit(subprocess.run([str(DATA / "tesseract.exe"), *sys.argv[1:]], env=env,
                                    check=False).returncode)
# (It finds its libraries beside it: no library path.)
os.execve(str(ROOT / "bin" / "tesseract"), ["tesseract", *sys.argv[1:]], env)
