# tests/ui/test_workflow_pages.py
# Purpose: Checks the Library (Workflows) and Help pages, and the GLM and Kimi provider
#   cards, in a real Chrome on the stand-ins.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Browsing a workflow only describes it: nothing on the page looks or behaves like a
# control unless it does something, and nothing changes a future task.
# Opened from a task's setup, Add to this task's workflow appears where it applies and
# changes that task, and only that one.
# Help answers in plain sections with links to the settings they are about, checked at
# desktop and phone widths.
# Real mouse clicks and keys throughout.
# The Kimi Code key path is one the provider rules keep Haskap from using; the
# module-scoped, autouse lift_kimi_key fixture lifts it against stand-ins only
# (docs/models/providers-policy.md).

from __future__ import annotations

from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401
from tests.support.shots import shots_folder
from tests.ui.test_settings_ui import TICKET

SHOTS = shots_folder("workflow-pages")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# Every element a person can point at or tab to must be one that acts.
INERT = """
  const root = document.getElementById('workflows-page') || document.getElementById('help-page');
  const acts = e => ['A', 'BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'LABEL', 'SUMMARY'].includes(e.tagName);
  const all = [...root.querySelectorAll('*')];
  return {
    pointer: all.filter(e => getComputedStyle(e).cursor === 'pointer' && !acts(e) && !e.closest('a,button,label'))
                .map(e => e.tagName + '.' + e.className),
    tabbable: all.filter(e => e.tabIndex >= 0 && !acts(e) && !e.matches('[data-part=agent-setting]')).map(e => e.tagName + '#' + e.id),
    buttons: [...root.querySelectorAll('button')].filter(b => !b.onclick && b.type !== 'submit').map(b => b.textContent),
    // The Workflows list's search and category filter (#workflow-filters) only filter the cards.
    radios: [...root.querySelectorAll('[role=radio],[role=radiogroup],input,select')].filter(e => !e.closest('#workflow-filters')).length,
    details: root.querySelectorAll('details,summary').length,
  };"""


# Opens a Chrome page signed in to the journey's UI with GitHub and the repository
# chosen.
# Returns: the Page; the caller closes it.
def _page(journey, tmp_path):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / "chrome")
    _signed_in(page, journey)
    return page


