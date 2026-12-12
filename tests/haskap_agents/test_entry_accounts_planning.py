# tests/haskap_agents/test_entry_accounts_planning.py
# Purpose: Checks that Haskap knows, while it plans, which catalog entries need an account of the
#   person's own (a service's key, a sign-in: harness.entries.accounts) and whether each is
#   connected: list_entries names the ones an entry's main work needs, read_entry all it uses
#   with what for, and a recorded plan that needs one not connected tells Haskap to say so (the
#   plan card has Connect) and never to ask for a key in the conversation. No value is ever
#   given, only whether it is connected.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from harness.entries import accounts, registry
from harness.haskap_agents import catalog_view, planner
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.support.install_standin import InstallStandIn

# gptr-mcp's research needs a Tavily key (its manifest's account_use).
RESEARCH = {**TASK, "title": "Research a topic", "goal": "A cited report",
            "plan": [{"entry": "gptr-mcp", "entry_point": "research", "does": "research it"}],
            "alternatives": []}


def test_haskap_sees_which_accounts_an_entry_needs_and_whether_they_are_connected():
    rows = {r["id"]: r for r in catalog_view.listing("claude-code")}
    assert rows["gptr-mcp"]["accounts"] == [{"name": "Tavily", "connected": False}]
    # Only an entry's required accounts are in the list; one with none has no field.
    assert "accounts" not in rows["typst"]
    page = catalog_view.page("gptr-mcp")
    tavily = next(a for a in page["accounts"] if a["name"] == "Tavily")
    assert tavily["required"] is True and tavily["connected"] is False and tavily["for"]
    field = next(f for f in accounts._account("tavily").fields if f.required)
    accounts.save("tavily", {field.env: "tvly-not-a-real-key-123456"})
    try:
        rows = {r["id"]: r for r in catalog_view.listing("claude-code")}
        assert rows["gptr-mcp"]["accounts"] == [{"name": "Tavily", "connected": True}]
        said = json.dumps(catalog_view.page("gptr-mcp"))
        assert "tvly-not-a-real-key" not in said
        e = registry.get("gptr-mcp")
        assert catalog_view.accounts_to_connect([{"n": 1, "entry": e.id}]) == []
    finally:
        accounts.disconnect("tavily")


def test_a_plan_that_needs_an_account_not_connected_has_haskap_say_so(tmp_path, monkeypatch):
    InstallStandIn(monkeypatch, tmp_path)
    op, made = opener([[("call", "propose_task", RESEARCH), ("text", "Here is the plan.")]])
    planner.start("Research a topic", CLAUDE, root=tmp_path, opener=op)
    said = made[0].results[0]["content"][0]["text"]
    assert not made[0].results[0]["isError"], said
    name = registry.get("gptr-mcp").manifest.name
    assert f"Accounts to connect before Start: {name} needs Tavily (" in said, said
    assert "the plan card has Connect for each" in said
    assert "Never ask for a key or token in the conversation." in said
