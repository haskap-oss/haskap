# tests/journeys/test_prelive_index.py
# Purpose: Checks that the pre-live verification's index (tests/support/prelive.py, make
#   test-prelive) stays true.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every test the index names is still collected under that name, every route
# it names is a route Haskap has, and every route is covered by the paths that
# apply to it. A test renamed or moved without the index following it fails
# here, not silently in the pre-live run.

from __future__ import annotations

import subprocess
import sys

from harness import providers
from tests.support import prelive

ROUTES = set(prelive.PLAN_ROUTES + prelive.API_ROUTES)


# Runs pytest --collect-only on args from the checkout root.
# Returns: The collected node ids.
# Errors: AssertionError when collection fails.
def _collected(args: list[str]) -> set[str]:
    out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *args],
                         cwd=prelive.ROOT, capture_output=True, text=True, timeout=300, check=False)
    assert out.returncode == 0, out.stdout[-2000:] + out.stderr[-2000:]
    return {line.strip() for line in out.stdout.splitlines() if "::" in line}


# Every node id in the index is collected, as itself, as a parametrized form of itself,
# or as a module with tests.
def test_every_indexed_test_is_still_collected_under_its_name():
    ids = prelive.node_ids()
    files = sorted({n.split("::", 1)[0] for n in ids})
    collected = _collected(files)
    for nid in ids:
        if "::" in nid:
            assert nid in collected or any(c.startswith(nid + "[") for c in collected), nid
        else:
            assert any(c.startswith(nid + "::") for c in collected), nid


# The index names only registered routes, uses only the R, P and F kinds, covers every
# route, and verifies each subscription route on its real runtime for the first live
# paths.
def test_the_index_names_only_routes_haskap_has_and_covers_each_of_them():
    assert ROUTES <= set(providers.registry()), ROUTES - set(providers.registry())
    seen: set[str] = set()
    for path, entries in prelive.PATHS:
        assert entries, path
        for routes, _, how in entries:
            names = set(routes.split())
            assert names <= ROUTES, (path, names - ROUTES)
            assert how in ("R", "P", "F"), (path, how)
            # A real-runtime entry names a route that has a runtime.
            assert how != "R" or names & set(prelive.PLAN_ROUTES), (path, routes)
            seen |= names
    assert seen == ROUTES, ROUTES - seen
    # Every subscription route is verified on its real runtime for the paths
    # a live test will exercise first, but for the known gap below.
    for first in ("planning", "tools", "interruption", "limits without a reset time"):
        entries = next(e for p, e in prelive.PATHS if p.startswith(first))
        on_runtime = set().union(*(set(r.split()) for r, _, how in entries if how == "R"))
        missing = set(prelive.PLAN_ROUTES) - on_runtime
        assert missing == KNOWN_GAPS.get(first, set()), (first, missing)


# Real-runtime coverage the index is known to lack, kept exact so that a route lost elsewhere
# fails, and closing a gap means removing it here. Both went with the old system's commands
# (M13 S5): the earlier Task Planner's real-runtime turns on these plans with its
# `harness spec-turn` (the Task Planner that replaced it, harness.haskap_agents, has a
# real-runtime check on an API key only, tests/haskap_agents/test_gateway.py), and a Kimi Code
# limit with no reset time in a whole `harness run`.
KNOWN_GAPS = {"planning": {"chatgpt", "claude-code", "glm-coding"},
              "limits without a reset time": {"kimi-code"}}


# With Codex and Claude Code missing, prelive --check exits 1 and names each missing
# runtime with its install command.
def test_the_check_names_each_missing_runtime_with_its_install_command(monkeypatch):
    from harness.runtime import toolchains
    from harness.subscription import claude_code, kimi_server

    monkeypatch.setattr(toolchains, "codex", lambda: None)
    monkeypatch.setattr(claude_code, "installed", lambda: None)
    monkeypatch.setattr(kimi_server, "installed", lambda: {"version": "2.1.1"})
    assert prelive.main(["--check"]) == 1
    assert prelive.missing_runtimes() == [f"{n}: not installed; run {c}" for n, c in prelive.RUNTIMES.items()
                                          if not n.startswith("Kimi")]
