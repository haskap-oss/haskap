# tests/providers/test_availability_words.py
# Purpose: Checks that availability is said in two words only: Available or
#   Unavailable.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Wherever the page says whether a model or a connection can be used (the Model
# providers cards and their model lists, the Agent profiles pickers and saved
# choices, Haskap's options, the setup tree, a paused run's
# connections) the label is Available or Unavailable, with at most one short
# reason. Whether a connection is made (Connected, Signed in, Not connected,
# Disconnected) is only a detail line, never a competing status. Checked over
# the API payloads the page reads and over the rendered pages.

from __future__ import annotations

import json

import pytest

from harness.providers import accounts, connections
from harness.runtime import agent_profiles
from harness.runtime import provider_keys as pk
from tests.providers.test_provider_keys import _call
from tests.support import kimi_standin, provider_standin, signin
from tests.support.browser import CHROME
from tests.support.shots import shots_dir

AVAILABILITY = {"Available", "Unavailable"}
CONNECTION = {"Connected", "Signed in", "Not connected", "Disconnected"}
GPT, OPUS = "openai/gpt-5.6-terra", "anthropic/claude-opus-5"


# Returns every availability label in a payload: the `state` of each dict that
# also carries `available`, searched recursively into `out`.
def _labels(doc, out=None) -> list:
    out = [] if out is None else out
    if isinstance(doc, dict):
        if "available" in doc and isinstance(doc.get("state"), str):
            out.append(doc["state"])
        for v in doc.values():
            _labels(v, out)
    elif isinstance(doc, list):
        for v in doc:
            _labels(v, out)
    return out


# Puts connections into several states: OpenAI's balance used up, an Anthropic
# model the account is not given, the Kimi Platform key turned off for new
# runs, and Haskap saved on those models.
def _states(monkeypatch):
    pk.save("openai", provider_standin.GOOD["openai"])
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    accounts.set_permitted("kimi", False)
    accounts.record_api_refusal("openai", kind="allowance_exhausted", label="b", model=GPT,
                                code="openai_insufficient_quota")
    accounts.record_api_refusal("anthropic", kind="model_unsupported", label="m", model=OPUS)
    agent_profiles.save("spec", {"route": "anthropic", "model": OPUS},
                        [{"route": "openai", "model": GPT}])


# For every route state, the card status is Available only when ready and
# Unavailable otherwise, with a connection detail; a disconnected route says
# "Disconnected".
def test_every_route_state_has_available_or_unavailable_as_its_status_and_a_connection_detail():
    from harness import providers

    a = providers.adapter("openai")
    for state in ("ready", "not_connected", "not_permitted", "rejected", "expired", "limited",
                  "not_installed", "other_method"):
        r = accounts.Route(a, state != "not_connected", True, state, "why.")
        assert connections._status_text(r) == ("Available" if state == "ready" else "Unavailable")
        assert connections._detail(r) in CONNECTION
    gone = accounts.Route(a, False, False, "not_connected", disconnected=True)
    assert connections._status_text(gone) == "Unavailable" and connections._detail(gone) == "Disconnected"


# Every payload the page reads uses only Available or Unavailable, provider
# chips and details use the two vocabularies, and each model reason is one
# sentence.
def test_every_payload_the_page_reads_says_available_or_unavailable_only(journey, monkeypatch):
    _states(monkeypatch)
    seen: list = []
    for path in ("/api/providers", "/api/agent-profiles", "/api/agent-profiles/spec/options",
                 "/api/agent-profiles/builder/options", "/api/planner"):
        status, body = _call(journey, "GET", path)
        assert status == 200, (path, body)
        seen += _labels(body)
        if path == "/api/providers":
            chips = {r["id"]: r["status"] for r in body["providers"]}
            assert set(chips.values()) <= AVAILABILITY, chips
            assert {r["detail"] for r in body["providers"]} <= CONNECTION
            assert chips["openai"] == chips["kimi"] == "Unavailable"
            routes = {r["id"]: r for r in body["providers"]}
            assert "balance is used up" in routes["openai"]["reason"]
            opus = next(m for m in routes["anthropic"]["models"] if m["ref"] == OPUS)
            assert opus["state"] == "Unavailable" and "not available to the account" in opus["reason"]
            # One short reason: a single sentence.
            for r in body["providers"]:
                for m in r["models"]:
                    assert m["reason"].count(". ") == 0, m
    assert seen and set(seen) <= AVAILABILITY, sorted(set(seen) - AVAILABILITY)
    assert "Unavailable" in seen and "Available" in seen


# The setup tree's payload, with a limited and a rejected route, uses only
# Available or Unavailable.
def test_the_setup_tree_says_available_or_unavailable_only(monkeypatch, tmp_path):
    from harness.workflow import v4
    from tests.support import team_world as tw

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    tw.save_team(tw.routes(monkeypatch))
    rts = tw.routes(monkeypatch, chatgpt=tw.route("chatgpt", "limited", "At its limit."),
                    anthropic=tw.route("anthropic", "rejected", "Rejected."))
    p = v4.build_parameters(tw.config())
    team = v4.team_payload(p, tw.config(), tw.CONFIG, rts=rts)
    labels = _labels(team)
    assert labels and set(labels) <= AVAILABILITY


# On the rendered Model providers page and a saved agent's editor, every availability
# label is Available or Unavailable (with an optional "skipped at runtime"
# suffix) and "At a usage limit" never appears.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_rendered_pages_say_available_or_unavailable_only(journey, monkeypatch, tmp_path):
    from tests.support.browser import Page

    _states(monkeypatch)
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/#settings/providers")
        page.js("await until(() => document.querySelector('#provider-cards [data-part=provider-route]'), 30000); return 1")
        cards = page.js("""return {
            chips: [...document.querySelectorAll('#provider-cards [data-part=route-state]')].map(c => c.innerText.trim()),
            models: [...document.querySelectorAll('#provider-cards [data-part=model-state]')].map(c => c.innerText.trim()),
            openai: document.getElementById('route-openai').innerText}""")
        assert set(cards["chips"]) <= AVAILABILITY, cards["chips"]
        assert cards["models"] and set(cards["models"]) <= AVAILABILITY, cards["models"]
        assert "balance is used up" in cards["openai"] and "Try again" in cards["openai"]
        page.goto(journey["base"] + "/#agent-profiles")
        page.js("await until(() => document.querySelector('#agent-card-haskap [data-part=view-agent]'), 30000); return 1")
        # A saved agent's editor (Haskap's, saved above), reached as a person does: View agent,
        # then Change models. Each saved choice says its availability.
        page.click("#agent-card-haskap [data-part=view-agent]")
        page.js("await until(() => document.getElementById('agent-change-models'), 30000); return 1")
        page.click("#agent-change-models")
        page.js("await until(() => location.hash === '#agent-profiles/spec'"
                " && document.querySelectorAll('#agent-profile-spec [data-part=slot-state]').length >= 2, 30000); return 1")
        words = page.js("""return [...document.querySelectorAll(
            '[data-part=slot-state], [data-part=option-state], [data-part=agent-state]')].map(c => c.innerText.trim())""")
        assert words, "the saved choices say their availability"
        # A choice that cannot be used: "Unavailable, skipped at runtime: <reason>".
        assert {w.split(":")[0].removesuffix(", skipped at runtime") for w in words} <= AVAILABILITY, words
        if (shots := shots_dir("availability-words")) is not None:
            page.shot(shots / "availability-words.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert json.dumps(cards).count("At a usage limit") == 0
