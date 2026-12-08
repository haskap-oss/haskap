# tests/troubleshooting/test_troubleshooting_explain.py
# Purpose: Checks that provider cards judge a connection's models for the connection alone, with
#   no role's wording, while the profile pickers judge each model for the role by name.
# Used by: pytest (scripts/run_tests.py collects it).
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import re
import time
import urllib.request

import pytest

from tests.support import settings_models, signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("troubleshooting-explain")
SIZES = {"desktop": (1280, 900)}


# --------------------------------------------------- 4d. cards and role pickers

# Checks that a provider card's model states give no role-related reason, while availability
#   for a chosen role refuses a model without tool calls, naming the role and the
#   capability, as the role's options do.
def test_a_connections_models_are_judged_for_the_connection_alone_and_a_role_for_the_role(
        journey, monkeypatch):
    from harness.providers import accounts, availability, connections
    from harness.runtime import agent_profiles as ap
    from tests.support.catalogue import without_caps

    # Every catalogued model records tool calls: here one has them taken away.
    without_caps(monkeypatch, "openai/gpt-6-astra")

    rts = accounts.routes()
    openai = connections.route_entry(rts["openai"], rts)
    # No role is chosen on a card: a model that offers no tool calls is as available
    # as the connection says, with no role's needs in its reason.
    model = next(m for m in openai["models"] if m["ref"] == "openai/gpt-6-astra") if openai["models"] else None
    if model is not None:
        assert model["state"] == ("Available" if openai["usable"] else "Unavailable")
        assert not re.search(r"tool calls|image input|requires|needs", model["reason"], re.IGNORECASE), model
    for route in rts.values():
        for m in connections.route_entry(route, rts)["models"]:
            assert not re.search(r"tool calls|image input|This role", m["reason"], re.IGNORECASE), m
    # Where a role is chosen, the same model is judged for that role by name.
    sel = {"route": "openai", "model": "openai/gpt-6-astra"}
    a = availability.of(sel, ap.BY_ID["reviewer-security"].needs, profile="reviewer-security", rts=rts)
    assert a["available"] is False and a["kind"] == "capability"
    # The role by its name, and the capability it lacks.
    assert ap.BY_ID["reviewer-security"].name in a["reason"] and availability.WORDS["tool_calls"] in a["reason"], a
    assert availability.of(sel, (), rts=rts)["kind"] != "capability", "the card's question names no role"
    options = {(o["route"], o["model"]): o for o in availability.options("reviewer-security", rts)}
    assert options[("openai", "openai/gpt-6-astra")]["reason"] == a["reason"]


# Checks through the server that profile options mark a model without a needed capability as
#   incompatible, naming the role and capability, while the same model's provider card says
#   nothing of a role.
def test_the_profile_pickers_keep_the_role_reasons_and_name_the_role(journey, monkeypatch):
    from tests.support.catalogue import without_caps

    without_caps(monkeypatch, "openai/gpt-6-astra")

    # Returns: the JSON answer of a signed-in GET of path on the journey server.
    def call(path):
        req = urllib.request.Request(journey["base"] + path, headers=signin.headers(journey["session"]))
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())

    from harness.providers import availability
    from harness.runtime import agent_profiles as ap

    for profile, needs in (("reviewer-security", "tool_calls"), ("builder", "tool_calls")):
        options = {(o["route"], o["model"]): o for o in availability.options(profile)}
        astra = options[("openai", "openai/gpt-6-astra")]
        assert astra["available"] is False and astra["incompatible"] is True and astra["kind"] == "capability"
        assert ap.BY_ID[profile].name in astra["reason"] and availability.WORDS[needs] in astra["reason"], astra
    inspector = {(o["route"], o["model"]): o for o in availability.options("visual-inspector")}
    glm = inspector[("glm-coding", "glm-coding/glm-5.3")]
    assert glm["kind"] == "capability", glm
    assert ap.BY_ID["visual-inspector"].name in glm["reason"] and availability.WORDS["vision"] in glm["reason"], glm
    # The same model on its card says nothing of any role.
    listing = call("/api/providers")
    cards = [m for r in listing["providers"] for m in r["models"] if m["ref"] == "openai/gpt-6-astra"]
    assert cards and all(not re.search(r"needs|requires|tool calls", m["reason"]) for m in cards), cards


# Checks that after saving an OpenAI key the providers listing has no role wording and the
#   card's model is available with no reason.
def test_the_card_route_of_an_api_connection_lists_models_without_role_wording(journey):
    from harness.providers import accounts, connections
    from tests.providers.test_provider_keys import _call

    _call(journey, "POST", "/api/providers/openai/key", {"key": "sk-proj-" + "a" * 40})
    status, listing = _call(journey, "GET", "/api/providers")
    assert status == 200
    blob = json.dumps(listing)
    assert not re.search(r"This role (requires|needs)|needs tool calls|requires tool calls", blob)
    rts = accounts.routes()
    models = connections.route_entry(rts["openai"], rts)["models"]
    astra = next(m for m in models if m["ref"] == "openai/gpt-6-astra")
    assert astra["reason"] == "" and astra["available"] is True, astra


# Checks in headless Chrome that the OpenAI provider card lists its models and the cards
#   have no role or tool call wording.
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_a_provider_card_lists_its_models_without_a_role(journey, tmp_path, size):
    from tests.providers.test_provider_keys import _call

    _call(journey, "POST", "/api/providers/openai/key", {"key": "sk-proj-" + "a" * 40})
    w, h = SIZES[size]
    page = Page(tmp_path / "chrome", width=w, height=h)
    try:
        signin.open_signed_in(page, journey, "/#settings/providers")
        page.js("await until(() => document.querySelector('#provider-cards [data-part=provider-route]'), 30000); return 1")
        settings_models.open_all(page)
        card = page.js("return document.getElementById('route-openai').innerText")
        wording = page.js("return document.getElementById('provider-cards').innerText")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('route-openai').scrollIntoView({block: 'start'}); return 1")
            time.sleep(0.4)
            page.shot(SHOTS / f"provider-card-no-role-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "GPT-6 Astra" in card or "gpt-6-astra" in card.lower() or "Astra" in card
    assert not re.search(r"This role|requires tool calls|needs tool calls|tool calls", wording, re.IGNORECASE), wording
