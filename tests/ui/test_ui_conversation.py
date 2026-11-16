# tests/ui/test_ui_conversation.py
# Purpose: Checks the Task Planner conversation through the real page, on the stand-ins.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/access/test_remote_access.py (TYPE, _signed_in_here),
#   tests/installation/test_exec_hosts.py (_signed_in),
#   tests/journeys/test_subscription_journey.py (_signed_in),
#   tests/providers/test_provider_keys.py (TYPE, _session, _signed_in),
#   tests/ui/test_composer_stop.py (TYPE, _signed_in), tests/ui/test_help_sections.py
#   (_signed_in), tests/ui/test_settings_ui.py (_signed_in),
#   tests/ui/test_usability_pass.py (_signed_in), tests/ui/test_workflow_pages.py
#   (_signed_in).
#
# What a person does: send a message, wait while the agent works, reload, go elsewhere
# and come back, open it in another client, lose the connection, retry a failed turn,
# type while the agent is still answering.
# Each is checked against what the server recorded, not only against what the page drew.
# The conversation box sends to the Task Planner (harness.haskap_agents; its client is the
# stand-in of tests/support/planner_standin.py): a lost first answer resent is one
# conversation, and text typed while it answers is kept. The earlier Task Planner's
# conversation page (its working turn, its answer, a failed turn and a rejected key said as
# before, with no retry of its own now) is reached on purpose through its own routes
# (tests/support/earlier_planner.py).

from __future__ import annotations

import os
from pathlib import Path

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import earlier_planner, planner_standin, signin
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


# Returns the server state's view of conversation `sid` (session_view of the saved
# session), read in process.
def _session(journey, sid):
    state = journey["state"]
    return state.session_view(__import__("harness.decide.spec_session", fromlist=["x"])
                              .load(state.tickets_root, sid))


TYPE = ("{{ const i = document.getElementById('input'); i.value = {text};"
        " i.dispatchEvent(new Event('input')); }}")


