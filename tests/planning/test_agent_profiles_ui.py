# tests/planning/test_agent_profiles_ui.py
# Purpose: Agents & workflows and each agent's saved models, through the real page and the server:
#   the sidebar's page and its addresses (an old #agent-profiles/<id> address of an agent's editor,
#   gone, opens the page), and what an agent's saved models do now that no page edits backups:
#   saving one agent's models touches no other agent and no connection; a refusal names the exact
#   place and writes nothing; a saved choice that became unavailable stays as saved and the backup
#   in use is named; a disconnected connection's models are seen unavailable without changing the
#   others; Haskap's choices list every subscription with its own state; a choice that cannot work
#   for a role says why. (View agent's model Change: tests/ui/test_view_agent_model_ui.py.)
# Used by: pytest (scripts/run_tests.py collects it); its `journey` fixture and helpers are also
#   imported by tests/ui/test_documentation_profile_ui.py.
# The server runs in this process on the stand-ins; nothing leaves this computer.
# `HASKAP_TEST_SHOTS` names a directory for screenshots.

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from harness.providers import availability
from harness.runtime import agent_profiles
from tests.support import signin
from tests.support.browser import CHROME

SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
# The journey's two API connections (their keys are the stand-ins' dummies).
OPUS = {"route": "anthropic", "model": "anthropic/claude-opus-5"}
SONNET = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
SOL = {"route": "openai", "model": "openai/gpt-5.6-sol"}
TERRA = {"route": "openai", "model": "openai/gpt-5.6-terra"}
K3 = {"route": "kimi", "model": "kimi/kimi-k3"}
GLM_PLAN = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}      # reads no images


# Provides the conftest `journey` UI (the real server on the stand-ins) with every agent profile
# cleared, so each test starts as a person who has saved none (the stand-in seeds some).
@pytest.fixture
def journey(journey):
    for p in agent_profiles.PROFILES:
        agent_profiles.clear(p.id)
    assert agent_profiles.saved() == {}
    return journey


