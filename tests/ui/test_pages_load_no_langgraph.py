# tests/ui/test_pages_load_no_langgraph.py
# Purpose: Checks that the window's server answers what is looked at (the lists of chats and runs, a finished run, its
#   graph and what going back in it would do, the Catalog) without loading LangGraph: that takes most of a second and tens
#   of megabytes on a weak computer, and only running a workflow or asking Haskap to recall something uses it.
# Used by: pytest (scripts/run_tests.py collects it).

import subprocess
import sys
from pathlib import Path

from tests.support import host_records

CID, RUN = "planner-0123456789abcdef", "host-20261201-100000-abcdef"
LOOK = """
import sys, threading
from pathlib import Path
from harness.config import load_config
from harness.ui import server
from tests.support import signin

config, home = Path(sys.argv[1]), Path(sys.argv[2])
srv = server.serve(config=load_config(config, mode="trial").model_copy(update={"runs_root": home / "runs"}),
                   config_path=config, tickets_root=home / "tickets", port=0)
srv.RequestHandlerClass.state.host_runs_root = home / "host-runs"
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
session = signin.owner_session(base)
for path in sys.argv[3:]:
    status, got, _ = signin.call(base, path, session=session)
    print(path, status, [m for m in ("langgraph", "langchain_core") if m in sys.modules])
"""


def test_looking_at_things_loads_no_langgraph(tmp_path):
    report = host_records.finished("report", {"report": ("document", "report.md", "Done.")})
    host_records.write_run(tmp_path / "host-runs", RUN, conversation=CID, evs=(report,), files={"report.md": "Done."},
                           status={"status": "ended", "outcome": "completed"})
    host_records.planner(CID, (RUN,))
    # (That run kept no copies to go back with, which is said once its records are read.)
    paths = ["/api/conversations", "/api/entry-runs", f"/api/entry-runs/{RUN}", f"/api/entry-runs/{RUN}/graph",
             f"/api/entry-runs/{RUN}/back?step=report", "/api/catalog"]
    root = Path(__file__).resolve().parents[2]
    out = subprocess.run([sys.executable, "-c", LOOK, str(root / "config/pipeline.yaml"), str(tmp_path), *paths],
                         capture_output=True, text=True, timeout=120, check=False, cwd=root)
    assert out.stdout.splitlines() == [f"{p} {409 if '/back' in p else 200} []" for p in paths], \
        out.stderr
