# tests/ui/test_notifications_ui.py
# Purpose: Checks in Chrome the one notification layer (harness/ui/page/notifications.js) over the
#   list Haskap keeps (harness.runtime.notifications): the bell in the sidebar's foot with its
#   count (amber while something needs you) and its panel (Needs you first, then Earlier; Mark all
#   read, Clear earlier, Settings, Dismiss); a Needs-you card stays with its button while a Done
#   card goes after 20 s; no card for the conversation open in a focused page (its item read at
#   once); the title's "(N) " while away; a Saved line of its own above the message box, never a
#   card or in the list; the browser's notification while away (grouped, tagged by the event,
#   never in quiet hours); Settings > Notifications; and the phone width (one card, "N more").
# Used by: pytest (scripts/run_tests.py collects it). The real UI server runs over tmp_path (no
#   model, no provider, no outside service); events are recorded in the list as the watcher would.
#   HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from harness.runtime import notifications as store
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui.test_catalog_and_results import ui  # noqa: F401 - the fixture

ROOT = Path(__file__).resolve().parents[2]

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("notifications")
CARDS = """return [...document.querySelectorAll('#toasts > .toast')].map(t => ({id: t.dataset.id, kind: t.dataset.kind,
  part: t.dataset.part, hidden: t.hidden, text: t.innerText, life: t.dataset.life || '',
  bar: !!t.querySelector('.toast-life')}))"""
# Away: the window loses focus (as when another window or tab is in front).
AWAY = "document.hasFocus = () => false; window.dispatchEvent(new Event('blur')); return 1"
BACK = "delete document.hasFocus; window.dispatchEvent(new Event('focus')); return 1"


def _open(server, tmp_path, w=1280, h=900, name="chrome"):
    page = Page(tmp_path / name, w, h)
    # A focused window, as a person at the computer has.
    page.call("Emulation.setFocusEmulationEnabled", enabled=True)
    signin.open_signed_in(page, server, "/")
    page.js("await until(() => typeof NOTIF === 'object' && NOTIF.loaded, 20000); return 1")
    return page


def _shot(page, name):
    if SHOTS.parts:
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / f"{name}.png")


def _poll(page):
    return page.js("await notifPoll(); return 1")


