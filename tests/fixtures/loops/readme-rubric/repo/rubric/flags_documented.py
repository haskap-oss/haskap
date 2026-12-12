"""Mechanical criterion `completeness`: every --flag in `greet.py --help` is named
in README.md. Writes {"completeness": 0..10} to $HASKAP_OUT/metrics.json."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
helptext = subprocess.run([sys.executable, str(ROOT / "greet.py"), "--help"],
                          capture_output=True, text=True, check=True).stdout
flags = sorted(set(re.findall(r"--[a-z][a-z-]*", helptext)) - {"--help"})
readme = (ROOT / "README.md").read_text(encoding="utf-8")
documented = [f for f in flags if f in readme]
out = Path(os.environ.get("HASKAP_OUT") or ".")
out.mkdir(parents=True, exist_ok=True)
(out / "metrics.json").write_text(json.dumps(
    {"completeness": round(10 * len(documented) / len(flags), 2)}) + "\n", encoding="utf-8")
(out / "missing.json").write_text(json.dumps(sorted(set(flags) - set(documented))) + "\n", encoding="utf-8")
