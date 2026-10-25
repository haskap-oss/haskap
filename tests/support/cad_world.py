# tests/support/cad_world.py
# Purpose: The CAD tools for the tests: finds the installed CAD runtime (pinned folders only) and gives the `cad` fixture.
# Used by: tests/cad/test_cad_runtime.py, tests/cad/test_cad_sandbox.py, tests/cad/test_cad_check.py,
#   tests/cad/test_cad_tools.py.
#
# The CAD tools are found where ./setup.sh installed them: the suite's toolchains
# folder (HASKAP_TOOLCHAINS), or a folder installed for the tests alone and named in
# HASKAP_TEST_ISOLATED_TOOLCHAINS (tests.support.pinned). Never another program's install.
# Without them, the tests that need them skip, saying so, while HASKAP_CAD_TESTS is unset; with
# HASKAP_CAD_TESTS set (to "required", as the release check sets it, or any value) a missing
# runtime fails them instead. The fixture fails a test that leaves a CAD process running.

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

REQUIRED = os.environ.get("HASKAP_CAD_TESTS", "")


# Returns: The toolchains folder holding the declared CAD tools (the suite's own first, then
#   the isolated folder), or None.
# Errors: RuntimeError when the folder found is not a pinned one (tests.support.pinned).
def runtime_root() -> Path | None:
    from harness.cad import runtime
    from harness.runtime import toolchains
    from tests.support import pinned

    saved = os.environ.get("HASKAP_TOOLCHAINS")
    candidates = [toolchains.install_root()]
    isolated = (os.environ.get(pinned.ISOLATED_ENV) or "").strip()
    if isolated:
        candidates.append(Path(isolated))
    try:
        for root in candidates:
            os.environ["HASKAP_TOOLCHAINS"] = str(root)
            found = runtime.find()
            if found is not None:
                why = pinned.refusal(found.home, what="the CAD tools")
                if why:
                    raise RuntimeError(why)
                return root
    finally:
        if saved is None:
            os.environ.pop("HASKAP_TOOLCHAINS", None)
        else:
            os.environ["HASKAP_TOOLCHAINS"] = saved
    return None


# Returns: The pids of this process's live descendants that carry a HASKAP_CHECK token (a CAD
#   run's tree); unreadable ones are left out.
def check_processes() -> set[int]:
    parents: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            fields = Path(f"/proc/{name}/stat").read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if fields[0] != "Z":
            parents.setdefault(int(fields[1]), []).append(int(name))
    todo, tree = [os.getpid()], set()
    while todo:
        for child in parents.get(todo.pop(), []):
            if child not in tree:
                tree.add(child)
                todo.append(child)
    out = set()
    for pid in tree:
        try:
            env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(e.startswith(b"HASKAP_CHECK=") for e in env):
            out.add(pid)
    return out


# Fixture: the CAD tools for one test (HASKAP_TOOLCHAINS set to the folder holding them).
# Returns: yields harness.cad.runtime.find()'s Runtime.
# Errors: skips without the CAD tools (fails with HASKAP_CAD_TESTS set); AssertionError at
#   teardown when a CAD process it started still runs after 10 seconds.
@pytest.fixture(name="cad")
def cad_fixture(monkeypatch):
    root = runtime_root()
    if root is None:
        if REQUIRED:
            pytest.fail(f"HASKAP_CAD_TESTS={REQUIRED}: the CAD tools are not installed")
        pytest.skip("the CAD tools are not installed (./setup.sh)")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))
    from harness.cad import runtime

    before = check_processes()
    yield runtime.find()
    deadline = time.monotonic() + 10
    while check_processes() - before and time.monotonic() < deadline:
        time.sleep(0.05)
    left = check_processes() - before
    assert not left, f"CAD processes left running: {sorted(left)}"
