# tests/ui/test_ui_conversation.py
# Purpose: Checks the conversation with Haskap through the real page, on the stand-ins.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/access/test_remote_access.py (TYPE, _signed_in_here),
#   tests/journeys/test_subscription_journey.py (_signed_in),
#   tests/ui/test_composer_stop.py (TYPE, _signed_in), tests/ui/test_help_sections.py
#   (_signed_in), tests/ui/test_settings_ui.py (_signed_in),
#   tests/ui/test_usability_pass.py (_signed_in), tests/ui/test_workflow_pages.py
#   (_signed_in).
#
# What a person does: send a message, wait while the agent works, reload, go elsewhere
# and come back, open it in another client, lose the connection, retry a failed turn,
# type while the agent is still answering.
# Each is checked against what the server recorded, not only against what the page drew.
# The conversation box sends to Haskap (harness.haskap_agents; its client is the
# stand-in of tests/support/planner_standin.py): a lost first answer resent is one
# conversation, and text typed while it answers is kept. The earlier planner's
# conversation page (its working turn, its answer, a failed turn and a rejected key said as
# before, with no retry of its own now) is reached on purpose through its own routes
# (tests/support/earlier_planner.py).

from __future__ import annotations

from pathlib import Path

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import planner_standin, signin
from tests.support.github_world import FULL, TOKEN
from tests.support.shots import shots_folder

SHOTS = shots_folder("ui-conversation")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Signs the page in (signin.open_signed_in), connects GitHub with the stand-in token and
# picks the repository: everything before the first message.
def _signed_in(page, journey):
    signin.open_signed_in(page, journey)
    _signed_in_here(page)


# Connects GitHub with the stand-in token and picks the repository, in a page that is
# already signed in.
def _signed_in_here(page):
    page.js("(await until(() => document.querySelector('[data-part=first-run-step][data-key=\"1\"] button'))).click();"
            " await until(() => document.querySelector('input[type=password]')); return 1")
    page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
            " document.querySelector('[data-part=github-connect]').click();"
            f" (await until(() => document.querySelector('[data-part=repo-row][data-key=\"{FULL}\"]'))).click();"
            " (await until(() => document.querySelector('[data-part=access-continue]'), 60000)).click();"
            " return 1")


TYPE = ("{{ const i = document.getElementById('input'); i.value = {text};"
        " i.dispatchEvent(new Event('input')); }}")


# A first answer lost on the way back shows the message unsent with its text kept, and
# resending opens no second conversation; text typed while the agent answers is offered
# for a new conversation when the conversation finishes.
def test_a_lost_response_resent_is_one_conversation_and_finished_keeps_your_text(journey, tmp_path,
                                                                                 monkeypatch):
    from tests.support.browser import Page

    planner = planner_standin.install(monkeypatch)
    page = Page(tmp_path / "chrome")
    try:
        _signed_in(page, journey)
        # The first answer is lost on the way back: the server has the
        # conversation, the page does not know it.
        lost = page.js(TYPE.format(text="'Pagination drops the last partial page.'") + """
            const real = window.fetch; let dropped = false;
            window.fetch = async (u, o) => { const r = await real(u, o);
              if (!dropped && String(u).endsWith('/api/agents/planner')) { dropped = true; throw new TypeError('network'); }
              return r; };
            document.getElementById('send').click();
            const U = '[data-part=message] [data-part=send-state][data-state=unsent]';
            await until(() => document.querySelector(U), 10000);
            const shown = {state: document.querySelector(U).dataset.state,
                           box: document.getElementById('input').value};
            document.getElementById('send').click();
            await until(() => location.hash.startsWith('#planner/planner-'), 10000);
            window.fetch = real;
            return shown;""")
        cid = page.js("return location.hash.split('/')[1]")
        # Answered: the box is free again, and empty, so its round button is Voice (page/composer.js).
        page.js("await until(() => document.querySelector('[data-part=np-messages] .np-msg[data-who=planner]'), 60000);"
                " await until(() => (document.getElementById('send').dataset.mode === 'voice' && !document.getElementById('send').disabled), 60000); return 1")
        # Written while the planner is still answering, then it finishes: the text is kept.
        planner.holding.set()
        page.js(TYPE.format(text="'No pages; raise ValueError.'")
                + " document.getElementById('send').click();"
                " await until(() => document.getElementById('send').dataset.mode === 'stop', 15000);"
                + TYPE.format(text="'Also check an empty list.'") + " return 1")
        planner.holding.clear()
        finished = page.js("""
            await until(() => document.querySelectorAll('[data-part=np-messages] .np-msg[data-who=planner]').length === 2, 60000);
            await until(() => document.getElementById('send').dataset.mode === 'send', 30000);
            return {box: document.getElementById('input').value, composer: document.getElementById('box').hidden,
                    send: document.getElementById('send').disabled}""")
        assert not page.errors, page.errors
    finally:
        planner.holding.clear()
        page.close()
    assert lost["state"] == "unsent"
    assert lost["box"] == "Pagination drops the last partial page."
    from harness.haskap_agents import planner as new_planner
    assert len(new_planner.listing()) == 1, "the resend opened another"
    v = new_planner.get(cid)
    assert [m["text"] for m in v["messages"] if m["who"] == "person"] == [
        "Pagination drops the last partial page.", "No pages; raise ValueError."]
    assert finished == {"box": "Also check an empty list.", "composer": False, "send": False}, finished


