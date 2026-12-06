# tests/support/claude_fixture.py
# Purpose: Sign in with Claude for the tests: the pinned Claude Code run by Haskap against the stand-in Anthropic.
# Used by: tests/conftest.py, tests/support/journey_world.py, tests/support/planner_world.py,
#   tests/support/glm_coding_fixture.py, tests/subscriptions/test_claude_run.py and 34 other
#   test modules.
# The pinned Claude Code itself is run by Haskap's own claude_code and claude_signin modules,
# against the stand-in Anthropic (tests.support.claude_standin). Nothing leaves this machine: the
# stand-in's proxy is the only way out of Claude Code's sandbox, and Haskap raises Unavailable
# instead of starting Claude Code in a local-only process with no stand-in set
# (harness.subscription.claude_code). The `claude` fixture fails the test when a Claude Code
# process it started is still running at the end.

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.support import procs
from tests.support.claude_standin import ClaudeWorld

REQUIRED = "HASKAP_CLAUDE_TESTS"


# Finds where ./setup.sh installed the pinned toolchains, as this process found them before any
# test moved its data directory (this module is imported with tests/conftest.py, before its
# pytest_configure names them). Only read.
# Order: toolchains.root() as this shell resolves it, then this checkout's default home, then the
# home's earlier data places, so a shell exporting scratch places (HASKAP_LAYOUT=xdg with XDG_*
# of its own) still finds them.
# Returns: the first candidate holding any toolchain, else toolchains.root().
# Errors: RuntimeError when that folder is not the pinned installation (tests.support.pinned).
def toolchains_root() -> Path:
    from harness.paths import default_home
    from harness.runtime import toolchains
    from harness.runtime.legacy_names import LEGACY
    from tests.support import pinned

    found = toolchains.root()
    candidates = [found, *([default_home() / "toolchains"] if default_home() else []),
                  *(Path.home() / ".local/share" / name / "toolchains" for name in ("haskap", LEGACY))]
    for root in candidates:
        if any(check(root / name) for name, check in toolchains._checks().values()):
            # Only the pinned installation (tests.support.pinned): never
            # another program's copy, named by HASKAP_TOOLCHAINS or linked.
            why = pinned.refusal(root)
            if why:
                raise RuntimeError(why)
            return root
    return found


_ROOT = toolchains_root()


# Finds the pinned Claude Code under the toolchains root (HASKAP_TOOLCHAINS set for the call only).
# Returns: toolchains.claude_code()'s result ({"binary", "home"}), or None when not installed.
# Errors: through pinned.check_found when its files resolve outside the pinned folder.
def real_claude() -> dict | None:
    from harness.runtime import toolchains
    from tests.support import pinned

    saved = os.environ.get("HASKAP_TOOLCHAINS")
    os.environ["HASKAP_TOOLCHAINS"] = str(_ROOT)
    try:
        found = toolchains.claude_code()
        # Its files in the pinned folder, links resolved (tests.support.pinned).
        pinned.check_found(found, _ROOT, "Claude Code")
        return found
    finally:
        if saved is None:
            os.environ.pop("HASKAP_TOOLCHAINS", None)
        else:
            os.environ["HASKAP_TOOLCHAINS"] = saved


# A skip mark for tests that need the pinned Claude Code.
# Returns: pytest.mark.skipif, skipping when it is not installed.
# Errors: RuntimeError instead of a skip when HASKAP_CLAUDE_TESTS=required (make test-browser).
def needs_claude():
    missing = real_claude() is None
    if missing and os.environ.get(REQUIRED) == "required":
        raise RuntimeError(f"{REQUIRED}=required, and the pinned Claude Code is not installed: "
                           "run ./setup.sh install claude-code")
    return pytest.mark.skipif(missing, reason="the pinned Claude Code is not installed "
                                              "(./setup.sh install claude-code)")


# The pids of Claude Code processes (or their sandboxes) below this process.
def running() -> set[int]:
    cmds = procs.commands()
    return {p for p in procs.descendants() if any("claude-code" in a for a in cmds.get(p, []))}


# Resets claude_signin's in-process state as a fresh process has it: stops its process and clears
# the attempt and output.
def reset_state() -> None:
    from harness.subscription import claude_signin as si

    with si._lock:
        si._stop_proc()
        si._attempt.clear()
        si._out.clear()


# Fixture (function scope): the stand-in Anthropic set for this process and what it starts, with
# the pinned Claude Code found where it is installed, in local-only mode.
# Returns: yields an object with `world` (the ClaudeWorld) and `sign_in()` (a person signing in).
# Errors: AssertionError at teardown when Claude Code processes it started are still running
#   after 10 seconds.
# Side effects: sets the stand-in's environment, HASKAP_LOCAL_ONLY and HASKAP_TOOLCHAINS.
@pytest.fixture
def claude(monkeypatch, tmp_path):
    before = running()
    world = ClaudeWorld(tmp_path / "claude-world")
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(_ROOT))
    reset_state()

    # A plain holder for the fixture's attributes.
    class C:
        pass

    c = C()
    c.world = world
    c.sign_in = lambda: sign_in(world)
    try:
        yield c
    finally:
        reset_state()
        world.close()
        deadline = time.monotonic() + 10
        while running() - before and time.monotonic() < deadline:
            time.sleep(0.05)
        left = running() - before
        assert not left, f"Claude Code processes left running: {sorted(left)}"


# Does what a person does on Anthropic's page (the stand-in's): opens the address shown,
# approves, and reads the code the page then shows.
# Returns: the code, HTML-unescaped.
# Errors: AssertionError when the page shows no code.
def code_from_page(world: ClaudeWorld, url: str) -> str:
    import html
    import re
    import urllib.parse
    import urllib.request

    query = urllib.parse.urlsplit(url).query
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(world.page + "/approve?" + query, timeout=15) as r:
        page = r.read().decode()
    m = re.search(r"<pre id='claude-code'>([^<]+)</pre>", page)
    assert m, page[:300]
    return html.unescape(m.group(1))


# Signs in as a person would: Claude Code's own `claude auth login --claudeai` in Haskap's
# directory for it, approval on the stand-in page, and the code pasted into Claude Code's prompt.
# The product has the person do that in a terminal (docs/models/providers-policy.md); here the same
# command, in the same sandbox, is driven through the page's dormant relay, lifted for this one
# sign-in in this local-only process (tests/support/policy_lift.py).
# Returns: claude_signin.submit's result.
# Errors: AssertionError when the attempt does not wait for a code or does not end signed in.
def sign_in(world: ClaudeWorld) -> dict:
    from harness.subscription import claude_signin as si
    from tests.support.policy_lift import lifted

    with lifted("claude-code:signin_relay"):
        a = si.start()
        assert a["status"] == "waiting", a
        out = si.submit(code_from_page(world, a["url"]))
    assert out["status"] == "signed_in", out
    return out
