# tests/support/kimi_fixture.py
# Purpose: Kimi sign-in for the tests: a stand-in Kimi account and the stand-in (or pinned) Kimi Code CLI run by Haskap.
# Used by: tests/conftest.py (registers the kimi fixture), tests/support/planner_world.py,
#   tests/subscriptions/test_kimi_runtime.py, tests/delegation/test_delegation_routes.py,
#   tests/journeys/test_prelive_routes.py and 28 other test modules.
# The account is tests.support.kimi_world; the CLI is tests.support.kimi_cli_standin (STANDIN), or
# the pinned CLI itself, run by Haskap's own kimi_server and kimi_runtime. Nothing leaves this
# machine: the account is on 127.0.0.1, the CLI is told so with its own variables, and Haskap refuses
# to start the real CLI in a local-only process unless both point at 127.0.0.1. The `kimi` fixture
# fails the test when a process Haskap started is still running at the end.

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.support.kimi_world import KimiWorld

STANDIN = Path(__file__).resolve().with_name("kimi_cli_standin.py")


# The pinned Kimi Code CLI found under the toolchains root, or None.
# Errors: through pinned.check_found when its files resolve outside the pinned installation.
def real_cli() -> dict | None:
    from harness.runtime import toolchains
    from tests.support import pinned

    found = toolchains.kimi_code()
    # From the pinned installation only, links resolved (tests.support.pinned).
    pinned.check_found(found, toolchains.root(), "Kimi Code")
    return found


# A skip mark for tests that need the pinned Kimi Code CLI.
# Errors: RuntimeError instead of a skip when HASKAP_KIMI_TESTS=required (make test-browser).
def needs_real_cli():
    missing = real_cli() is None
    if missing and os.environ.get("HASKAP_KIMI_TESTS") == "required":
        raise RuntimeError("HASKAP_KIMI_TESTS=required, and the pinned Kimi Code CLI is not "
                           "installed: run ./setup.sh install kimi-code")
    return pytest.mark.skipif(missing, reason="the pinned Kimi Code CLI is not installed "
                                              "(./setup.sh install kimi-code)")


# The processes below `pid` (default: this one) that run a Kimi Code CLI (the pinned one or the
# stand-in) or its sandbox; zombies left out.
def descendants(pid: int | None = None) -> set[int]:
    from harness.subscription import kimi_server

    out = set()
    for p in kimi_server.tree(pid or os.getpid()) - {pid or os.getpid()}:
        try:
            cmd = Path(f"/proc/{p}/cmdline").read_bytes().replace(b"\0", b" ")
        except OSError:
            continue
        if b"kimi" in cmd and kimi_server._state_of(p) not in ("Z", ""):
            out.add(p)
    return out


# Resets kimi_server's and kimi_signin's in-process state as a fresh process has it.
def reset_state() -> None:
    from harness.subscription import kimi_server, kimi_signin

    kimi_server._validated.clear()
    kimi_server._holds.clear()
    kimi_signin._attempt.clear()


# Fixture (function scope): a stand-in Kimi account and the stand-in CLI, in local-only mode.
# Returns: yields an object with `world` (the account), `switches` (the CLI's switch folder),
#   `real()` (switches to the pinned CLI) and `sign_in(region)`.
# Errors: AssertionError at teardown when processes it started are still running after 10 seconds.
@pytest.fixture
def kimi(monkeypatch, tmp_path):
    from harness.subscription import kimi_server

    before = descendants()
    world = KimiWorld()
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv(kimi_server.STANDIN_ENV, str(STANDIN))
    monkeypatch.setenv("HASKAP_KIMI_STANDIN_SWITCHES", str(tmp_path / "kimi-switches"))
    reset_state()

    # A plain holder for the fixture's attributes.
    class K:
        pass

    k = K()
    k.world, k.switches = world, tmp_path / "kimi-switches"
    k.switches.mkdir()

    # Makes Haskap start the pinned CLI instead of the stand-in.
    def real():
        monkeypatch.delenv(kimi_server.STANDIN_ENV)

    k.real = real
    k.sign_in = lambda region="global": sign_in(world, region)
    try:
        yield k
    finally:
        kimi_server.stop()
        reset_state()
        world.close()
        deadline = time.monotonic() + 10
        while descendants() - before and time.monotonic() < deadline:
            time.sleep(0.05)
        left = descendants() - before
        assert not left, f"processes left running: {sorted(left)}"


# Signs in as a person does: Continue with Kimi, then approve on Kimi's page (the stand-in's).
# Returns: the authenticated sign-in view.
# Errors: AssertionError when the flow does not start, the code is not waiting, the sign-in ends
#   otherwise, or it does not finish within 30 s.
def sign_in(world: KimiWorld, region: str = "global") -> dict:
    from harness.subscription import kimi_signin

    a = kimi_signin.start(region)
    assert a["status"] == "pending", a
    assert world.approve(a["user_code"])
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        v = kimi_signin.poll(a["id"])
        if v["status"] != "pending":
            assert v["status"] == "authenticated", v
            return v
        time.sleep(0.1)
    raise AssertionError("the sign-in did not finish")