# Sends an API request to the UI as the signed-in page does (session header, JSON body).
# Returns: (HTTP status, parsed JSON body), also for an HTTP error response.
def call(ui, method, path, body=None):
    req = urllib.request.Request(ui["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("X-Haskap-Session", ui["session"])
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# Reads the agent profiles file as stored.
# Returns: {profile id: what it holds}; {} when there is no file.
def stored() -> dict:
    path = agent_profiles._path()
    return json.loads(path.read_text(encoding="utf-8")).get("profiles", {}) if path.exists() else {}


# Returns: each connection's connected, usable and status values by id, as the server reports them.
def connections(ui) -> dict:
    _, listing = call(ui, "GET", "/api/agent-profiles")
    return {c["id"]: {k: c.get(k) for k in ("connected", "usable", "status")} for c in listing["connections"]}


# Returns: profile `pid`'s view as GET /api/agent-profiles lists it.
def view_of(ui, pid) -> dict:
    return next(p for p in call(ui, "GET", "/api/agent-profiles")[1]["profiles"] if p["id"] == pid)


# A JS condition: the Agents & workflows page is drawn (its agent cards are there).
CARDS = "document.querySelector('#aw-agents [data-part=agent-card]')"


# Opens headless Chrome signed in at Agents & workflows at one of the SIZES and waits for its
# agent cards.
# Returns: the open Page (the caller closes it; it is closed here when it never got there).
def open_page(ui, tmp_path, size="desktop", name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / name, width=w, height=h)
    try:
        signin.open_signed_in(page, ui, "/#agent-profiles")
        page.js(f"await until(() => {CARDS}, 30000); return 1")
    except BaseException:
        page.close()
        raise
    return page


# Returns: the saved profile's chain as [{route, model}], primary first; [] when none is saved.
def chain_of(profile):
    cfg = agent_profiles.get(profile)
    return [] if cfg is None else [{"route": s["route"], "model": s["model"]} for s in cfg.chain()]


# Returns: True when no Settings section part (settings body, its navigation or heading) is shown.
def no_settings(page):
    return page.js("return !document.querySelector('[data-part=settings], [data-part=settings-nav], #settings-heading')")


# ------------------------------------------------------------ navigation

# The sidebar entry, Agents & workflows, opens its own page (current, not in Settings); View
# agent is a pop-up over it (the address stays); back and forward move between it and the
# Library; an old address of an agent's editor, known or not, opens the page at its own address.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_sidebar_opens_its_own_page_and_its_addresses_work_with_back_and_forward(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/")
        page.js("await until(() => document.getElementById('nav-profiles')); return 1")
        page.click("#nav-profiles")
        page.js(f"await until(() => location.hash === '#agent-profiles' && {CARDS}, 30000); return 1")
        first = page.js("""return {current: document.getElementById('nav-profiles').getAttribute('aria-current'),
            settings: document.getElementById('nav-settings').getAttribute('aria-current'),
            library: document.getElementById('nav-library').getAttribute('aria-current'),
            side: getComputedStyle(document.getElementById('side')).display,
            nav: document.getElementById('nav-profiles').innerText.trim(),
            heading: document.getElementById('profiles-heading').innerText, title: document.getElementById('title').textContent,
            libpage: document.getElementById('profiles-page').dataset.part === 'library-page'}""")
        outside_settings = no_settings(page)
        page.click("#agent-card-haskap [data-part=view-agent]")
        popup = page.js("await until(() => document.querySelector('.modal.aw-doc'), 10000);"
                        " const r = {hash: location.hash, change: !!document.querySelector('.modal.aw-doc [data-part=agent-roster-add]')};"
                        " document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return r")
        # The Library is a page beside it, in the same navigation.
        page.click("#nav-library")
        page.js("await until(() => location.hash === '#library' && document.getElementById('title').textContent === 'Library'); return 1")
        page.js(f"history.back(); await until(() => location.hash === '#agent-profiles' && {CARDS}); return 1")
        page.js("history.forward(); await until(() => location.hash === '#library'); return 1")
        page.js(f"history.back(); await until(() => location.hash === '#agent-profiles' && {CARDS}); return 1")
        old = []
        for address in ("#agent-profiles/spec", "#agent-profiles/no-such-profile"):
            page.js(f"location.hash = '{address}'; await until(() => location.hash === '#agent-profiles'"
                    f" && {CARDS}, 15000); return 1")
            old.append(page.js("return {hash: location.hash, missing: !!document.getElementById('profiles-missing'),"
                               " cards: document.querySelectorAll('#aw-agents [data-part=agent-card]').length}"))
        # The Settings page does carry the parts the checks above look for (so their absence means something).
        page.js("location.hash = '#settings/providers';"
                " await until(() => document.querySelector('[data-part=settings-nav]'), 15000); return 1")
        in_settings = not no_settings(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert first == {"current": "page", "settings": None, "library": None, "side": first["side"],
                     "nav": "Agents & workflows", "heading": "Agents & workflows",
                     "title": "Agents & workflows", "libpage": True}
    assert first["side"] != "none" and outside_settings, "the main sidebar, not the Settings section list"
    assert popup == {"hash": "#agent-profiles", "change": True}, popup
    agents = call(journey, "GET", "/api/agents/library")[1]["agents"]
    assert old == [{"hash": "#agent-profiles", "missing": False, "cards": len(agents)}] * 2, old
    assert in_settings


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
# Loading hands focus to attached content in each transition mode.
@pytest.mark.parametrize('transition', ['immediate', 'animated', 'reduced-motion'])
def test_loading_hands_focus_to_content_only_after_attachment(journey, tmp_path, transition):
    page = open_page(journey, tmp_path)
    try:
        page.call('Emulation.setEmulatedMedia', features=[{
            'name': 'prefers-reduced-motion',
            'value': 'reduce' if transition == 'reduced-motion' else 'no-preference',
        }])
        result = page.js("""const parent = document.createElement('div');
            document.getElementById('thread').append(parent);
            const loading = uiLoading(parent, uiLogoLoader());
            const input = document.createElement('input');
            let calls = 0, connected = false;
            """ + ("await new Promise(resolve => setTimeout(resolve, 180));" if transition != 'immediate' else '') + """
            await loading.swap(input, () => {
                calls++; connected = input.isConnected; input.focus();
            });
            const result = {calls, connected, focused: document.activeElement === input,
                loaders: parent.querySelectorAll('[data-part=loading]').length};
            parent.remove(); return result;""")
        assert result == {'calls': 1, 'connected': True, 'focused': True, 'loaders': 0}
        assert not page.errors, page.errors
    finally:
        page.close()



# ------------------------------------------------------------ saved models

# Saving one agent's models (PUT /api/agent-profiles/<id>, as View agent's Change does with its
# backups kept) stores exactly that chain in that order and touches no other agent and no
# connection.
def test_saving_one_agent_s_models_touches_no_other_agent_or_connection(journey):
    call(journey, "PUT", "/api/agent-profiles/research", {"primary": SOL, "backups": []})
    others, conns = stored(), connections(journey)
    status, out = call(journey, "PUT", "/api/agent-profiles/builder",
                       {"primary": OPUS, "backups": [SOL, SONNET, TERRA]})
    assert status == 200 and out["ok"]
    assert chain_of("builder") == [OPUS, SOL, SONNET, TERRA]
    assert {k: v for k, v in stored().items() if k != "builder"} == others
    assert connections(journey) == conns
    assert [(c["route"], c["model"]) for c in view_of(journey, "builder")["chain"]] == [
        (s["route"], s["model"]) for s in (OPUS, SOL, SONNET, TERRA)]


# A save refused because a backup's connection was disconnected meanwhile names that backup
# with the connection's reason, and nothing is written; another backup then saves.
def test_a_refusal_names_the_exact_backup_and_nothing_is_saved(journey):
    assert call(journey, "POST", "/api/providers/openai/disconnect", {})[1]["ok"]
    before = stored()
    status, out = call(journey, "PUT", "/api/agent-profiles/builder", {"primary": OPUS, "backups": [SOL]})
    assert status == 422 and out["ok"] is False
    assert [p["slot"] for p in out["problems"]] == ["backup 1"] and "OpenAI" in out["problems"][0]["message"], out
    assert stored() == before and chain_of("builder") == []
    status, out = call(journey, "PUT", "/api/agent-profiles/builder", {"primary": OPUS, "backups": [SONNET]})
    assert status == 200 and chain_of("builder") == [OPUS, SONNET]


# A saved primary whose connection was disconnected stays as saved, marked unavailable with its
# reason; the agent runs on Backup 1, which its status names; the stored chain is unchanged.
def test_a_saved_choice_that_became_unavailable_stays_as_saved_and_the_backup_in_use_is_named(journey):
    assert call(journey, "PUT", "/api/agent-profiles/builder", {"primary": OPUS, "backups": [SOL]})[1]["ok"]
    assert call(journey, "POST", "/api/providers/anthropic/disconnect", {})[1]["ok"]
    v = view_of(journey, "builder")
    assert v["chain"][0]["available"] is False and v["chain"][0]["reason"], v["chain"]
    assert v["chain"][1]["available"] is True, v["chain"]
    assert v["status"]["available"] and v["status"]["index"] == 1, v["status"]
    assert chain_of("builder") == [OPUS, SOL], "never swapped for another model"


# After the Anthropic API is disconnected, no Anthropic model can be chosen for an agent and as
# many OpenAI models as before can.
def test_disconnecting_a_connection_is_seen_without_changing_the_other_connections(journey):
    from harness.catalog.enforcement import known_models

    def usable():
        out: dict = {}
        for o in availability.options("builder"):
            out[o["route"]] = out.get(o["route"], 0) + bool(o["available"])
        return out

    before = usable()
    assert before["anthropic"] == len([m for m in known_models() if m.startswith("anthropic/")])
    assert before["openai"] >= 2
    assert call(journey, "POST", "/api/providers/anthropic/disconnect", {})[1]["ok"]
    after = usable()
    assert after["anthropic"] == 0 and after["openai"] == before["openai"]


# Haskap's choices list every subscription, each unavailable only for its own connection's reason
# (nothing is signed in here), never for its kind; the Anthropic API can be chosen.
def test_haskap_s_choices_list_every_subscription_with_its_own_state(journey):
    opts = availability.options("spec")
    by: dict = {}
    for o in opts:
        by.setdefault(o["route"], []).append(o)
    assert any(o["available"] for o in by["anthropic"])
    plans = {r: os_ for r, os_ in by.items() if os_[0]["route_kind"] == "subscription"}
    assert {"claude-code", "chatgpt", "kimi-code", "glm-coding"} <= set(plans)
    for r, os_ in plans.items():
        assert not any(o["available"] for o in os_), r
        assert all("API connection" not in o["reason"] and "subscription" not in o["reason"].lower()
                   for o in os_), (r, os_[0]["reason"])
    assert "Sign in with Claude" in plans["claude-code"][0]["reason"], "the connection's own reason"


# For Browser Acceptance, each GLM Coding Plan and GLM API model is unavailable with the role's
# capability reason (GLM reads no images), and saving one is refused with that reason.
def test_a_choice_that_cannot_work_for_the_role_says_why_and_is_refused(journey):
    opts = availability.options("browser-acceptance")
    glm = [o for o in opts if o["route"] == "glm-coding"]
    api = [o for o in opts if o["route"] == "glm"]
    assert api and all(not o["available"] and o["kind"] == "capability" for o in api), api
    assert len(glm) == 2 and all(not o["available"] and o["kind"] == "capability" and o["reason"]
                                 for o in glm), glm
    status, out = call(journey, "PUT", "/api/agent-profiles/browser-acceptance", {"primary": GLM_PLAN, "backups": []})
    assert status == 422 and out["problems"][0]["message"] == next(
        o["reason"] for o in glm if o["model"] == GLM_PLAN["model"])
    assert chain_of("browser-acceptance") == []
