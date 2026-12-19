# adapters/ocrmypdf_adapter/shim/haskap_ocr_each.py
# Purpose: Runs OCRmyPDF's own command line (python -m ocrmypdf, unmodified) once for each of
#   several PDFs or images inside its jail, with the same options for each (its command line
#   takes one input), each written to searchable/<its path>.pdf with its text as
#   text/<its path>.txt (the text alone for --output-type none: no PDF written); and writes
#   ocr.json: each file's status (done, already-text, failed: its own exit code) and how many
#   words it read.
# Used by: adapters/ocrmypdf_adapter/runner.py, for a folder of several files.
#
#   python haskap_ocr_each.py PLAN.json
#   (PLAN: {"python", "options": [...], "files": [[source, relative path]...], "out", "pdf":
#   false when no PDF is written})
#
# Exit codes: 0 every file made searchable (or already text); 1 some failed; 6 every one
# already had text.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


# Returns: Its exit code (0, 1 or 6, as above).
def main(argv: list[str]) -> int:
    plan = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    out = Path(plan["out"])
    rows = []
    for src, rel in plan["files"]:
        stem = Path(rel).with_suffix("")
        pdf, text = out / "searchable" / f"{stem}.pdf", out / "text" / f"{stem}.txt"
        if plan.get("pdf", True):
            pdf.parent.mkdir(parents=True, exist_ok=True)
        else:
            # No PDF: the null device, or "-" on Windows (runner.NO_PDF says why).
            pdf = Path("-" if os.name == "nt" else os.devnull)
        text.parent.mkdir(parents=True, exist_ok=True)
        ran = subprocess.run([plan["python"], "-m", "ocrmypdf", *plan["options"], "--sidecar",
                              str(text), src, str(pdf)], stdin=subprocess.DEVNULL, check=False)
        status = {0: "done", 6: "already-text"}.get(ran.returncode, "failed")
        words = len(text.read_text(encoding="utf-8", errors="replace").split()) \
            if text.is_file() else 0
        rows.append({"file": rel, "status": status, "exit": ran.returncode, "words": words})
        print(f"{rel}: {status}", flush=True)
    (out / "ocr.json").write_text(json.dumps({"files": rows}, indent=1) + "\n",
                                  encoding="utf-8")
    if rows and all(r["status"] == "already-text" for r in rows):
        return 6
    return 0 if all(r["status"] != "failed" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
