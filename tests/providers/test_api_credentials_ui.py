# tests/providers/test_api_credentials_ui.py
# Purpose: Checks that the key forms ask for what a connection needs besides the
#   key (region, account identifiers), and only where it applies.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Through the real page: the Kimi Platform and GLM Coding Plan forms ask for the
# region the key was made in (international or China); the OpenAI and Anthropic
# forms keep their optional account identifiers (Organization and Project,
# Workspace) under Advanced, closed until used; the subscription sign-ins ask
# for neither. What is chosen is saved with the key and said on the card. The
# GLM API is not supported: there is no form for its key, and the Coding Plan's
# key is saved without asking to tell it apart from one. Saving sends nothing to
# a provider. Desktop and phone widths; HASKAP_TEST_SHOTS names a directory for
# screenshots. Fake keys only.

from __future__ import annotations

import dataclasses
import json
import time

import pytest

from harness import providers
from harness.runtime import provider_keys as pk
from harness.subscription import claude_code
from tests.providers.test_provider_cards_ui import INSTALLED, SIZES
from tests.support import settings_models, signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("api-credentials-ui")
OPENAI_KEY = "sk-proj-standin-replacement-key-0007"
ZAI_CN_KEY = "c3d4e5f60718293a4b5c6d7e8f90a1b2.ChinaPlanKey00008"
CODING_KEY = "d4e5f60718293a4b5c6d7e8f90a1b2c3.CodingPlanKey0009"


# Provides the journey UI with Claude Code reported as installed; function
# scope.
@pytest.fixture
def cards(journey, monkeypatch):
    monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
    return journey


# Opens Settings, Models (optionally at an anchor) signed in, at the given size, and waits for the
# connections.
def _page(ui, tmp_path, size, anchor=""):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, "/#settings/providers" + (f"/{anchor}" if anchor else ""))
    page.js("await until(() => document.querySelector('#provider-cards [data-part=provider-route]'), 30000); return 1")
    return page


# Saves a screenshot of the element named by `selector` when SHOTS names a
# folder; otherwise does nothing.
def _shot(page, name, selector):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.querySelector({json.dumps(selector)})?.scrollIntoView({{block: 'start'}}); return 1")
    time.sleep(0.4)
    page.shot(SHOTS / name)


# Returns, for each of `routes` (opened in turn: its row, or its Connect pop-up, closed after),
# whether it has a region field, an Advanced toggle, and whether the Advanced box is open.
def _fields(page, routes) -> dict:
    out = {}
    for route in routes:
        settings_models.show(page, route)
        out[route] = page.js(f"""const r = document.getElementById('route-{route}'), id = {json.dumps(route)};
            return {{region: !!r.querySelector('#key-region-' + id), advanced: !!r.querySelector('#key-advanced-' + id),
                     advancedOpen: !!r.querySelector('#key-advanced-box-' + id + ':not([hidden])')}}""")
        settings_models.close_pop(page)
    return out


