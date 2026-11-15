# harness/documents/confined.py
# Purpose: Runs the documents driver confined and bounded, on Haskap's confined runner (harness.runtime.confined_driver), as the CAD tools' runs are.
# Used by: harness.agents.document_tools, tests/documents/.
#
# Each request is one new process tree on the interpreter Haskap runs on, isolated and without
# site packages (-I -S), started through harness.runtime.confined_driver.run: Landlock (it writes only
# its own scratch folder and the folders the caller names; it reads nothing of Haskap's data,
# settings, the home folder, /tmp or other agents' places, sandbox.agent_scope), seccomp with
# no network, the driver's own CPU, memory, file size and process limits, a wall time and
# output cap here, and the whole tree stopped at the end or on cancellation. The files it may
# read are the ones the caller names (readable) besides its working folder; the document
# readers' folder is shown only when they are installed.

from __future__ import annotations

import sys
import threading
from pathlib import Path

from harness.documents import runtime
from harness.runtime import confined_driver as _confined
from harness.runtime.confined_driver import (  # noqa: F401 - the callers' names
    Limits,
    Unavailable,
)

HERE = Path(__file__).resolve().parent
RESULT_MARK = "HASKAP_DOC_RESULT "
# The bounds of one request: reading a document, a query, a chart.
LIMITS = Limits(cpu_seconds=60, memory_mb=2048, wall_seconds=90.0, output_bytes=2_000_000,
                file_mb=64)


# Returns: The documents driver (driver.py with charts.py beside it) on Haskap's interpreter.
def driver() -> _confined.Driver:
    rt = runtime.find()
    return _confined.Driver(
        files=((HERE / "driver.py", "haskap_doc_driver.py"),
               (HERE / "charts.py", "haskap_doc_charts.py")),
        python=Path(sys.executable), flags=("-I", "-S", "-B"),
        shown=(rt.home,) if rt is not None else (), mark=RESULT_MARK, name="documents")


# Sends one request to the documents driver.
# Inputs: req is the driver's request; cwd its working folder (read only unless in writable);
#   writable the only folders it may change besides its scratch; readable further folders it
#   may read; cancel stops it.
# Returns: The driver's answer, with "run": {"stopped", "seconds", "code", "said"}; {"ok": False,
#   "error"} when it gave none (stopped at a limit, crashed, cancelled).
# Errors: Unavailable when confinement is unavailable here (nothing runs).
def request(req: dict, *, cwd: Path, writable: list[Path] = (), readable: list[Path] = (),
            limits: Limits = LIMITS, cancel: threading.Event | None = None) -> dict:
    d = driver()
    rt = runtime.find()
    if req.get("op") == "read" and rt is not None:
        req = {**req, "readers": str(rt.readers)}
    return _confined.request(req, cwd=cwd, writable=list(writable), readable=list(readable),
                             limits=limits, cancel=cancel, driver=d)
