# tests/journeys/test_recommendation_journey.py
# Purpose: Journey E: refresh availability, inspect and apply the recommendation, a turned-off connection stays unavailable and a run sends it nothing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The person has the Claude subscription, the Anthropic API and the OpenAI API connected, and chose
# Research's models themselves: the OpenAI API first, the Anthropic API behind it. They turn the
# OpenAI API off in Model providers, then on Agents and workflows they open the recommended setup, press
# Refresh availability, look at it and apply it. Then a run calls Research. What must hold:
# - the refresh reads only the model lists (one GET /v1/models with the Anthropic key, none with
#   the OpenAI key) and sends no model request; it says one line per connection;
# - the OpenAI API is Unavailable, in no recommended chain, and Research, the person's own
#   choice, is listed as kept and is not changed by Apply; the switch stays off;
# - the run's Research call passes over the OpenAI API (turned off) and runs on the Anthropic API
#   within the run's approved spending: the OpenAI stand-in receives no request at all.
# Nothing reaches a provider: the APIs are the loopback stand-in (tests/support/provider_standin.py)
# behind the egress proxy, the Claude subscription a recorded sign-in (tests/support/limit_world.py),
# and the run's call goes through the production chain path (tests/support/chain_world.py).
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import time

import pytest

from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from harness.runtime import provider_keys
from tests.support import chain_world as cw
from tests.support import limit_world as lw
from tests.support import provider_standin, signin
from tests.support.browser import CHROME
from tests.support.chain_world import agent, definition
from tests.support.shots import shots_folder
from tests.ui.test_profile_defaults_ui import _menu

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("recommendation-journey")
GPT = {"route": "openai", "model": "openai/gpt-5.6-terra"}
SONNET = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}


