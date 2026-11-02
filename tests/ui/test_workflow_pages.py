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
# (docs/providers-policy.md).

from __future__ import annotations

from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import confine
from harness.workflow import presentation
from tests.journeys.test_ui_journey import CAN, CHROME, WHY

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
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


# Without a task, the Workflows cards follow the library's categories with only View
# workflow and View graph; a workflow's page lists the server's steps word for word,
# with no inert controls and nothing offered to add; the led implementation names its
# Lead Builder.
def test_browsing_workflows_describes_them_and_changes_nothing(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.click("#nav-workflows")
        cards = page.js("""await until(() => document.getElementById('workflow-cards'), 15000);
            return [...document.querySelectorAll('[data-part=workflow-card]')].map(c => ({
              id: c.id, text: c.innerText, lists: c.querySelectorAll('ul,ol').length,
              controls: [...c.querySelectorAll('a,button,input')].map(x => x.textContent)}))""")
        inert_list = page.js(INERT)
        # Keyboard: the card's View workflow action takes Enter.
        page.js("document.getElementById('view-implement').focus(); return 1")
        page.press("Enter")
        detail = page.js("""await until(() => document.getElementById('workflow-implement'), 15000);
            const d = document.getElementById('workflow-implement');
            return {hash: location.hash, text: d.innerText,
                    steps: [...d.querySelectorAll('ol.flow > li')].map(li => li.querySelector('.txt').innerText),
                    conditional: [...d.querySelectorAll('ol.flow li.cond')].map(li => li.querySelector('.txt').innerText),
                    shown: [...d.querySelectorAll('ol li[data-key]')].map(li => [li.dataset.key, li.querySelector('.txt').innerText]),
                    when: [...d.querySelectorAll('ol li.cond[data-key]')].map(li => li.dataset.key),
                    served: (await api('/api/library')).workflows.find(t => t.id === 'implement').steps,
                    controls: [...d.querySelectorAll('a,button,input,select,textarea')].map(x => x.id),
                    use: !!document.getElementById('use-workflow'), stored: JSON.stringify(localStorage)}""")
        inert_detail = page.js(INERT)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(SHOTS / "workflow-browsing.png")
        page.click("#workflows-back")
        page.js("await until(() => document.getElementById('workflow-cards')); return 1")
        page.click("#view-implement")
        web = page.js("""const d = await until(() => document.getElementById('workflow-implement'), 15000);
            const b = d.querySelector('[data-part=workflow-team] li[data-key=builder]');
            return {builders: b.querySelector('[data-part=member]').innerText, tags: [...b.querySelectorAll('button')].length,
                    optional: [...d.querySelectorAll('[aria-label="Optional roles"] li')].map(li => li.innerText),
                    use: !!document.getElementById('use-workflow-box')}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    # The workflows are workflow blueprints and Haskap's workflows made agent by agent, each once
    # (harness/catalog/library.yaml; their order is test_workflow_sections_ui's).
    from harness.workflow import blueprints

    order = [t["id"] for c in blueprints.library_categories()
             for t in c["workflows"] + c["steps_workflows"]]
    assert sorted(c["id"] for c in cards) == sorted(f"wcard-{x}" for x in order)
    for c in cards:
        # The card describes; its two actions read its workflow and draw its graph.
        assert c["controls"] == ["View workflow", "View graph"], c
        assert c["lists"] == 0 and "draft pull request" not in c["text"], c["text"]
    for inert in (inert_list, inert_detail):
        assert inert["pointer"] == [] and inert["tabbable"] == [] and inert["buttons"] == [], inert
        assert inert["radios"] == 0 and inert["details"] == 0, inert
    assert detail["hash"] == "#workflows/implement"
    assert not detail["use"], "no Add without a task"
    # Without a task there is nothing to apply it to, now or to a next task: the
    # way back and its graph are the controls.
    assert detail["controls"] == ["workflows-back", "graph-implement"] and "nextTemplate" not in detail["stored"]
    # The steps shown are the server's, word for word and in order (harness.workflow.presentation).
    flat = [[x["id"], x["text"]] for s in detail["served"] for x in (s, *(s.get("steps") or []))]
    assert detail["shown"] == flat, detail["shown"]
    steps = {x["id"]: x for s in detail["served"] for x in (s, *(s.get("steps") or []))}
    # Its own steps only: the build, in its rounds. Research, the reviews and
    # the coordinator are other workflows' steps and are not listed here.
    # And the Documentation role after each build, when its rule holds.
    assert set(steps) == {"rounds", "build", "document"}, steps
    assert steps["build"]["text"] == presentation.BUILD_STEPS["build"](1, {})[0]
    assert steps["document"]["when"] == presentation.BUILD_STEPS["document"][1]
    # Its one conditional step is the documentation step, said with its rule.
    assert detail["conditional"] == [steps["document"]["text"]], detail["conditional"]
    assert detail["when"] == ["document"], detail["when"]
    assert "Produces" in detail["text"] and "Candidate" in detail["text"]
    # Build lists its builder first (its Lead Builder with Use helpers after it);
    # there are no optional roles.
    assert web["builders"].startswith("Builder\n1 builder, or up to 2 in a task’s setup") and web["tags"] == 0
    assert web["optional"] == [] and web["use"] is False, "opened without a task: nothing to add to"


# Opened from one task's setup, Workflows marks that task's workflows; adding Browser
# validation puts it after the implementation in that task, and another task's workflow is
# unchanged.
def test_adding_a_component_changes_the_task_it_was_opened_for_and_no_other(journey, tmp_path):
    first, second = _task(journey, "fix totals"), _task(journey, "another task")
    rows = "return [...document.querySelectorAll('#stack-editor .stack-row')].map(r => r.dataset.component)"
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#setup/{first}';"
                " await until(() => document.querySelector('#stack-editor .stack-row') && document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000); return 1")
        before = page.js(rows)
        page.click("#browse-workflows")
        listing = page.js(f"""await until(() => location.hash === '#workflows?task={first}'
              && document.getElementById('workflow-cards'), 15000);
            return [...document.querySelectorAll('[data-part=workflow-card][data-current=true]')].map(c => c.id)""")
        page.click("#view-implement")
        same = page.js("return (await until(() => document.getElementById('use-workflow-box'), 15000)).innerText")
        page.click("#workflows-back")
        page.click("#view-browser-validation")
        page.js("await until(() => document.getElementById('use-workflow'), 30000); return 1")
        page.click("#use-workflow")
        after = page.js(f"""await until(() => location.hash === '#setup/{first}'
              && document.getElementById('setup-notice') && document.getElementById('agent-browser-acceptance')
              && document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000);
            return {{notice: document.getElementById('setup-notice').innerText,
                    rows: [...document.querySelectorAll('#stack-editor .stack-row')].map(r => r.dataset.component)}}""")
        if SHOTS.name:
            page.screenshot(SHOTS / "workflow-applied.png")
        page.js(f"location.hash = '#setup/{second}';"
                " await until(() => document.querySelector('#stack-editor .stack-row') && document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000); return 1")
        other = page.js("return {rows: [...document.querySelectorAll('#stack-editor .stack-row')].map(r => r.dataset.component),"
                        " notice: !!document.getElementById('setup-notice')}")
        assert not page.errors, page.errors
    finally:
        page.close()
    usual = ["prepare", "implement", "independent-review"]
    # The cards marked as in the task, in the page's category order.
    assert before == usual and sorted(listing) == sorted(f"wcard-{x}" for x in usual)
    assert same.startswith("This task’s workflow includes it."), same
    # Placed where it runs, after the implementation.
    assert after == {"notice": "Test in a browser was added to the workflow. The team below is for it.",
                     "rows": ["prepare", "implement", "browser-validation", "independent-review"]}
    assert other == {"rows": usual, "notice": False}, "the other task is unchanged"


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