# A running turn shows its activity, ticking clock and Stop control, survives a reload
# and a trip through the list, refuses a second client's message as busy, then answers
# with rendered Markdown under the Haskap logo avatar.
# Also: Enter while an input method composes sends nothing, and the planner line names
# the model, billing and spending limit the conversation recorded.
def test_a_turn_is_the_server_s_and_survives_reload_navigation_and_a_second_client(journey, tmp_path,
                                                                                   monkeypatch):
    from tests.support.browser import Page

    planner_standin.install(monkeypatch)
    journey["spec_hold"].write_text("hold")
    page = Page(tmp_path / "chrome")
    try:
        _signed_in(page, journey)
        # What the conversation runs on and may spend, before its first turn.
        allowance = page.js("return (await until(() => document.getElementById('planner-line').textContent))")
        # Enter while an input method is composing picks a candidate: not sent.
        page.js(TYPE.format(text="'Pagination drops the last partial page.'")
                + " const i = document.getElementById('input');"
                " i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true}));"
                # An absence window, deliberately fixed: nothing is sent in it.
                " await new Promise(r => setTimeout(r, 400));"
                " if (location.hash.startsWith('#session/') || location.hash.startsWith('#planner/'))"
                " throw new Error('sent while composing'); return 1")
        # The earlier Task Planner's conversation, started through its own route.
        sid = earlier_planner.start(page)
        during = page.js("""
            const W = () => document.querySelector('.working-turn');
            await until(() => W() && W().textContent.includes('Read src/paginate.py'), 30000);
            const t1 = W().querySelector('[data-since]').textContent;
            // Deliberately fixed: long enough for the clock to tick on its own.
            await new Promise(r => setTimeout(r, 2200));
            return {text: W().textContent, ticked: W().querySelector('[data-since]').textContent !== t1,
                    doing: W().textContent.includes(TURN_DOING.first), state: W().dataset.state,
                    send: [document.getElementById('send').dataset.mode,
                           document.getElementById('send').getAttribute('aria-label'),
                           document.getElementById('send').disabled],
                    box: document.getElementById('input').value,
                    mine: [...document.querySelectorAll('[data-part=message][data-who=person] .txt')].map(x => x.textContent),
                    chips: document.getElementById('hdrright').textContent};""")
        # Reload: the page asks the server, which says the turn is running.
        page.goto(journey["base"] + "/#session/" + sid)
        reloaded = page.js("await until(() => document.querySelector('.working-turn'), 15000);"
                           " return document.getElementById('send').dataset.mode")
        # Elsewhere and back, through the list.
        back = page.js("document.getElementById('newchat').click();"
                       " await until(() => document.querySelector('[data-part=welcome] h2'));"
                       f" (await until(() => document.querySelector('#side [data-part=side-row][href=\"#session/{sid}\"]'))).click();"
                       " await until(() => document.querySelector('.working-turn')); return 1")
        # A second client: the server refuses another message while the
        # agent works, and says the text is kept.
        busy = page.js(f"""
            const r = await post('/api/session/{sid}/turn', {{text: 'from another tab', request_id: requestId()}});
            return r;""")
        journey["spec_hold"].unlink()
        answered = page.js("""
            const A = '[data-part=message][data-who=agent]:not([data-state=working]) .txt';
            await until(() => document.querySelector(A + ' code'), 30000);
            await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 60000);
            const md = document.querySelector(A);
            return {code: md.querySelector('code').textContent, strong: !!md.querySelector('strong'),
                    items: md.querySelectorAll('li').length, raw: md.textContent.includes('**'),
                    working: !!document.querySelector('.working-turn')};""")
        # The spec agent's avatar is the themed logo, named apart from the agent; the person's
        # messages carry no avatar at all (their side is the right-aligned bubbles).
        avatar = page.js("""const av = document.querySelector('[data-part=message][data-who=agent] [data-part=avatar]'), img = av.querySelector('img');
            const r = av.getBoundingClientRect();
            const who = av.parentElement.querySelector('[data-part=author]').getBoundingClientRect();
            return {src: img.getAttribute('src'), alt: img.alt, loaded: img.complete && img.naturalWidth > 0,
                    text: av.textContent, hidden: av.getAttribute('aria-hidden'),
                    who: av.parentElement.querySelector('[data-part=author]').textContent,
                    size: [r.width, r.height], top: Math.abs(r.top - who.top),
                    disc: getComputedStyle(av).backgroundColor, ratio: img.naturalWidth / img.naturalHeight,
                    shown: img.getBoundingClientRect().width / img.getBoundingClientRect().height,
                    personAvatars: document.querySelectorAll('[data-part=message][data-who=person] [data-part=avatar]').length,
                    brandMark: document.body.dataset.brandLogo || '',
                    letters: [...document.querySelectorAll('[data-part=message] [data-part=avatar]')].map(a => a.textContent).filter(Boolean)}""")
        page.screenshot(tmp_path / "conversation.png")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(SHOTS / "conversation.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        journey["spec_hold"].unlink(missing_ok=True)
    assert allowance.startswith("Haskap runs on ") and ". Billed through " in allowance, allowance
    assert "API spending limit for this conversation: $" in allowance and "may spend" not in allowance, allowance
    # The conversation recorded the model and the spending limit shown.
    from harness.decide import spec_session as _ss
    rec = _ss.load(journey["state"].tickets_root, sid).planner
    assert rec["model"] and f"${rec['allowance_usd']:.2f}" in allowance, (rec, allowance)
    # The agent's own row says what it is doing for a first turn, and its clock runs.
    assert during["state"] == "working" and during["doing"] and during["ticked"], during
    # While it works, the composer's control is Stop (the one stop action).
    assert during["send"] == ["stop", "Stop generating", False] and during["box"] == ""
    assert during["mine"] == ["Pagination drops the last partial page."]
    # The header names the repository; the state is the agent's own row.
    assert "widgets" in during["chips"] and "spend" not in during["chips"].lower()
    assert "answering" not in during["chips"].lower() and "Waiting" not in during["chips"]
    assert reloaded == "stop" and back == 1
    assert busy["kind"] == "busy" and "kept in the box" in busy["recovery"]
    assert answered == {"code": "src/paginate.py", "strong": True, "items": 2, "raw": False,
                        "working": False}
    # The avatar is the theme's own logo (the default one here), its URL carrying its
    # version (harness/ui/asset_version.py), and it follows the appearance preferences.
    assert avatar["src"].split("?v=")[0] == "/assets/logo-default.png" and avatar["loaded"] and avatar["text"] == ""
    assert avatar["alt"] == "Haskap" and avatar["who"] == "Haskap" and avatar["hidden"] is None
    assert avatar["size"] == [28, 28] and avatar["top"] <= 2, avatar
    # The logo sits on a light disc of its own, legible in either theme (not
    # an agent's coloured letter disc): its luminance, not its exact shade.
    disc = [int(v) / 255 for v in avatar["disc"].removeprefix("rgb(").rstrip(")").split(",")[:3]]
    lin = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in disc]
    assert 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2] > 0.85, avatar
    assert abs(avatar["shown"] - avatar["ratio"]) < 0.08, avatar
    # The person's messages need no avatar: their side is told by the right-aligned
    # bubbles, and no avatar spells AI.
    assert avatar["personAvatars"] == 0
    assert avatar["letters"] == []
    s = _session(journey, sid)
    assert [t["who"] for t in s["turns"]] == ["human", "spec"]
    assert "from another tab" not in [t["text"] for t in s["turns"]]