# Region fields only on Kimi Platform and the GLM Coding Plan, Advanced only on
# OpenAI and Anthropic (closed), the China prices note shown only once China is
# chosen; a China GLM Coding Plan key and an OpenAI Project ID are saved with
# their keys and shown on the rows, no key text is shown, and nothing overflows.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_region_and_identifiers_are_asked_only_where_they_apply_and_saved_with_the_key(
        cards, tmp_path, size):
    page = _page(cards, tmp_path, size)
    try:
        assert not page.js("return !!document.getElementById('connect-glm') || !!document.getElementById('route-glm')")
        fields = _fields(page, ("openai", "anthropic", "kimi", "glm-coding", "chatgpt", "claude-code"))
        # The region: Kimi Platform and the GLM Coding Plan (the Kimi Code
        # membership key, where its form is offered, too); no other card, and
        # no GLM API card at all.
        assert fields["kimi"]["region"] and fields["glm-coding"]["region"]
        assert not any(fields[r]["region"] for r in ("openai", "anthropic", "chatgpt", "claude-code"))
        # Identifiers: OpenAI and Anthropic only, closed until asked for.
        assert fields["openai"]["advanced"] and fields["anthropic"]["advanced"]
        assert not any(fields[r]["advanced"] for r in ("kimi", "glm-coding", "chatgpt", "claude-code"))
        assert not fields["openai"]["advancedOpen"]
        # An API's China platform has its own prices: the note waits for China to be chosen.
        settings_models.show(page, "kimi")
        assert page.js("return document.getElementById('key-region-note-kimi').hidden"), \
            "the China prices note waits for China to be chosen"
        page.js("const s = document.getElementById('key-region-kimi'); s.value = 'cn';"
                " s.dispatchEvent(new Event('change')); return 1")
        assert page.js("return !document.getElementById('key-region-note-kimi').hidden")
        settings_models.close_pop(page)
        # GLM Coding Plan, China platform: saved with the key and said on its row.
        settings_models.show(page, "glm-coding")
        page.js("const s = document.getElementById('key-region-glm-coding'); s.value = 'cn';"
                " s.dispatchEvent(new Event('change')); return 1")
        _shot(page, f"glm-region-{size}.png", "#route-glm-coding")
        page.click("#key-glm-coding")
        page.type(ZAI_CN_KEY)
        page.click("#save-glm-coding")
        page.js("await until(() => /China/.test((document.getElementById('who-glm-coding') || {}).textContent || ''), 15000); return 1")
        assert pk.settings("glm-coding") == {"region": "cn"}
        # OpenAI: Replace key, Advanced, a Project ID.
        settings_models.show(page, "openai")
        page.click("#replace-openai")
        page.click("#key-advanced-openai")
        page.click("#key-project-openai")
        page.type("proj_standin1")
        _shot(page, f"openai-advanced-{size}.png", "#route-openai")
        page.click("#key-openai")
        page.type(OPENAI_KEY)
        page.click("#save-openai")
        page.js("await until(() => /proj_standin1/.test((document.getElementById('who-openai') || {}).textContent || ''), 15000); return 1")
        assert pk.settings("openai") == {"project": "proj_standin1"}
        _shot(page, f"cards-saved-{size}.png", "#route-openai")
        page_text = page.js("return document.querySelector('[data-part=settings-body]').innerText")
        wide = page.js("return document.documentElement.scrollWidth <= innerWidth")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert OPENAI_KEY not in page_text and ZAI_CN_KEY not in page_text
    assert wide, "nothing wider than the screen"


# A Z.ai key saved earlier as a GLM API key (saved here under a registry where
# the GLM API is supported) is saved for the GLM Coding Plan with no
# confirmation step; there is no GLM API row or key field, and the old key is
# kept unused and deletable.
def test_the_coding_plan_key_needs_no_confirmation_and_there_is_no_glm_api_key_field(cards, tmp_path):
    supported = tuple(dataclasses.replace(a, unsupported="") if a.id == "glm" else a for a in providers._ADAPTERS)
    with pytest.MonkeyPatch.context() as earlier:   # an earlier version's registry, for this save only
        earlier.setattr(providers, "_ADAPTERS", supported)
        pk.save("glm", CODING_KEY)
    assert providers.adapter("glm").unsupported, "this version: the GLM API is no longer supported"
    page = _page(cards, tmp_path, "desktop")
    try:
        settings_models.show(page, "glm-coding")
        before = page.js("""return {route: !!document.getElementById('route-glm'), field: !!document.getElementById('key-glm'),
            unused: !!document.querySelector('#route-glm-coding #unused-key-glm #unused-key-delete-glm')}""")
        # Any confirmation step at all would show here.
        page.js("""window.__asked = false; new MutationObserver(() => { if (document.querySelector('[id^=save-shared-]')) window.__asked = true; })
            .observe(document.body, {childList: true, subtree: true}); return 1""")
        page.click("#key-glm-coding")
        page.type(CODING_KEY)
        page.click("#save-glm-coding")
        page.js("await until(() => document.getElementById('replace-glm-coding'), 15000); return 1")
        asked = page.js("return window.__asked")
        _shot(page, "glm-coding-saved-desktop.png", "#route-glm-coding")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert before == {"route": False, "field": False, "unused": True}, before
    assert asked is False, "nothing asks to confirm the shared key"
    assert pk.saved_key("ZAI_CODING_API_KEY") == CODING_KEY
    assert pk.saved_key("ZAI_API_KEY") == CODING_KEY, "the old GLM API key is left as it was, unused"
