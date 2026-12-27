# adapters/docling_adapter/shim/haskap_docling_tool.py
# Purpose: What the `docling` and `docling-tools` commands and the MCP server of
#   Docling's agent mode share: where its pinned installation is, and a models folder of the
#   run's own (Docling's documented DOCLING_ARTIFACTS_PATH, at the place `docling-tools models
#   download` writes to by default) holding links to the pinned models, so Docling finds them
#   and a model fetched in the run lands beside them. Docling itself runs unmodified.
# Used by: haskap_docling_command.py, haskap_docling_tools_command.py and haskap_docling_mcp.py beside it,
#   tests/entries/test_docling_skill.py.

import importlib
import os
import sys
from pathlib import Path

# The pinned installation: its main environment's Python runs these.
INSTALL = Path(sys.prefix).parent


# Returns: The run's models folder, each pinned model's file a link in it (made once: a file
#   already there, fetched in the run or linked before, stays).
# Input: ``install``, the installation; ``home``, the run's home.
def models(install, home):
    pinned, here = install / "models", home / ".cache" / "docling" / "models"
    for f in sorted(pinned.rglob("*")):
        if not f.is_file():
            continue
        to = here / f.relative_to(pinned)
        to.parent.mkdir(parents=True, exist_ok=True)
        try:
            to.symlink_to(f)
        except FileExistsError:
            pass    # (linked by another command of the run, or the run's own)
    return here


# Sets what Docling reads in a run: its models folder and Tesseract's language data.
def settings():
    home = Path(os.environ.get("HOME") or Path.home())
    os.environ["DOCLING_ARTIFACTS_PATH"] = str(models(INSTALL, home))
    os.environ.setdefault("TESSDATA_PREFIX",
                          str(INSTALL / "tesseract/usr/share/tesseract-ocr/5/tessdata"))


# Runs Docling's own command ``module`` as ``name``.
def run(name, module):
    settings()
    sys.argv[0] = name
    raise SystemExit(importlib.import_module(module).app())