# Writes the shared ticket and a ready task session for `objective`.
# Returns: the session id.
def _task(journey, objective: str) -> str:
    tickets = Path(journey["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    sid = spec_session.new_session_id()
    path = tickets / f"0001-{sid[-6:]}.md"
    path.write_text(TICKET)
    spec_session.save(spec_session.Session(session_id=sid, objective=objective, status="ready",
                                           ticket_path=str(path)), tickets)
    return sid


# At 1280x900 and 390x844, a Help section opens at its own address with its heading
# focused and no sideways scroll, and its Settings link opens Model providers by Enter.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_help_works_by_keyboard_at_each_width(journey, tmp_path, width, height):
    page = _page(journey, tmp_path)
    try:
        page.size(width, height)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
        # A section opens at its own address with its heading focused.
        page.js("location.hash = '#help/providers'; await until(() => document.activeElement"
                " && document.activeElement.id === 'help-h-providers'"
                " && location.hash === '#help/providers', 15000); return 1")
        helped = page.js("""return {focus: document.activeElement.id, wide: document.documentElement.scrollWidth,
            questions: [...document.querySelectorAll('[data-part=help-question]')].map(q => q.id),
            current: document.getElementById('nav-help').getAttribute('aria-current')}""")
        help_inert = page.js(INERT)
        if SHOTS.name:
            page.shot(SHOTS / f"help-{width}.png")
        page.js("document.querySelector('#help-providers a[href=\"#settings/models\"]').focus(); return 1")
        page.press("Enter")
        landed = page.js("await until(() => location.hash === '#settings/models'"
                         " && document.getElementById('settings-heading'), 15000); return location.hash")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert helped["focus"] == "help-h-providers" and helped["wide"] <= width
    # Help shows the topic asked for, with its questions.
    assert helped["current"] == "page" and {"help-providers", "help-provider-claude-code"} <= set(helped["questions"])
    assert help_inert["details"] == 0 and help_inert["pointer"] == [], help_inert
    assert landed == "#settings/models"


# Z.ai documents no way to read the account's automatic recharge, so the GLM card's one
# Warning says it is not verified and promises nothing about charges.
# The provider detail is in Help (the card's Learn more), and only the key's masked form
# reaches the page.
def test_the_glm_card_keeps_its_disclosures_short_and_never_shows_a_key(journey, tmp_path):
    from tests.providers.test_provider_keys import _call

    key = "a1b2c3d4e5f60718293a4b5c6d7e8f90.AbCdEfGh12345678"
    _call(journey, "POST", "/api/providers/glm-coding/key", {"key": key})
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/models/glm-coding';"
                " await until(() => document.getElementById('learn-more-glm-coding'), 15000); return 1")
        warning = page.js("return document.getElementById('warning-glm-coding').innerText")
        card = page.js("return document.getElementById('route-glm-coding').innerText")
        hrefs = page.js("return [...document.querySelectorAll('#route-glm-coding a[href]')].map(a => a.getAttribute('href'))")
        html = page.js("return document.documentElement.outerHTML")
        assert not page.errors, page.errors
    finally:
        page.close()
    route = {r["id"]: r for r in _call(journey, "GET", "/api/providers")[1]["providers"]}["glm-coding"]
    assert warning == "Warning: " + route["warning"] and "not verified" in warning
    assert not any(w in warning.lower() for w in ("cannot be charged", "will not be charged", "never charged")), warning
    # No paragraphs of provider facts on the card: they are in Help.
    assert "notes" not in route and "Cash and bonus" not in card and len(card) < 1200, card
    assert "https://z.ai/manage-apikey/apikey-list" in hrefs and "#help/provider-glm-coding" in hrefs
    assert key not in html and "kimi" not in card.lower() and "…5678" in card


# The Kimi Code card has one Warning about Extra Usage with no link in it, a Learn more
# to Help, and asks for no acknowledgement; Extra Usage stays not verified.
def test_the_kimi_warning_is_one_line_with_no_link_and_asks_nothing(journey, tmp_path):
    from harness.providers import kimi_usage as ku
    from tests.providers.test_provider_keys import _call

    _call(journey, "POST", "/api/providers/kimi-code/key", {"key": "sk-kimi-code-test-key-00000001"})
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/models/kimi-code';"
                " await until(() => document.getElementById('warning-kimi-code'), 15000); return 1")
        seen = page.js("""const c = document.getElementById('route-kimi-code'),
                w = document.getElementById('warning-kimi-code');
            return {warnings: c.querySelectorAll('[data-part=warning]').length,
                    hrefs: [...w.querySelectorAll('a')].map(a => a.getAttribute('href')), text: w.innerText,
                    learn: [...c.querySelectorAll('[data-part=learn-more] a')].map(a => a.getAttribute('href')),
                    asks: [...c.querySelectorAll('button, input[type=checkbox]')]
                          .filter(b => /Acknowledge|Withdraw|turned it off/.test(b.innerText || '') || b.type === 'checkbox')
                          .map(b => b.id || b.innerText),
                    gone: ['extra-usage-confirm', 'extra-usage-withdraw', 'extra-usage-off']
                          .filter(i => document.getElementById(i))}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('route-kimi-code').scrollIntoView(); return 1")
            page.shot(SHOTS / "kimi-code-route.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert seen["warnings"] == 1
    assert seen["hrefs"] == [] and seen["text"].startswith("Warning: ") and "Extra Usage" in seen["text"], seen
    assert seen["learn"] == ["#help/provider-kimi-code"], seen
    assert seen["asks"] == [] and seen["gone"] == [], seen
    assert ku.extra_usage_view()["state"] == "not_verified"
