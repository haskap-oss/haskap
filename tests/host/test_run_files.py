# tests/host/test_run_files.py
# Purpose: Checks that looking at a run needs no LangGraph: loading it takes most of a second and tens of megabytes on a
#   weak computer, and only running a workflow uses it; and that what is held of a run is never older than its files.
# Used by: pytest (scripts/run_tests.py collects it).

import json
import subprocess
import sys
import time

from harness.host import runs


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


def test_a_run_is_listed_as_its_files_are_now_however_they_were_written(tmp_path):
    host = tmp_path / "host-1" / "host"
    host.mkdir(parents=True)
    status = host / "status.json"
    (host / "run.json").write_text('{"goal": "Mend it", "started": "2026-12-01T10:00:00+00:00"}', encoding="utf-8")
    # Text of one length each time, written over the last and put in its place, at once and a while after.
    for wait in (0, 0.1):
        for said, state in (("ended ", "interrupted"), ("paused", "paused"), ("ended", "ended"), ("waitin", "interrupted")):
            for put in (status, host / "new"):
                put.write_text(json.dumps({"status": said, "reason": ""}).ljust(40), encoding="utf-8")
                put.replace(status)
                time.sleep(wait)
                assert [r["state"] for r in runs.list_runs(tmp_path)] == [state]
                assert runs.describe(host.parent)["status"]["status"] == said
    status.unlink()
    assert runs.describe(host.parent)["status"] == {}
    (host / "run.json").unlink()
    assert runs.describe(host.parent) is None and runs.list_runs(tmp_path) == []
