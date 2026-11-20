# tests/research_vision/test_search_switch.py
# Purpose: Checks changing a run's search connection when it is resumed: the choices
#   offered under the run's kept permissions, the refusals (search off, a paid route
#   without its own approval and cap), the record, and the definition the resumed run
#   executes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-in connections only (routes from tests/support/team_world.py); nothing
# is sent. The resumed runs themselves are tested in
# tests/journeys/test_search_switch_journey.py.

from __future__ import annotations

import pytest

from harness.research import refusals, routes
from harness.research import search_policy as sp
from harness.research import search_switch as sw
from harness.runtime import search_settings as ss
from tests.support import team_world as tw


# Function-scoped fixture: scratch XDG directories and stand-in routes.
# Returns: {"rts": the routes}.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(ss.ENV, raising=False)
    return {"rts": tw.routes(monkeypatch)}


# Returns: A version 4 definition whose research and builder are on ChatGPT, with search
#   required on connection, the allowance when given, extra, and the search policy
#   attached.
def _definition(*, connection="chatgpt", allowance=None, **extra) -> dict:
    p = {"agents": {"research": {"profile": "research", "chain": [tw.sel("chatgpt", tw.GPT)]},
                    "builder-a": {"profile": "builder", "chain": [tw.sel("chatgpt", tw.GPT)]}},
         "run_usd": 3.0, "search_connection": connection, "search_required": True, **extra}
    if allowance is not None:
        p["allowance_approved"] = allowance
    return {"version": 4, "parameters": sp.attach(p, task_text="cite the latest release")}


# Returns: The connections in the switch view's choices whose eligibility is eligible.
def _names(view, *, eligible=True):
    return [c["connection"] for c in view["choices"] if c["eligible"] is eligible]


# The choices are the selectable connections other than the current one; the paid route
# is listed but not eligible, with why.
@pytest.mark.usefixtures("web_search_on")
def test_the_choices_are_the_selectable_connections_but_the_current_one(world):
    d = _definition()
    view = sw.choices(d, world["rts"])
    assert view["current"] == {"connection": "chatgpt",
                               "name": "ChatGPT plan search (Codex)"}
    assert view["blocked"] == "" and view["now"] == "ChatGPT plan search (Codex)"
    # Subscriptions are eligible; the paid route is listed, not eligible here
    # (paid search is off in Settings, and the run has no API allowance).
    assert _names(view) == ["claude-code", "glm-coding"]
    assert "kimi-code" in _names(view, eligible=False)       # not signed in here
    [paid] = [c for c in view["choices"] if c["paid"]]
    assert paid["connection"] == "kimi" and not paid["eligible"]
    assert "paid search was not enabled when this run started" == paid["why"]


# A refused or disconnected connection is shown with why and cannot be chosen.
@pytest.mark.usefixtures("web_search_on")
def test_a_refused_or_signed_out_connection_is_shown_with_why_and_not_offered(world, monkeypatch):
    refusals.record("claude-code", "http 403 Forbidden")
    rts = tw.routes(monkeypatch, connected=("openai", "chatgpt", "claude-code", "kimi"))
    view = sw.choices(_definition(), rts)
    why = {c["connection"]: c["why"] for c in view["choices"] if not c["eligible"]}
    assert "refused search" in why["claude-code"] and "not connected" in why["glm-coding"]
    assert _names(view) == []
    rec, refusal = sw.check(_definition(), "claude-code", by="t", rts=rts)
    assert rec is None and refusal.startswith("Claude subscription search (Claude Code "
                                              "WebSearch) cannot be chosen:")


# With search off for the run or no agent allowed to search, nothing is offered and a switch
# is refused with the same words. The legacy global case stays available.
@pytest.mark.parametrize("how,words", [
    ("global_off", "web search is turned off in Settings"),
    ("run_off", "web search was turned off for this run"),
    ("nobody", "no agent of this run may search"),
])
@pytest.mark.usefixtures("web_search_on")
def test_nothing_is_offered_when_the_runs_permissions_let_no_one_search(world, how, words):
    if how == "global_off":
        d = _definition()
        ss.save({"enabled": False})
    elif how == "run_off":
        d = _definition(search_mode="disable")
    else:
        d = _definition(search_required=False)
        for e in d["parameters"]["search_policy"]["agents"].values():
            e["search"] = False
    view = sw.choices(d, world["rts"])
    if how == "global_off":
        assert not view["blocked"] and view["choices"]
        return
    assert view["blocked"].startswith(words) and view["choices"] == []
    # The resume's Search connection line says it searches nowhere, not the connection's name.
    assert view["now"] == "none"
    rec, refusal = sw.check(d, "claude-code", by="t", rts=world["rts"])
    assert rec is None and words in refusal


