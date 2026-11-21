# tests/ui/test_spread_agents_api.py
# Purpose: Checks the Spread models answers of Agents and workflows through the real server
#   (harness.ui.agents_routes, harness.ui.agents_page, harness.ui.model_picker): the library
#   carries the general switch and each agent's own pill (on by default) and whether a built-in
#   agent's roster is its default; POST /api/agents/<id>/spread saves an agent's pill and refuses
#   one that is not an agent; POST /api/agents/spread saves the general switch; the composer has
#   no Spread route or state (POST /api/composer/spread is gone, the model lists carry no
#   "spread"), and a built-in agent's roster goes back to its default on request.
# Used by: pytest (scripts/run_tests.py collects it); no model or provider is contacted.

from __future__ import annotations

from harness.runtime import agent_profiles as ap
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture


def _agents(u):
    status, lib = call(u, "GET", "/api/agents/library")
    assert status == 200, lib
    return lib, {a["id"]: a for a in lib["agents"]}


def test_the_pills_and_the_general_switch_are_saved(ui):  # noqa: F811
    lib, by = _agents(ui)
    assert lib["spread"] == {"general": False, "agents": {}}
    assert by["haskap"]["spread"] is True and by["critic"]["spread"] is True
    assert by["critic"]["follows_default"] is True and by["haskap"]["follows_default"] is False
    assert isinstance(by["critic"]["roster"], list)
    # An agent's own pill.
    assert call(ui, "POST", "/api/agents/critic/spread", {"on": False}) == (
        200, {"ok": True, "on": False, "spread": {"general": False, "agents": {"critic": False}}})
    assert ap.spread_agent("critic") is False
    lib, by = _agents(ui)
    assert by["critic"]["spread"] is False and by["reviewer"]["spread"] is True
    assert call(ui, "POST", "/api/agents/nobody/spread", {"on": False})[0] == 400
    assert call(ui, "POST", "/api/agents/critic/spread", {})[0] == 400
    # The general switch.
    status, got = call(ui, "POST", "/api/agents/spread", {"on": True})
    assert status == 200 and got["spread"]["general"] is True and ap.spread_choice() is True
    assert _agents(ui)[0]["spread"]["general"] is True
    assert call(ui, "POST", "/api/agents/spread", {"on": "yes"})[0] == 400
    # The composer has no Spread pill: no route sets it, and its model lists say nothing of it.
    call(ui, "POST", "/api/agents/spread", {"on": False})
    status, got = call(ui, "POST", "/api/composer/spread", {"on": True})
    assert status == 404, (status, got)
    assert ap.spread_choice() is False
    status, models = call(ui, "GET", "/api/composer/models?cached=1")
    assert status == 200 and "spread" not in models and "spread_general" not in models, models


def test_a_built_in_agent_s_roster_goes_back_to_its_default(ui):  # noqa: F811
    status, got = call(ui, "POST", "/api/agents/critic/roster", {"models": []})
    assert status == 200 and got == {"ok": True, "roster": [], "follows_default": False}
    assert ap.guest_roster_saved("critic") == []
    status, got = call(ui, "POST", "/api/agents/critic/roster", {"default": True})
    assert status == 200 and got["follows_default"] is True, got
    assert ap.guest_roster_saved("critic") is None
    # Haskap's has no default to go back to: its list is its chain.
    assert call(ui, "POST", "/api/agents/haskap/roster", {"default": True})[0] == 400
