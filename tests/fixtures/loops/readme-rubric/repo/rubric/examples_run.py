"""Mechanical criterion `examples`: every ```sh block in README.md whose lines
start with `python greet.py` runs and prints what the block's `# ->` comment says.
Writes {"examples": 0..10} to $HASKAP_OUT/metrics.json (0 when there are none)."""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
blocks = re.findall(r"```sh\n(.*?)```", (ROOT / "README.md").read_text(encoding="utf-8"), re.DOTALL)
cases = []
for b in blocks:
    lines = [x for x in b.splitlines() if x.strip()]
    cmd = next((x for x in lines if x.startswith("python greet.py")), None)
    want = [x.split("# ->", 1)[1].strip() for x in lines if x.startswith("# ->")]
    if cmd:
        cases.append((cmd, want))
ok = 0
for cmd, want in cases:
    argv = shlex.split(cmd)[2:]
    got = subprocess.run([sys.executable, str(ROOT / "greet.py"), *argv], capture_output=True,
                         text=True)
    if got.returncode == 0 and got.stdout.splitlines() == want:
        ok += 1
score = round(10 * ok / len(cases), 2) if cases else 0.0
out = Path(os.environ.get("HASKAP_OUT") or ".")
out.mkdir(parents=True, exist_ok=True)
(out / "metrics.json").write_text(json.dumps({"examples": score}) + "\n", encoding="utf-8")
