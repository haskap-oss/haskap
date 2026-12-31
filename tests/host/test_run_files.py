# tests/host/test_run_files.py
# Purpose: Checks that looking at a run needs no LangGraph: loading it takes most of a second and tens of megabytes on a
#   weak computer, and only running a workflow uses it.
# Used by: pytest (scripts/run_tests.py collects it).

import json
import subprocess
import sys


def test_describing_a_run_loads_no_langgraph(tmp_path):
    host = tmp_path / "host-1" / "host"
    host.mkdir(parents=True)
    (host / "run.json").write_text(json.dumps({"goal": "Mend it"}), encoding="utf-8")
    (host / "status.json").write_text(json.dumps({"status": "ended"}), encoding="utf-8")
    code = ("import sys\nfrom pathlib import Path\nfrom harness.host import runs\n"
            "got = runs.describe(Path(sys.argv[1]))\n"
            "print(got['state'], got['goal'], [m for m in ('langgraph', 'langchain_core') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code, str(host.parent)], capture_output=True, text=True, timeout=60,
                         check=False)
    assert out.stdout.strip() == "ended Mend it []", out.stderr
