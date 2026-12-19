# tests/subscriptions/test_kimi_search_gate.py
# Purpose: Checks the Kimi Code CLI's search gate (Haskap's PreToolUse hook) when the
#   hook cannot answer, searches asked for at once, and how the search card states Kimi
#   Code's search billing.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the pinned Kimi Code CLI 2.1.1 against the stand-in; nothing reaches Kimi. When
# the hook cannot answer, the CLI lets the call run (fail open, as its documentation
# says); Haskap finds that search in the CLI's record and fails the turn, but the search
# was sent. Whether Extra Usage is on in the account cannot be read, so the search
# billing is stated as unknown and never as included only.

from __future__ import annotations

import os

import pytest

from tests.subscriptions.test_search_runtime_results import (
    _kimi_searches,
    _serve_kimi_search,
)
from tests.support.kimi_fixture import needs_real_cli

pytestmark = pytest.mark.toolchain


# Checks that a search whose hook cannot start or times out is sent by the CLI, then
# fails the turn with haskapToolBoundary and takes nothing from the search budget.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
@pytest.mark.parametrize("how", ["cannot start", "times out"])
def test_a_kimi_search_whose_hook_cannot_answer_is_sent_and_then_fails_the_turn(
        kimi, monkeypatch, how):
    from harness.subscription import kimi_runtime as kr
    from harness.subscription import kimi_server as ks

    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    if how == "cannot start":
        # The hook's interpreter (the real CLI runs on its own Node).
        monkeypatch.setattr(ks, "hook_python", lambda: os.path.abspath("/nonexistent/python3"))
    else:
        monkeypatch.setattr(ks, "GATE_HOOK_TIMEOUT", 1)
        monkeypatch.setattr(kr.AcpRuntime, "_gate", lambda self, here, stop: None)
    out, searches = _kimi_searches(kimi, n=1)
    # The CLI ran it (its hook failed open): sent, and the turn fails as
    # outside the session's limits, never taken as a search Haskap allowed.
    assert len(searched) == 1
    assert out["status"] == "failed" and out["failure"]["code"] == "haskapToolBoundary", out
    assert "WebSearch (not asked)" in out["failure"]["detail"]
    assert not any(s.get("budget") for s in searches)