# Permissions that cannot be read (for_run raising) block the switch with a clear reason:
# nothing is offered and a switch is refused, never an exception.
def test_permissions_that_cannot_be_read_switch_nothing_and_say_why(world, monkeypatch):
    # Raises as a damaged record would.
    def broken(*_a, **_k):
        raise ValueError("damaged search_policy")

    monkeypatch.setattr(sp, "for_run", broken)
    view = sw.choices(_definition(), world["rts"])
    assert view["blocked"].startswith("this run's search permissions could not be read")
    assert view["choices"] == []
    rec, refusal = sw.check(_definition(), "claude-code", by="t", rts=world["rts"])
    assert rec is None and "could not be read" in refusal and "nothing is changed" in refusal


# A switch is recorded with from, to, who, when and why, the definition differs only in
# its search connection, the event names the new connection, and choosing the current or a
# non-search connection is refused.
@pytest.mark.usefixtures("web_search_on")
def test_the_switch_is_recorded_with_who_when_why_and_the_definition_selects_it(world):
    d = _definition()
    rec, refusal = sw.check(d, "glm-coding", by="the run page", reason="ChatGPT refused search",
                            origin_run_id="run-a", rts=world["rts"])
    assert refusal == ""
    assert (rec["from_connection"], rec["to_connection"], rec["by"], rec["reason"], rec["paid"],
            rec["approval"], rec["origin_run_id"]) == (
        "chatgpt", "glm-coding", "the run page", "ChatGPT refused search", False, None, "run-a")
    assert rec["at"] and rec["to_name"] == "GLM Coding Plan search (Z.ai Web Search MCP)"
    after = sw.apply(d, rec)
    assert after["parameters"]["search_connection"] == "glm-coding"
    assert {k: v for k, v in after["parameters"].items() if k != "search_connection"} == {
        k: v for k, v in d["parameters"].items() if k != "search_connection"}
    assert routes.selection(after).connection == "glm-coding"
    ev = sw.event(rec)
    assert ev.EVENT == "search_connection_changed" and ev.to_connection == "glm-coding"
    # The current one, or one that does not exist: refused with why.
    assert sw.check(d, "chatgpt", by="t", rts=world["rts"])[1].endswith(
        "is already this run's search connection")
    assert "not a search connection" in sw.check(d, "openai", by="t", rts=world["rts"])[1]


# Switching to paid search needs its own approval within the run's allowance that covers
# at least one search; the approval sets how many searches it buys.
@pytest.mark.usefixtures("web_search_on")
def test_a_paid_route_needs_its_own_approval_and_cap_never_an_earlier_one(world):
    ss.save({"paid_enabled": True})
    # The run was approved $2 of API spending: that does not approve paid search.
    d = _definition(allowance=2.0)
    view = sw.choices(d, world["rts"])
    [paid] = [c for c in view["choices"] if c["paid"]]
    assert paid["eligible"] and paid["why"] == ""
    rec, refusal = sw.check(d, "kimi", by="t", rts=world["rts"])
    assert rec is None and "an earlier approval does not cover a new paid route" in refusal
    assert "above the run's API allowance" in sw.check(d, "kimi", by="t", approve_usd=5,
                                                       rts=world["rts"])[1]
    assert "does not cover one search" in sw.check(d, "kimi", by="t", approve_usd=0.001,
                                                   rts=world["rts"])[1]
    rec, refusal = sw.check(d, "kimi", by="the run page", approve_usd=0.05, rts=world["rts"])
    assert refusal == "" and rec["paid"] and rec["approval"] == {
        "usd": 0.05, "searches": 25, "by": "the run page"}
    after = sw.apply(d, rec)
    assert after["parameters"]["search_connection"] == "kimi"
    # The approved paid searches bound the run (a spending approval); it had no limit of its own.
    assert routes.search_limit(d["parameters"]) is None
    assert routes.search_limit(after["parameters"]) == 25