# Saves a conversation with Haskap asking `objective`, with Haskap's question. Returns: its id.
def _conversation(server, objective):
    import secrets

    from harness.haskap_agents import conversation

    cid = "planner-" + secrets.token_hex(8)
    folder = conversation.store()
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"id": cid, "kind": "planner", "version": 1, "request": objective,
           "messages": [{"who": "person", "text": objective, "at": 1.0},
                        {"who": "planner", "text": "Which file should change?", "at": 2.0}],
           "runs": [], "created": 1.0, "updated": 2.0, "state": "open"}
    (folder / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return cid


def test_the_bell_its_count_its_panel_and_the_title_while_away(ui, tmp_path):  # noqa: F811
    old = store.record("done", "Signed in to Hugging Face", "Paper Writer can use your Hugging Face account now.",
                       "Catalog · Paper Writer", read=True)
    need = store.record("approval", "Approval needed", "Haskap wants to push 4 commits to acme/widgets.",
                        "Conversation · Fix the login bug", key="run:r1:decide", action="Review",
                        open={"kind": "entryrun", "id": "r1"})
    page = _open(ui, tmp_path)
    try:
        bell = page.js("""const b = await until(() => document.querySelector('.side .foot #notif-bell'));
          const c = b.querySelector('.notif-count');
          return {label: b.getAttribute('aria-label'), count: c.textContent, shown: !c.hidden, amber: c.classList.contains('needs'),
            beforeHelp: b.nextElementSibling && b.nextElementSibling.id}""")
        assert bell == {"label": "Notifications: 1 needs you", "count": "1", "shown": True, "amber": True,
                        "beforeHelp": "nav-help"}, bell
        # On opening, what needs you and was not read is a card, with its button; it stays.
        cards = page.js("await until(() => document.querySelector('#toasts > .toast')); " + CARDS)
        assert len(cards) == 1 and cards[0]["id"] == need["id"] and cards[0]["kind"] == "needs", cards
        assert "Review" in cards[0]["text"] and "Stays until you act" in cards[0]["text"] and not cards[0]["bar"], cards
        _shot(page, "needs-card-desktop")
        # The panel: Needs you first, then Earlier; each row's where and when; its links.
        page.click("#notif-bell")
        panel = page.js("""const p = await until(() => document.querySelector('[data-part=notif-panel]'));
          const r = p.getBoundingClientRect(), b = document.getElementById('notif-bell').getBoundingClientRect();
          return {secs: [...p.querySelectorAll('.notif-sec')].map(s => s.innerText.trim()),
            rows: [...p.querySelectorAll('[data-part=notif-row]')].map(x => [x.dataset.id, x.dataset.kind, x.innerText]),
            links: [...p.querySelectorAll('.set-link')].map(x => x.innerText), foot: p.querySelector('.notif-foot span').innerText,
            above: r.bottom <= b.top + 1, inside: r.left >= 0 && r.right <= innerWidth,
            expanded: document.getElementById('notif-bell').getAttribute('aria-expanded')}""")
        assert [s.upper() for s in panel["secs"]] == ["NEEDS YOU · 1", "EARLIER"], panel
        assert [r[0] for r in panel["rows"]] == [need["id"], old["id"]] and panel["rows"][0][1] == "needs", panel
        assert "Conversation · Fix the login bug · just now" in panel["rows"][0][2] and "Review" in panel["rows"][0][2], panel
        assert panel["links"] == ["Mark all read", "Clear earlier", "Settings"] and panel["foot"] == "Haskap keeps the last 50.", panel
        assert panel["above"] and panel["inside"] and panel["expanded"] == "true", panel
        _shot(page, "panel-desktop")
        # Dismiss: gone from the list Haskap keeps (every tab and device agrees).
        page.js(f"document.querySelector('[data-part=notif-row][data-id=\"{old['id']}\"] [data-part=notif-dismiss]').click();"
                f" await until(() => !document.querySelector('[data-part=notif-row][data-id=\"{old['id']}\"]')); return 1")
        assert [i["id"] for i in store.view()["items"]] == [need["id"]]
        page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}));"
                " document.querySelector('[data-part=notif-panel]').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
                " await until(() => !document.querySelector('[data-part=notif-panel]')); return 1")
        # Away: the title starts with what needs you; back, it does not.
        assert not page.js("return document.title").startswith("(")
        page.js(AWAY)
        assert page.js("await until(() => document.title.startsWith('(1) ')); return document.title").startswith("(1) ")
        page.js(BACK)
        assert not page.js("await until(() => !document.title.startsWith('(')); return document.title").startswith("(")
        # A card's ×: the card closes, the item stays in the list, read.
        page.js("document.querySelector('#toasts > .toast [data-part=notif-card-close]').click(); await until(() => !document.querySelector('#toasts > .toast'));"
                " await until(async () => (await api('/api/notifications')).unread === 0); return 1")
        v = store.view()
        assert [(i["id"], i["read"], i["done"]) for i in v["items"]] == [(need["id"], True, False)] and v["needs"] == 1
        assert not page.errors, page.errors
    finally:
        page.close()