# Sends one JSON request to the UI with the signed-in session header.
# Returns: the decoded JSON answer.
def call(ui, method, path, body=None):
    import urllib.request

    req = urllib.request.Request(ui["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header(signin.HEADER, ui["session"])
    if body is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


# The journey UI with the API stand-in behind the egress proxy (and as the model-list endpoint),
# both API keys saved as a person saves them, the Claude subscription signed in, every profile
# cleared and Research saved as the person's own choice (the OpenAI API, then the Anthropic API).
# Returns: the journey dict plus the stand-in.
@pytest.fixture
def world(journey, tmp_path, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "KIMI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    apis = cw.Apis(monkeypatch)
    monkeypatch.setenv(provider_keys.ENDPOINTS_ENV, json.dumps({"anthropic": apis.srv.base,
                                                                "openai": apis.srv.base}))
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])
    lw.connect(monkeypatch, "claude-code")
    for d in ap.PROFILES:
        ap.clear(d.id)
    ap.save("research", GPT, [SONNET])
    yield {**journey, "apis": apis}
    apis.close()


# The model-list reads the stand-in saw, by key: ("anthropic"|"openai", path).
def reads(apis) -> list[tuple[str, str]]:
    return [("anthropic" if "x-api-key" in {k.lower() for k in s["headers"]} else "openai", s["path"])
            for s in apis.srv.seen]


# Takes a screenshot named name, the preview scrolled to selector when given, when
# HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name, selector=None):
    if not SHOTS.name:
        return
    if selector:
        page.js(f"const e = document.querySelector({json.dumps(selector)}); if (e) e.scrollIntoView({{block: 'start'}});"
                " await new Promise(r => setTimeout(r, 300)); return 1")
    time.sleep(0.3)
    page.shot(SHOTS / name)


# Journey E, end to end: turn the OpenAI API off, refresh availability, inspect, apply, and a run
# that never sends a request to the turned-off connection.
def test_refresh_inspect_apply_and_a_turned_off_connection_gets_no_request(world, tmp_path,
                                                                          monkeypatch):
    from harness.config import BuilderSpec, ModelSpec, PipelineConfig
    from harness.models import Role
    from tests.support.browser import Page

    apis = world["apis"]
    # 1. The person turns the OpenAI API off in Model providers.
    off = call(world, "POST", "/api/providers/openai/switch", {"on": False})
    assert off["ok"] and accounts.routes()["openai"].on is False
    perms = accounts.permissions()
    # 2. Agents and workflows: the recommended setup, then Refresh availability.
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
        _menu(page, "apply")
        page.js("await until(() => document.querySelector('#defaults-preview[open] [data-part=defaults-connection]'),"
                " 30000); return 1")
        page.click("#defaults-refresh")
        page.js("await until(() => /^Checked now/.test((document.querySelector('#defaults-preview"
                " [data-part=defaults-checked]') || {}).textContent || ''), 30000); return 1")
        _shot(page, "1-refreshed-desktop.png")
        # 3. Inspect.
        seen = page.js("""const d = document.getElementById('defaults-preview');
            const row = p => d.querySelector('[data-part=defaults-row][data-profile=' + p + ']');
            return {conns: Object.fromEntries([...d.querySelectorAll('[data-part=defaults-connection]')]
                      .map(li => [li.dataset.route, {state: li.dataset.state, text: li.innerText}])),
                    research: {group: row('research').parentElement.dataset.part, text: row('research').innerText,
                      off: [...row('research').querySelectorAll('[data-part=defaults-now-unavailable]')].map(x => x.title)},
                    confidence: [...d.querySelectorAll('[data-part=defaults-confidence]')].map(x => x.dataset.conf)}""")
        proposal = call(world, "GET", "/api/profile-defaults")["proposal"]
        _shot(page, "2-research-kept-desktop.png", "[data-part=defaults-kept]")
        # 4. Apply the recommended setup.
        page.click("#defaults-preview-apply")
        page.js("await until(() => { const n = document.getElementById('defaults-notice');"
                " return n && !n.hidden && n.textContent.startsWith('Applied'); }, 30000); return 1")
        notice = page.js("return document.getElementById('defaults-notice').textContent")
        _shot(page, "3-applied-desktop.png", "#profiles-heading")
        assert page.errors == [], page.errors
    finally:
        page.quit()
    # The refresh read only model lists, never with the turned-off connection's key, and no model.
    assert reads(apis) and set(reads(apis)) == {("anthropic", "/v1/models")}, reads(apis)
    assert apis.srv.posts == [], "no model request while recommending"
    assert seen["conns"]["openai"]["state"] == "unavailable" and "Turned off" in seen["conns"]["openai"]["text"]
    assert seen["conns"]["anthropic"]["state"] == "available"
    assert seen["conns"]["claude-code"]["state"] == "available"
    assert set(seen["confidence"]) <= {"none", "low", "medium"}
    # Research: the person's own choice, kept, its OpenAI entry said Unavailable.
    assert seen["research"]["group"] == "defaults-kept", seen["research"]
    assert seen["research"]["off"] and "Turned off" in seen["research"]["off"][0], seen["research"]
    for a in proposal["agents"]:
        assert all(p["route"] != "openai" for p in a["positions"]), a["profile"]
        if a["positions"]:
            assert a["positions"][0]["billing"] == "subscription", a["profile"]
    # Apply kept Research and the switch, and put the OpenAI API nowhere else.
    assert "1 of your own choices kept" in notice, notice
    assert ap.get("research").chain() == [GPT, SONNET]
    assert accounts.permissions() == perms and accounts.routes()["openai"].on is False
    for p in ap.PROFILES:
        got = ap.get(p.id)
        if got and p.id != "research":
            assert all(e["route"] != "openai" for e in got.chain()), p.id
    assert len(pd.backups()) == 1
    # 5. A run calls Research from its saved chain, its spending approved: the OpenAI API is
    # passed over (turned off) and the Anthropic API answers. The OpenAI stand-in gets nothing.
    # (The run's repository is its own folder: Haskap's data sits beside it, never inside.)
    repo = tmp_path / "repo"
    repo.mkdir()
    spec = ModelSpec(model=SONNET["model"], api_key_env="ANTHROPIC_API_KEY")
    config = PipelineConfig(repo_path=repo, test_command="pytest -q", roles={r: spec for r in (
        Role.PLANNER, Role.RND_COMPARE, Role.SYNTHESIZER, Role.ESCALATION, Role.DEPENDENCY_CHECK)},
                            builders=(BuilderSpec(id="builder-a", llm=spec),),
                            security_reviewers=(spec,), architecture_reviewers=(spec,))
    w = cw.ChainWorld(repo, config, definition(
        {"research": agent("research", *ap.get("research").chain())}, allowance=True), monkeypatch)
    w.call("research")
    assert apis.posts("openai") == [], "no request on the turned-off connection"
    assert len(apis.posts("anthropic")) >= 1
    assert ("openai", "/v1/models") not in reads(apis)
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"], hop["outcome"]) == ("openai", "anthropic", "switched")
    assert hop["cause"]["code"] == "permitted"
    assert [r for r, _m in w.route_calls()] == ["anthropic"]
