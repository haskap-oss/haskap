# harness/cad/confined.py
# Purpose: Runs Haskap's CAD driver (and the model source it runs) on the CAD tools' Python, confined and bounded.
# Used by: harness.cad.check, harness.agents.cad_tools, harness.specialists.cad_viewer.
#
# A model's source is untrusted code, and the kernel may crash or grow on a broken body. The
# confined runner itself (Landlock, seccomp with no network, the driver's own limits, the wall
# time and output cap, the whole tree stopped at the end) moved to
# harness.runtime.confined_driver, which the documents driver and the voice engine run on too;
# every name of it is still read here (module __getattr__ forwards it, so a test that replaces
# one there replaces it for this module's callers too). What stays here is the CAD tools' own
# driver (cad_driver), which run and request use when no other driver is given.

from __future__ import annotations

import threading
from pathlib import Path

from harness.cad import runtime
from harness.runtime import confined_driver as _d

DRIVER = Path(__file__).resolve().with_name("driver.py")
# The names that moved to harness.runtime.confined_driver, read there whenever read here.
_MOVED = frozenset({"DEFAULT_LIMITS", "Driver", "Limits", "Result", "Unavailable", "_Capped",
                    "_environment", "_why", "hidden_places", "scope", "temp_places"})


# Returns: The harness.runtime.confined_driver name ``name`` (one of _MOVED), as it is there now.
# Errors: AttributeError for any other name.
def __getattr__(name: str):
    if name in _MOVED:
        return getattr(_d, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Returns: The CAD tools' driver on their own Python.
# Errors: Unavailable when the CAD tools are not installed.
def cad_driver() -> _d.Driver:
    from harness.cad.driver import RESULT_MARK

    rt = runtime.find()
    if rt is None:
        raise _d.Unavailable(runtime.preflight(probe=False)["detail"])
    return _d.Driver(files=((DRIVER, "haskap_cad_driver.py"),
                            (DRIVER.with_name("kernel.py"), "haskap_cad_kernel.py"),
                            (DRIVER.with_name("drawing.py"), "haskap_cad_drawing.py")),
                     python=rt.python, flags=("-I",),
                     shown=(rt.home, *([Path(rt.base_prefix)] if rt.base_prefix else [])),
                     mark=RESULT_MARK, name="cad")


# Runs the CAD driver (or driver, another one) confined (harness.runtime.confined_driver.run).
# Returns: A Result.
# Errors: Unavailable when the CAD tools are not installed (driver.unavailable says why for
#   another driver) or confinement is unavailable here (nothing runs); OSError through Popen.
def run(args: list[str], *, cwd: Path, writable: list[Path], readable: list[Path] = (),
        limits: _d.Limits = _d.DEFAULT_LIMITS, stdin: str = "",
        cancel: threading.Event | None = None, driver: _d.Driver | None = None) -> _d.Result:
    return _d.run(args, cwd=cwd, writable=writable, readable=readable, limits=limits,
                  stdin=stdin, cancel=cancel, driver=driver or cad_driver())


# Sends one request to the CAD driver (or driver, another one) and reads its answer
# (harness.runtime.confined_driver.request).
# Returns: The driver's answer dict with "run"; {"ok": False, "error", "run"} when it gave none.
# Errors: Unavailable through run.
def request(req: dict, *, cwd: Path, writable: list[Path], readable: list[Path] = (),
            limits: _d.Limits = _d.DEFAULT_LIMITS, cancel: threading.Event | None = None,
            driver: _d.Driver | None = None) -> dict:
    return _d.request(req, cwd=cwd, writable=writable, readable=readable, limits=limits,
                      cancel=cancel, driver=driver or cad_driver())