def test_no_card_for_the_open_conversation_and_a_done_card_goes(ui, tmp_path):  # noqa: F811
    here = _conversation(ui, "Plan the onboarding redesign")
    elsewhere = _conversation(ui, "Fix the login bug")
    page = _open(ui, tmp_path)
    try:
        page.js(f"open('planner', {here!r}); await until(() => view.kind === 'planner' && view.id === {here!r}); return 1")
        a = store.record("done", "Haskap answered", "Plan the onboarding redesign", "Conversation",
                         conversation=here, open={"kind": "planner", "id": here}, part="turn-toast")
        q = store.record("question", "A question for you", "Haskap is waiting for your answer.",
                         "Conversation · Plan the onboarding redesign", conversation=here, key=f"planner:{here}:ask", action="Answer")
        _poll(page)
        page.js("await until(async () => { await notifPoll(); return NOTIF.items.length === 2 && NOTIF.items.every(i => i.read); }); return 1")
        assert page.js(CARDS) == [], "nothing pops up about the open conversation"
        by = {i["id"]: i for i in store.view()["items"]}
        assert by[a["id"]]["read"] and by[q["id"]]["read"] and not by[q["id"]]["done"], by
        # From another conversation: a Done card, with its 20 s bar; hovering holds it.
        b = store.record("done", "Haskap answered", "Fix the login bug", "Conversation",
                         conversation=elsewhere, open={"kind": "planner", "id": elsewhere}, part="turn-toast")
        cards = page.js("await until(async () => { await notifPoll(); return document.querySelector('#toasts > .toast'); }); " + CARDS)
        assert [(c["id"], c["kind"], c["part"], c["life"], c["bar"]) for c in cards] == [(b["id"], "done", "turn-toast", "20000", True)], cards
        assert cards[0]["text"].startswith("Haskap answered\nFix the login bug"), cards
        _shot(page, "done-card-desktop")
        # It goes after 20 s; the item stays in the list, unread.
        page.js("await until(() => !document.querySelector('#toasts > .toast'), 25000); return 1", timeout=40)
        assert not next(i for i in store.view()["items"] if i["id"] == b["id"])["read"]
        # Clicking a card opens its conversation and reads it.
        c = store.record("done", "Haskap answered", "Fix the login bug", "Conversation",
                         conversation=elsewhere, open={"kind": "planner", "id": elsewhere})
        page.js("const t = await until(async () => { await notifPoll(); return document.querySelector('#toasts > .toast'); });"
                f" t.click(); await until(() => view.kind === 'planner' && view.id === {elsewhere!r}); return 1")
        page.js(f"await until(async () => (await api('/api/notifications')).items.find(i => i.id === {c['id']!r}).read); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


def test_a_saved_line_of_its_own_above_the_message_box(ui, tmp_path):  # noqa: F811
    page = _open(ui, tmp_path)
    try:
        got = page.js("""projToast('Project renamed.');
          const s = await until(() => document.querySelector('.saved-line[data-part=project-toast]'));
          const r = s.getBoundingClientRect(), m = document.querySelector('main.main').getBoundingClientRect(),
            c = document.getElementById('composer').getBoundingClientRect();
          return {text: s.innerText, inStack: !!s.closest('#toasts'), role: s.getAttribute('role'),
            centre: Math.abs((r.left + r.right) / 2 - (m.left + m.right) / 2), above: r.bottom <= c.top, cards: document.querySelectorAll('#toasts > .toast').length}""")
        assert got["text"].startswith("Project renamed.") and not got["inStack"] and got["role"] == "status", got
        assert got["centre"] < 2 and got["above"] and got["cards"] == 0, got
        _shot(page, "saved-line-desktop")
        # Moved to Trash with Undo: one line, the one before it replaced; Undo runs once.
        page.js("""window.undone = 0; notifySaved('Moved to Trash: Plan it.', {part: 'trash-toast', undo: {id: 'trash-undo', onClick: () => { window.undone++; }}});
          await until(() => document.querySelectorAll('.saved-line').length === 1 && document.getElementById('trash-undo')); return 1""")
        page.click("#trash-undo")
        assert page.js("await until(() => !document.querySelector('.saved-line[data-part=trash-toast]')); return window.undone") == 1
        # Never in the list.
        assert store.view()["items"] == [] and page.js("await notifPoll(); return NOTIF.items.length") == 0
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_browser_notification_while_away_grouped_and_never_in_quiet_hours(ui, tmp_path):  # noqa: F811
    store.save_settings({"system": True})
    page = _open(ui, tmp_path)
    try:
        page.js("""window.shown = [];
          window.Notification = class { constructor(title, o) { this.title = title; this.o = o; window.shown.push({title, body: o.body, tag: o.tag, sticky: !!o.requireInteraction}); }
            close() {} static get permission() { return 'granted'; } static requestPermission() { return Promise.resolve('granted'); } };
          return 1""")
        page.js(AWAY)
        ids = [store.record(e, t, w, "Conversation · Fix the login bug", conversation="c-1", action=a, key=k)["id"]
               for e, t, w, a, k in [("approval", "Approval needed", "Push 4 commits.", "Review", "k1"),
                                     ("question", "A question for you", "Which venue?", "Answer", "k2"),
                                     ("failed", "#142 failed a check", "Tests failed on Linux.", "Open the run", "k3")]]
        shown = page.js("await notifPoll(); await until(() => window.shown.length); return window.shown")
        assert shown == [{"title": "3 updates in Fix the login bug",
                          "body": "Approval needed · A question for you · #142 failed a check",
                          "tag": "burst-c-1", "sticky": True}], shown
        # One more, alone: its tag is its id. Finished is off by default: no notification.
        one = store.record("question", "A question for you", "Which chat?", "Catalog · Hermes", run="r9", key="k4", action="Answer")
        store.record("done", "Run finished", "Speed up the parser", "Run", run="r8")
        shown = page.js("await notifPoll(); await until(() => window.shown.length === 2); await new Promise(r => setTimeout(r, 600)); return window.shown")
        assert len(shown) == 2 and shown[1]["tag"] == one["id"] and shown[1]["title"] == "A question for you", shown
        assert shown[1]["body"] == "Which chat? · Catalog · Hermes", shown
        # The title says what needs you: four.
        assert page.js("return document.title").startswith("(4) ")
        # Quiet hours around now (a fixed 00:00 to 23:59 leaves out 23:59, as the end is not
        # quiet): nothing shows.
        now = datetime.now()
        store.save_settings({"quiet": {"on": True, "from": (now - timedelta(minutes=5)).strftime("%H:%M"),
                                       "to": (now + timedelta(minutes=5)).strftime("%H:%M")}})
        store.record("approval", "Approval needed", "Push 1 commit.", "Run", run="r7", key="k5", action="Review")
        page.js("await notifPoll(); await notifPoll(); await new Promise(r => setTimeout(r, 600)); return 1")
        assert len(page.js("return window.shown")) == 2
        page.js(BACK)
        assert ids and not page.errors, page.errors
    finally:
        page.close()


def test_settings_notifications(ui, tmp_path):  # noqa: F811
    page = _open(ui, tmp_path)
    try:
        page.js("goSection('notifications'); await until(() => document.getElementById('notif-system')); return 1")
        got = page.js("""const sw = id => { const b = document.getElementById(id);
            return [b.getAttribute('aria-checked'), getComputedStyle(b, '::after').content]; };
          return {nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText),
            current: document.querySelector('[data-part=settings-nav] a[aria-current=page]').innerText,
            heading: document.getElementById('settings-heading').innerText,
            system: sw('notif-system'), sound: sw('notif-sound'), quiet: sw('notif-quiet'),
            kinds: [...document.querySelectorAll('[data-part=notif-kinds] tbody tr')].map(r => [r.dataset.kind, r.querySelector('input').checked, r.querySelector('input').disabled]),
            times: document.querySelector('[data-part=notif-quiet-times]').hidden, tray: !!document.getElementById('notif-tray'),
            text: document.querySelector('[data-part=settings-body]').innerText}""")
        assert got["nav"] == ["Models", "Machines & keys", "Memory", "Voice & look", "Notifications", "Access & devices", "Crews", "System"], got
        assert got["current"] == "Notifications" and got["heading"] == "Notifications", got
        assert got["system"] == ["false", '"Off"'] and got["sound"] == ["false", '"Off"'] and got["quiet"] == ["false", '"Off"'], got
        assert got["kinds"] == [["approval", True, True], ["question", True, True], ["failed", True, True], ["done", False, True]], got
        assert got["times"] and not got["tray"], "the tray row is the desktop app's only"
        for words in ("Browser notifications", "What sends one", "Turn on browser notifications to choose these.",
                      "Keep the last 50", "Clear the list", "through no outside service"):
            assert words in got["text"], words
        # (The one "I" is the person's own, in the name of the switch.)
        words = got["text"].replace("Start Haskap when I log in", "")
        assert " I " not in words and not words.startswith("I "), "third person, never I"
        _shot(page, "settings-desktop")
        # Turned on: the browser is asked first (allowed here); the table can be used; saved by Haskap.
        page.js("""Object.defineProperty(window, 'Notification', {configurable: true, value: class { static get permission() { return window.perm || 'default'; }
            static requestPermission() { window.asked = true; window.perm = 'granted'; return Promise.resolve('granted'); } }}); return 1""")
        page.click("#notif-system")
        page.js("await until(() => document.getElementById('notif-system').getAttribute('aria-checked') === 'true' && !document.getElementById('notif-kind-done').disabled); return 1")
        assert page.js("return window.asked") is True and store.settings()["system"] is True
        page.click("#notif-kind-done")
        page.js("await until(() => /Finished: sends a notification/.test(document.getElementById('notif-status').innerText)); return 1")
        assert store.settings()["kinds"]["done"] is True
        page.click("#notif-sound")
        page.click("#notif-quiet")
        page.js("await until(() => !document.querySelector('[data-part=notif-quiet-times]').hidden); return 1")
        page.js("const f = document.getElementById('notif-quiet-from'); f.value = '21:30'; f.dispatchEvent(new Event('change'));"
                " await until(() => /21:30/.test(document.getElementById('notif-status').innerText)); return 1")
        s = store.settings()
        assert s["sound"] is True and s["quiet"] == {"on": True, "from": "21:30", "to": "08:00"}, s
        assert page.js("const b = document.getElementById('notif-sound'); return getComputedStyle(b, '::after').content") == '"On"'
        # The sound: six of Haskap's own, each with Play (heard whether the sound is on or off); choosing one saves it.
        # Each is its file from this server (assets/sounds/<tone>.mp3), decoded and played; a
        # stand-in AudioContext records the size of what it played.
        page.js("""window.played = []; const AC = function(){ this.state = 'running'; this.destination = {};
            this.decodeAudioData = (b, ok) => ok({bytes: b.byteLength});
            this.createBufferSource = () => ({buffer: null, connect(n){ return n; }, start(){ window.played.push(this.buffer.bytes); }}); };
            window.AudioContext = AC; notifAudio = null; return 1""")
        sizes = {p.stem: p.stat().st_size for p in (ROOT / "harness" / "ui" / "assets" / "sounds").glob("*.mp3")}
        tones = page.js("return [...document.querySelectorAll('[data-part=notif-tones] .notif-tone')].map(r => [r.dataset.tone, r.querySelector('input').checked, r.querySelector('button').innerText])")
        assert [t[0] for t in tones] == ["soft-ping", "double-chime", "rising-sparkle", "wooden-tick",
                                         "friendly-bloop", "glass-triad"] and tones[0][1] is True, tones
        assert set(sizes) == {t[0] for t in tones} and all(t[2] == "Play" for t in tones), (sizes, tones)
        page.click("[data-play=double-chime]")
        page.js("await until(() => /Playing Double chime/.test(document.getElementById('notif-status').innerText) && window.played.length); return 1")
        assert page.js("return window.played") == [sizes["double-chime"]]
        assert store.settings()["tone"] == "soft-ping"
        page.click("#notif-tone-glass-triad")
        page.js("await until(() => document.getElementById('notif-status').innerText === ''); return 1")
        assert store.settings()["tone"] == "glass-triad"
        _shot(page, "settings-sounds")
        page.js("window.played = []; notifSound(); await until(() => window.played.length); return 1")
        assert page.js("return window.played") == [sizes["glass-triad"]]
        # Clear the list asks first: Keep it keeps; Clear clears what finished, not what needs you.
        need = store.record("approval", "Approval needed", key="k1", action="Review")
        store.record("done", "Run finished")
        page.click("#notif-clear-list")
        page.js("await until(() => document.querySelector('[data-part=notif-clear-pop]')); return 1")
        assert "What still needs you stays" in page.js("return document.querySelector('[data-part=notif-clear-pop]').innerText")
        page.click("#notif-clear-keep")
        assert len(store.view()["items"]) == 2
        page.click("#notif-clear-list")
        page.js("await until(() => document.getElementById('notif-clear-yes')); return 1")
        page.click("#notif-clear-yes")
        page.js("await until(() => /The list is cleared/.test(document.getElementById('notif-status').innerText)); return 1")
        assert [i["id"] for i in store.view()["items"]] == [need["id"]]
        # The panel's Settings link opens this section.
        page.js("goSection('models'); await until(() => document.getElementById('settings-heading').innerText === 'Models'); return 1")
        page.click("#notif-bell")
        page.js("document.querySelector('[data-part=notif-settings]').click();"
                " await until(() => document.getElementById('notif-system')); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


def test_at_phone_width_one_card_and_the_rest_in_the_list(ui, tmp_path):  # noqa: F811
    for n in range(3):
        store.record("approval", "Approval needed", f"Push {n + 1} commits to acme/widgets.", "Run",
                     key=f"k{n}", action="Review", run=f"r{n}")
    page = _open(ui, tmp_path, 390, 844, "phone")
    try:
        got = page.js("""await until(() => document.querySelectorAll('#toasts > .toast').length === 3);
          const shown = [...document.querySelectorAll('#toasts > .toast')].filter(t => !t.hidden);
          const more = document.querySelector('[data-part=notif-more]'), r = shown[0].getBoundingClientRect();
          return {shown: shown.length, more: more && more.innerText, inside: r.left >= 0 && r.right <= innerWidth,
            scroll: document.documentElement.scrollWidth > innerWidth + 1}""")
        assert got == {"shown": 1, "more": "2 more in Notifications", "inside": True, "scroll": False}, got
        _shot(page, "phone-card")
        # "2 more" opens the list, inside the screen.
        page.click("[data-part=notif-more]")
        panel = page.js("""const p = await until(() => document.querySelector('[data-part=notif-panel]')); const r = p.getBoundingClientRect();
          return {rows: p.querySelectorAll('[data-part=notif-row]').length, inside: r.left >= 0 && r.right <= innerWidth && r.top >= 0,
            scroll: document.documentElement.scrollWidth > innerWidth + 1}""")
        assert panel == {"rows": 3, "inside": True, "scroll": False}, panel
        _shot(page, "phone-panel")
        # A Saved line at phone width: at the top, inside the screen.
        line = page.js("""notifySaved('Conversation renamed.'); const s = await until(() => document.querySelector('.saved-line'));
          const r = s.getBoundingClientRect(); return {inside: r.left >= 0 && r.right <= innerWidth, top: r.top < 120}""")
        assert line == {"inside": True, "top": True}, line
        assert not page.errors, json.dumps(page.errors)
    finally:
        page.close()
