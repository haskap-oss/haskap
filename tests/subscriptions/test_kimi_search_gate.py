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

import pytest

from harness.research import helper_search as hs
from harness.research import routes
from harness.subscription import search_cap
from tests.subscriptions.test_search_runtime_results import (
    _kimi_searches,
    _serve_kimi_search,
)
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text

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
        monkeypatch.setattr(ks, "_system_python", lambda: "/nonexistent/python3")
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


# Checks that three searches asked for in one response with a cap of 1 send one search
# and record the other two as refused at the limit.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_kimi_searches_asked_for_at_once_send_no_more_than_the_allowance(kimi):
    kimi.real()
    searched = _serve_kimi_search(kimi.world)
    kimi.sign_in()
    from harness.subscription import broker

    # Stand-in model reply: asks for three searches at once, then answers once a tool
    # result is in the conversation.
    def script(body, i):
        acted = any(m.get("role") == "tool" for m in body.get("messages") or [])
        if not acted:
            return {"tools": [reply_call("WebSearch", {"query": f"haskap {k}"})
                              for k in range(3)]}
        return reply_text('{"answer": "done"}')

    kimi.world.script = script
    run = hs.SearchCounter(limit=5)
    s = broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                       instructions="R", tools_socket=None, search=True, search_cap=1,
                       search_budget=run)
    items: list = []
    s.on_item = items.append
    try:
        s.open()
        out = s.turn(text="find it", images=[], output_schema=None)
    finally:
        s.close()
    searches = [i for i in items if i.get("type") == "webSearch"]
    assert out["status"] == "completed", out
    assert len(searched) == 1, "only the allowed search reached Kimi"
    assert sorted(str(x.get("sent")) for x in searches) == ["False", "False", "None"]
    refused = [x for x in searches if x.get("sent") is False]
    assert all(search_cap.is_limit(x) for x in refused)
    assert run.used == 1


# Checks that the Kimi Code card says use past the membership limit is charged to Extra
# Usage once, in its Warning, before and after a confirmed search: the search line does not
# say it again, and never says search is free.
def test_kimi_codes_search_billing_is_said_as_unknown_even_once_a_search_went_through(
        monkeypatch):
    from harness.research import refusals
    from harness.ui import search_view
    from tests.research_vision.test_search_routes import rts_of

    rts = rts_of(monkeypatch)
    before = search_view.card("kimi-code", rts)["line"]
    assert "Not yet confirmed for this sign-in." in before
    refusals.confirm("kimi-code")
    after = search_view.card("kimi-code", rts)["line"]
    assert "Not yet confirmed" not in after
    from harness.providers import connections

    assert connections.WARNINGS["kimi-code"].startswith("If Extra Usage is on in your Kimi account")
    for line in (before, after):
        assert "Extra Usage" not in line
        low = line.lower()
        assert not any(w in low for w in ("no extra charge", "never charged", "free",
                                          "not charged"))
    assert routes.route_for("kimi-code", rts).billing_note == routes.BILLING_NOTES["kimi-code"]
