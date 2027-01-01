# tests/ui/test_pages_load_no_langgraph.py
# Purpose: Checks that the window's server starts and answers what is looked at (the lists of chats and runs, a finished
#   run, its graph and what going back in it would do, the Catalog) without loading LangGraph, that takes most of a second
#   and tens of megabytes on a weak computer and that only running a workflow or asking Haskap to recall something uses,
#   nor pydantic, that is used only to say what is wrong with a document, nor Pillow, that only an agent's picture needs,
#   nor asyncio, that only a run's own services need;
#   and that a command loads what it needs itself, not the other commands' modules; and that while something in the server
#   calculates, a page waits for its turn a fifth of the time Python has others wait.
# Used by: pytest (scripts/run_tests.py collects it).

import os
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
LARGE = ("langgraph", "langchain_core", "pydantic", "pydantic_core", "PIL", "asyncio")
print("at rest", [m for m in (*LARGE, "yaml", "harness.machines.kvm_vm", "harness.machines.windows_vm") if m in sys.modules])
for path in sys.argv[3:]:
    status, got, _ = signin.call(base, path, session=session)
    print(path, status, [m for m in LARGE if m in sys.modules])
"""


def test_looking_at_things_loads_neither_langgraph_nor_pydantic(tmp_path):
    report = host_records.finished("report", {"report": ("document", "report.md", "Done.")})
    host_records.write_run(tmp_path / "host-runs", RUN, conversation=CID, evs=(report,), files={"report.md": "Done."},
                           status={"status": "ended", "outcome": "completed"})
    host_records.planner(CID, (RUN,))
    # (That run kept no copies to go back with, which is said once its records are read.)
    paths = ["/", "/favicon.ico", "/api/conversations", "/api/entry-runs", f"/api/entry-runs/{RUN}", f"/api/entry-runs/{RUN}/graph",
             f"/api/entry-runs/{RUN}/back?step=report", "/api/catalog", "/api/catalog/codex",
             "/api/entry-setup?entry=codex"]
    root = Path(__file__).resolve().parents[2]
    out = subprocess.run([sys.executable, "-c", LOOK, str(root / "config/pipeline.yaml"), str(tmp_path), *paths],
                         capture_output=True, text=True, timeout=120, check=False, cwd=root)
    assert out.stdout.splitlines() == ["at rest []", *(f"{p} {409 if '/back' in p else 200} []" for p in paths)], \
        out.stderr


# The window's own command is made without the modules of the others, which each still answer to their names.
def test_a_command_line_loads_its_own_command_alone():
    code = """
import sys
from harness import cli
quick = cli.build_parser(["ui", "--port", "1"]).parse_args(["ui", "--port", "1"])
print(quick.port, quick.func.__name__, [m for m, _ in cli._ELSEWHERE.values() if m in sys.modules])
def names(parser):
    return set(parser._subparsers._group_actions[0].choices)
for name in cli._ELSEWHERE:
    assert name in names(cli.build_parser([name])), name
for line in ([], ["no-such-command"], ["--help"], ["ui", "--help"]):
    assert names(cli.build_parser(line)) == names(cli.build_parser()) >= {*cli._ELSEWHERE, "ui", "entries"}, line
"""
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False,
                         cwd=Path(__file__).resolve().parents[2])
    assert (out.returncode, out.stdout) == (0, "1 cmd_ui []\n"), out.stderr


# The window's own command has its threads take turns more often than Python does by itself, once it serves.
def test_the_server_has_its_threads_take_turns_often(tmp_path):
    code = """
import sys
from harness import cli
from harness.ui import server

class Serves:
    server_address = ("127.0.0.1", 1)
    def serve_forever(self):
        print("turns of", sys.getswitchinterval())
    def server_close(self):
        pass

server.serve = lambda **_: Serves()
sys.exit(cli.main(["ui", "--port", "0"]))
"""
    root = Path(__file__).resolve().parents[2]
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False, cwd=root,
                         env={**os.environ, "HASKAP_HOME": str(tmp_path / "home")})
    assert out.returncode == 0 and "turns of 0.001" in out.stdout.splitlines(), out.stdout + out.stderr
