# tests/ui/test_chat_agents_api.py
# Purpose: Checks what the page asks the real server about the agents in chats
#   (harness.ui.agents_routes, harness.ui.agents_page): the library names each agent's @ name and no
#   setting that is gone (Spread models, In group chats and effort of one agent); POST
#   /api/agents/<id>/handle changes an @ name and says plainly why it cannot; the @ list has it; GET and
#   POST /api/agents/chat-places are Settings' two numbers; POST /api/agents/c/<id>/places and
#   /chat-spread change one chat and answer with its view; Not now on the card of an agent that
#   would like to join; the composer has no Spread route or state; and a built-in agent's roster
#   goes back to its default on request.
# Used by: pytest (scripts/run_tests.py collects it); no model or provider is contacted.

from __future__ import annotations

from harness.runtime import agent_profiles as ap
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture


def _agents(u):
    status, lib = call(u, "GET", "/api/agents/library")
    assert status == 200, lib
    return lib, {a["id"]: a for a in lib["agents"]}


def test_an_agent_has_an_at_name_and_no_setting_of_its_own_for_chats(ui):  # noqa: F811
    from harness.catalog import custom

    mine = custom.create({"name": "Relecteur sécurité", "description": "Relit le code"})
    lib, by = _agents(ui)
    assert "spread" not in lib and "acting" not in lib
    assert by["haskap"]["handle"] == "" and by["critic"]["handle"] == "critic"
    assert by[mine.id]["handle"] == "relecteur-sécurité" and by[mine.id]["handle_set"] is False
    assert not any(k in a for a in by.values() for k in ("spread", "acting", "effort", "mention_handle"))
    status, got = call(ui, "POST", f"/api/agents/{mine.id}/handle", {"handle": "@Bob"})
    assert (status, got) == (200, {"ok": True, "handle": "bob", "handle_set": True})
    status, got = call(ui, "GET", "/api/agents/joiners?saved=1")
    assert {a["id"]: a["handle"] for a in got["agents"]}[mine.id] == "bob"
    for bad, why in (("critic", "Critic is already called @critic. Choose another."),
                     ("two words", "An @ name is one word of letters, digits, dashes and underscores."),
                     ("all", ("@all is not an agent’s: @all asks everyone, @haskap is Haskap and "
                              "@you is you. Choose another."))):
        assert call(ui, "POST", f"/api/agents/{mine.id}/handle", {"handle": bad}) == (
            400, {"ok": False, "error": why})
    assert call(ui, "POST", f"/api/agents/{mine.id}/handle", {"handle": ""})[1]["handle"] == "relecteur-sécurité"
    status, got = call(ui, "POST", "/api/agents/red-team/handle", {"handle": "red"})
    assert status == 200 and got["handle"] == "red", got
    assert call(ui, "POST", "/api/agents/haskap/handle", {"handle": "boss"})[0] == 404
    # What each agent had of its own is gone, and no route sets it.
    for path in ("/api/agents/critic/spread", "/api/agents/spread", "/api/agents/critic/acting",
                 "/api/agents/acting", "/api/agents/critic/effort", "/api/agents/effort",
                 "/api/composer/spread"):
        assert call(ui, "POST", path, {"on": True, "level": "ask"})[0] == 404, path
    status, models = call(ui, "GET", "/api/composer/models?cached=1")
    assert status == 200 and "spread" not in models and "spread_general" not in models, models


def test_the_places_and_the_switches_of_a_chat(ui):  # noqa: F811
    from harness.haskap_agents import conversation, groupchat, planner

    assert call(ui, "GET", "/api/agents/chat-places") == (
        200, {"start": 4, "most": 8, "fewest": 1, "ceiling": 50})
    status, got = call(ui, "POST", "/api/agents/chat-places", {"start": 3})
    assert status == 200 and (got["start"], got["most"]) == (3, 8), got
    status, got = call(ui, "POST", "/api/agents/chat-places", {"most": 0})
    assert (status, got["error"]) == (400, "A chat has 1 to 50 places."), got

    cid = planner.create("Fix my login bug", "claude-code/claude-opus-5-5").id
    status, v = call(ui, "GET", f"/api/agents/c/{cid}")
    assert v["here"]["join"] == {"open": True, "places": 3, "fewest": 1, "ceiling": 50}
    assert v["here"]["spread"] is False
    status, v = call(ui, "POST", f"/api/agents/c/{cid}/places", {"places": 5})
    assert status == 200 and v["here"]["join"]["places"] == 5
    status, v = call(ui, "POST", f"/api/agents/c/{cid}/places", {"open": False})
    assert status == 200 and v["here"]["join"] == {"open": False, "places": 5, "fewest": 1, "ceiling": 50}
    status, v = call(ui, "POST", f"/api/agents/c/{cid}/chat-spread", {"on": True})
    assert status == 200 and v["here"]["spread"] is True
    for route, body in (("places", {}), ("places", {"places": 0}), ("places", {"open": "yes"}),
                        ("chat-spread", {})):
        status, got = call(ui, "POST", f"/api/agents/c/{cid}/{route}", body)
        assert (status, got["error"]) == (400, "That is not something this chat can be set to."), (route, body)

    # Not now, on the card of an agent that would like to join.
    conv = conversation.load(planner.Planner, cid)
    conv.doc["open_to_join"] = True
    conv.save()
    assert groupchat._newcomer(cid, [("k", "Said:", "x", "which failure modes are missing?", True)],
                               root=None) is None
    status, v = call(ui, "POST", f"/api/agents/c/{cid}/invite",
                     {"guest": "critic", "suggested": True, "yes": False})
    assert status == 200 and v["suggestions"][-1]["passed"] and v["here"]["agents"] == [], v


def test_a_built_in_agent_s_roster_goes_back_to_its_default(ui):  # noqa: F811
    status, got = call(ui, "POST", "/api/agents/critic/roster", {"models": []})
    assert status == 200 and got == {"ok": True, "roster": [], "follows_default": False}
    assert ap.guest_roster_saved("critic") == []
    status, got = call(ui, "POST", "/api/agents/critic/roster", {"default": True})
    assert status == 200 and got["follows_default"] is True, got
    assert ap.guest_roster_saved("critic") is None
    # Haskap's has no default to go back to: its list is its chain.
    assert call(ui, "POST", "/api/agents/haskap/roster", {"default": True})[0] == 400