# Paid search is not offered to a run with no API allowance, nor when it was turned off
# in Settings after the run started.
@pytest.mark.usefixtures("web_search_on")
def test_paid_search_is_never_offered_to_a_run_with_no_api_allowance(world):
    ss.save({"paid_enabled": True})
    d = _definition(allowance=False)
    [paid] = [c for c in sw.choices(d, world["rts"])["choices"] if c["paid"]]
    assert not paid["eligible"] and "approved with no API spending" in paid["why"]
    # Turned off in Settings since the run started: not offered either.
    ss.save({"paid_enabled": False})
    d2 = _definition(allowance=2.0)
    d2["parameters"]["search_policy"]["paid_enabled"] = True
    [paid] = [c for c in sw.choices(d2, world["rts"])["choices"] if c["paid"]]
    assert paid["why"] == "paid search is turned off in Settings"


# history() lists every search connection change along the run's resume lineage.
def test_history_reads_every_change_in_the_runs_lineage(tmp_path):
    import json

    # Creates a run directory with a run_start record and, when given, one switch
    # record.
    # Returns: Its path.
    def run(rid, resumed_from="", switch=None):
        d = tmp_path / rid
        d.mkdir()
        rows = [{"event": "run_start", "run_id": rid, "resumed_from": resumed_from}]
        if switch:
            rows.append({"event": "search_connection_changed", "run_id": rid, **switch})
        (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        return d

    run("run-a")
    run("run-b", "run-a", {"from_name": "A", "to_name": "B", "by": "x"})
    last = run("run-c", "run-b", {"from_name": "B", "to_name": "C", "by": "y"})
    assert [(h["run_id"], h["to_name"]) for h in sw.history(last)] == [("run-b", "B"),
                                                                        ("run-c", "C")]


# After a switch, the earlier run's research records are untouched and keep ChatGPT,
# while the resumed run's searches use the GLM Coding Plan.
@pytest.mark.usefixtures("web_search_on")
def test_earlier_searches_keep_their_connection_and_new_ones_use_the_new_one(world, tmp_path):
    from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor
    from tests.research_vision.test_search_routes import (
        ITEM,
        _rows,
        _setup,
        session_factory,
    )

    result = {"status": "completed", "usage": {"inputTokens": 5, "outputTokens": 2},
              "requests": 1, "text": "1. Haskap https://example.org/haskap"}
    d = _definition()
    a, b = tmp_path / "run-a", tmp_path / "run-b"
    a.mkdir()
    b.mkdir()
    session, opened = session_factory(items=[ITEM], result=result)
    setup, _ = _setup(a, world["rts"], dict(d["parameters"]), session, connection="chatgpt")
    assert not WebSearchExecutor(setup)(HaskapWebSearchAction(query="haskap", limit=2)).is_error
    before = (a / "research.jsonl").read_bytes()
    rec, refusal = sw.check(d, "glm-coding", by="the run page", reason="ChatGPT refused search",
                            rts=world["rts"])
    assert refusal == ""
    resumed = sw.apply(d, rec)
    session2, opened2 = session_factory(items=[ITEM], result=result)
    setup2, _ = _setup(b, world["rts"], dict(resumed["parameters"]), session2,
                       connection="chatgpt")
    assert not WebSearchExecutor(setup2)(HaskapWebSearchAction(query="haskap", limit=2)).is_error
    assert (a / "research.jsonl").read_bytes() == before
    assert [r["connection"] for r in _rows(a)] == ["chatgpt"]
    assert [r["connection"] for r in _rows(b)] == ["glm-coding"]
    assert opened[0]["provider"] == "openai" and opened2[0]["provider"] == "glm-coding"


# The broker's grants follow the switched definition: the new connection's helper
# session instead of the old runtime's own search.
@pytest.mark.usefixtures("web_search_on")
def test_what_the_broker_may_grant_follows_the_switched_definition(world):
    d = _definition()
    rec, _ = sw.check(d, "glm-coding", by="t", rts=world["rts"])
    before = routes.broker_grants(d["parameters"], rts=world["rts"])
    after = routes.broker_grants(sw.apply(d, rec)["parameters"], rts=world["rts"])
    assert before == ({"openai"}, set())                      # ChatGPT's own runtime
    assert after == ({"glm-coding"}, {("glm-coding", "glm-5.3-flash")})