# A failed turn says the saved message can be retried and was not sent twice; Retry
# pressed twice makes one retry and one answer, with the message saved once.
def test_a_failed_turn_keeps_the_message_and_is_retried_once(journey, tmp_path, monkeypatch):
    from tests.support.browser import Page

    planner_standin.install(monkeypatch)
    journey["spec_fail"].write_text("fail")
    page = Page(tmp_path / "chrome")
    try:
        _signed_in(page, journey)
        page.js(TYPE.format(text="'Pagination drops the last partial page.'") + " return 1")
        earlier_planner.start(page)
        failed = page.js("""
            await until(() => document.getElementById('failed-turn'), 60000);
            const c = document.getElementById('failed-turn');
            return {text: c.textContent, state: c.dataset.state,
                    mine: [...document.querySelectorAll('[data-part=message][data-who=person] .txt')].map(x => x.textContent),
                    box: document.getElementById('input').value};""")
        sid = page.js("return location.hash.split('/')[1]")
        journey["spec_fail"].unlink()
        retries = page.js("return document.querySelectorAll('#retry-turn').length")
        # Retried through its own route, the same request twice: one request, one paid turn.
        earlier_planner.retry(page, sid, "retry-once")
        earlier_planner.retry(page, sid, "retry-once")
        page.js("await until(() => document.querySelector('[data-part=message][data-who=agent]:not([data-state=working]) .txt'), 60000);"
                " await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 60000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
        journey["spec_fail"].unlink(missing_ok=True)
    # The page says what happened and that the conversation goes on with the Task Planner; the
    # earlier planner's turn is not offered for retry there.
    assert failed["state"] == "provider_unavailable" and "no longer answers here" in failed["text"], failed
    assert "ConversationRunError" not in failed["text"] and retries == 0
    assert failed["mine"] == ["Pagination drops the last partial page."] and failed["box"] == ""
    s = _session(journey, sid)
    assert [t["who"] for t in s["turns"]] == ["human", "spec"], "the message was saved twice"
    assert len(s["run_ids"]) == 2, "one failed turn and one retry, not two retries"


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
        page.js("await until(() => document.querySelector('[data-part=np-messages] .np-msg[data-who=planner]'), 60000);"
                " await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 60000); return 1")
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


# When Anthropic rejects the key, the failed turn says so and how to fix it, is listed
# as an error and not as waiting for an answer, keeps secrets and variable names off the
# page, shows the detail under Error details, and one explicit retry after the fix
# answers.
def test_a_rejected_key_says_so_offers_an_explicit_retry_and_keeps_secrets_out(journey, tmp_path,
                                                                             monkeypatch):
    from tests.support.browser import Page

    planner_standin.install(monkeypatch)
    auth_fail = Path(os.environ["HASKAP_JOURNEY_AUTH_FAIL"])
    auth_fail.write_text("rejected")
    page = Page(tmp_path / "chrome")
    try:
        _signed_in(page, journey)
        page.js(TYPE.format(text="'Pagination drops the last partial page.'") + " return 1")
        sid = earlier_planner.start(page)
        page.js("await until(() => document.getElementById('failed-turn'), 60000); return 1")
        # Reload after the failure: the same state, read from the server.
        page.goto(journey["base"] + "/#session/" + sid)
        seen = page.js("""
            await until(() => document.getElementById('failed-turn'), 15000);
            await until(() => document.querySelectorAll('#side [data-part=side-row]').length, 15000);
            const conv = [...document.querySelectorAll('#side [data-part=side-row]')].map(c => c.textContent).join(' | ');
            return {turn: document.getElementById('failed-turn').innerText,
                    row: document.querySelector(`#side [data-part=side-row][href="#session/${location.hash.split('/')[1]}"]`).dataset.state,
                    header: document.getElementById('title').innerText + ' ' + document.getElementById('hdrright').innerText,
                    sidebar: conv,
                    hint: document.getElementById('hint').innerText,
                    retries: document.querySelectorAll('#retry-turn').length,
                    html: document.documentElement.outerHTML};""")
        details = page.js("document.getElementById('error-details').click();"
                          " return (await until(() => document.querySelector('.modal'))).innerText")
        page.js("document.querySelector('.modal').remove(); return 1")
        # The key is corrected (the stand-in's switch), then retried explicitly, through the
        # earlier planner's own route.
        auth_fail.unlink()
        earlier_planner.retry(page, sid, "retry-key")
        page.js("await until(() => document.querySelector('[data-part=message][data-who=agent]:not([data-state=working]) .txt'), 60000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
        auth_fail.unlink(missing_ok=True)
    turn = seen["turn"]
    assert "Anthropic rejected the API key." in turn and "no longer answers here" in turn
    assert "Manage API key" in turn, "the place that fixes it is one click away"
    # Variable names and file paths are nowhere on the page: the connection to fix is one link away.
    assert "ANTHROPIC_API_KEY" not in turn and ".env" not in turn
    assert "ANTHROPIC_API_KEY" not in details and ".env" not in details
    assert "unavailable" not in turn.lower() and "AuthenticationError" not in turn
    assert seen["retries"] == 0
    for where in ("header", "hint"):
        assert "Waiting for your answer" not in seen[where], (where, seen[where])
    # Listed as a failed turn (the error state), never as waiting for an answer (warn).
    assert seen["row"] == "err", seen["sidebar"]
    assert "AuthenticationError" in details and "authentication_error" in details
    for secret in ("sk-standin-not-a-key",):
        assert secret not in seen["html"] and secret not in details
    import time
    for _ in range(60):
        s = _session(journey, sid)
        if s["operation"]["state"] != "running":
            break
        time.sleep(0.5)
    assert [t["who"] for t in s["turns"]] == ["human", "spec"], "the message was saved once"
    assert len(s["run_ids"]) == 2 and s["operation"]["state"] == "completed"