# Opened again while the server (or the gateway in front of it) answers only with an error page
# for a moment, a finished conversation is drawn again by the page's own poll once the server
# answers, with no reload and nothing sent again: never a blank page.
def test_a_conversation_drawn_while_the_server_did_not_answer_comes_back_by_itself(journey, tmp_path):
    from harness.decide import spec_session
    from tests.support.browser import Page

    root = Path(journey["state"].tickets_root)
    s = spec_session.Session(session_id="spec-back-by-itself", objective="Pagination drops the last page.")
    spec_session.append(s, "human", s.objective)
    spec_session.append(s, "spec", "Which page size do you use?")
    spec_session.save(s, root)
    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, journey, f"/#session/{s.session_id}")
        A = "[data-part=message][data-who=agent]:not([data-state=working]) .txt"
        page.js(f"await until(() => document.querySelector('{A}'), 30000); return 1")
        # For 1.5 s every request is answered as a gateway answers for a server that does not.
        page.js("""const real = window.fetch, until_ = Date.now() + 1500;
            window.fetch = async (u, o) => Date.now() < until_ ? new Response('Haskap is not responding.', {status: 503})
              : real(u, o); return 1""")
        page.goto(f"{journey['base']}/#session/{s.session_id}")
        got = page.js(f"""const blank = await until(() => !document.querySelector('{A}'), 3000).then(() => true, () => false);
            const back = await until(() => document.querySelector('{A}'), 10000).then(e => e.innerText, () => '');
            return {{blank, back, thread: document.getElementById('thread').innerText.slice(0, 300)}}""")
    finally:
        page.close()
    assert got["blank"], "the page's read did not fail: nothing was checked"
    assert got["back"] == "Which page size do you use?", got
    again = spec_session.load(root, s.session_id)
    assert [t.who for t in again.turns] == ["human", "spec"] and not again.run_ids


# The Connect GitHub dialog takes focus, is named, wraps Tab and closes on Escape back
# to its opener; faint text reaches 4.5:1; at phone width the drawer closes by its scrim
# and by Escape; a page for a run that does not exist opens without a script error. The run
# tabs' keyboard use is tests/ui/test_run_tabs.py's.
def test_dialogs_and_the_drawer_work_by_keyboard_and_on_a_phone(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, journey)
        dialog = page.js("""
            const opener = await until(() => document.querySelector('[data-part=first-run-step][data-key="1"] button'));
            opener.focus(); opener.click();
            const sh = await until(() => document.querySelector('.modal [role=dialog]'));
            // The dialog moves focus into itself once it is drawn.
            const inside = await until(() => sh.contains(document.activeElement), 5000).then(() => true, () => false);
            const named = document.getElementById(sh.getAttribute('aria-labelledby')).textContent;
            const f = [...sh.querySelectorAll('button,input')].filter(x => !x.disabled);
            f[f.length - 1].focus();
            f[f.length - 1].dispatchEvent(new KeyboardEvent('keydown', {key: 'Tab', bubbles: true}));
            const wrapped = document.activeElement === f[0];
            sh.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
            const closed = await until(() => !document.querySelector('.modal'), 5000).then(() => true, () => false);
            return {inside, named, modal: sh.getAttribute('aria-modal'), wrapped,
                    closed, back: document.activeElement === opener};""")
        colours = page.js("""
            const lum = hex => { const c = hex.trim().match(/\\w\\w/g).map(x => parseInt(x, 16) / 255)
              .map(v => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
              return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]; };
            const css = getComputedStyle(document.documentElement);
            const ratio = (a, b) => { const [x, y] = [lum(css.getPropertyValue(a)), lum(css.getPropertyValue(b))].sort((p, q) => q - p);
              return (x + 0.05) / (y + 0.05); };
            return {faint: ratio('--faint', '--bg'), side: ratio('--faint', '--side'),
                    liga: getComputedStyle(document.body).fontVariantLigatures};""")
        page.size(390, 800)
        drawer = page.js("""
            document.getElementById('menu').click();
            const open1 = getComputedStyle(document.getElementById('side')).display !== 'none';
            document.getElementById('scrim').click();
            const shut1 = getComputedStyle(document.getElementById('side')).display === 'none';
            document.getElementById('menu').click();
            document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
            const shut2 = getComputedStyle(document.getElementById('side')).display === 'none';
            return {open1, shut1, shut2};""")
        # An old run page's address is an address of no page now (M13 S4): said, without errors.
        page.goto(journey["base"] + "/#run/run-none")
        page.size(1280, 900)
        page.js("await until(() => document.querySelector('[data-part=not-found]')); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert dialog == {"inside": True, "named": "Connect GitHub", "modal": "true", "wrapped": True,
                      "closed": True, "back": True}, dialog
    assert colours["faint"] >= 4.5 and colours["side"] >= 4.5, colours
    assert colours["liga"] == "none"
    assert drawer == {"open1": True, "shut1": True, "shut2": True}, drawer


