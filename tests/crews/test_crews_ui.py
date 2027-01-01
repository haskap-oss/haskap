# tests/crews/test_crews_ui.py
# Purpose: Checks Crews in a real Chrome (harness/ui/page/crews.js) on the stand-ins, with a
#   second Haskap in this process on real Iroh (127.0.0.1, no relay, no discovery): Settings,
#   Crews off (its switch opens Turn on Crews, which asks for a name and the password and keeps
#   Crews off when cancelled), then on (your name, Your people, the rules new crews start with,
#   a default changed and kept), adding a person through the link and the six emoji; a
#   conversation where @mentioning that person makes it a crew (the @ list offers them), its
#   strip, a teammate's message on the left with their name and initials, and Crew settings for
#   the lead (a rule changed says so in the chat); on a member's Haskap the strip names the host,
#   Crew settings' rules are the lead's and Leave is offered. The emailed-code part of turning on
#   is checked over HTTP in test_crews_routes.py.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import secrets
import threading
import time

import pytest

from harness.crews import node as node_mod
from harness.crews import rules
from harness.runtime import confine
from tests.crews.conftest import Haskap, until
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder

pytest.importorskip("iroh")

SHOTS = shots_folder("crews-ui")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def _page(journey, tmp_path):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / "chrome")
    _signed_in(page, journey)
    return page


def _shot(page, name, width=1280, height=900):
    if SHOTS.name:
        page.size(width, height)
        page.shot(SHOTS / name)


# Turns the UI server's Crews on as Ray Lee (the emailed code is test_crews_routes.py's).
# Returns: its node.
def _crews_on():
    node = node_mod.current() or node_mod.start_current()
    node.local = True
    node.place.turn_on("Ray Lee")
    node.start()
    return node


# Adds the UI server's Haskap and ``other`` to each other (the link and the emoji, in Python).
def _added(node, other):
    made = node.make_link()
    joined = other.node.open_link(made["link"])
    node.match(made["adding"]["id"])
    other.node.match(joined["id"])
    until(lambda: node.place.person(other.id) and node.place.person(other.id)["addrs"])


def _conversation(request="Build Pantry Pal"):
    from harness.haskap_agents import conversation

    cid = f"planner-{secrets.token_hex(8)}"
    doc = {"version": 1, "id": cid, "kind": "planner", "created": time.time(),
           "updated": time.time(), "connection": "claude-code/x", "host": "claude-code",
           "state": "open", "messages": [{"who": "person", "text": request, "at": time.time()},
                                         {"who": "planner", "text": "Who is in it?",
                                          "at": time.time()}],
           "guests": [], "cards": [], "suggestions": [], "request": request,
           "usage": {"turns": 0, "input_tokens": 0, "output_tokens": 0}}
    root = conversation.store()
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return cid


@pytest.fixture
def sam(tmp_path):
    h = Haskap(tmp_path / "others", "Sam Rivera", local_iroh=True)
    yield h
    h.node.stop()


def test_settings_crews_turns_on_adds_a_person_and_keeps_your_defaults(journey, tmp_path, sam):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/crews';"
                " await until(() => document.getElementById('crews-switch-row'), 15000); return 1")
        off = page.js("""return {row: document.getElementById('crews-switch-row').innerText,
            lead: document.querySelector('[data-part=settings-lead]').innerText,
            nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText),
            people: !!document.getElementById('crews-people')}""")
        _shot(page, "settings-off.png")
        # The switch asks first: a name and the password; Cancel keeps Crews off.
        page.js("document.getElementById('crews-switch-button').click();"
                " await until(() => document.getElementById('crews-turn-on-form')); return 1")
        dialog = page.js("""const f = document.getElementById('crews-turn-on-form');
            document.getElementById('crews-turn-on-name').value = '';
            document.getElementById('crews-turn-on-send').click();
            await until(() => f.querySelector('.wz-note'));
            return {labels: [...f.querySelectorAll('label')].map(l => l.innerText),
                    note: f.querySelector('.wz-note').innerText,
                    sw: document.getElementById('crews-switch-button').getAttribute('aria-checked')}""")
        _shot(page, "turn-on.png")
        page.js("document.querySelector('[data-part=crews-turn-on]').closest('.modal')"
                ".querySelector('[data-part=pop-close]').click(); return 1")
        assert page.js("return !document.getElementById('crews-turn-on-form')"
                       " && document.getElementById('crews-switch-button').getAttribute('aria-checked')") == "false"
        # On: your name, your people (none yet) and the rules new crews start with.
        node = _crews_on()
        page.js("render(); await until(() => document.getElementById('crews-people'), 15000); return 1")
        on = page.js("""return {row: document.getElementById('crews-switch-row').innerText,
            name: document.getElementById('crews-name-row').innerText,
            people: document.getElementById('crews-people').innerText,
            rules: [...document.querySelectorAll('#crews-defaults .set-row')].map(r => [r.querySelector('.set-t').innerText,
                     r.querySelector('[aria-pressed=true]').innerText])}""")
        _shot(page, "settings-on.png")
        line = "return document.getElementById('crews-default-max_auto').closest('.set-row').querySelector('.set-d').innerText"
        assert page.js(line).startswith("Steps can start on their own. Results are kept when")
        page.js("document.querySelector('#crews-default-max_auto button[data-value=full_auto]').click();"
                " await until(() => !document.querySelector('#crews-default-max_auto[data-busy]')); return 1")
        assert rules.defaults(node.place.root)["rules"]["max_auto"] == "full_auto"
        # The line under the rule now says what Full auto does, then the rule's note.
        assert page.js(line) == ("Steps can start on their own and every result is kept. The most "
                                 "anyone can choose. Each person can still choose to be asked more.")
        # Add a person: the link, then the six emoji once they open it, then They match.
        link = page.js("document.getElementById('crews-add').click();"
                       " return (await until(() => document.getElementById('crews-link'), 15000)).textContent")
        _shot(page, "add-link.png")
        joined = sam.node.open_link(link)
        emoji = page.js("await until(() => document.getElementById('crews-emoji'), 15000);"
                        " return {e: [...document.querySelectorAll('#crews-emoji .e')].map(x => x.textContent),"
                        " text: document.querySelector('[data-part=crews-add] .body').innerText}")
        _shot(page, "add-emoji.png")
        page.js("document.getElementById('crews-match').click(); return 1")
        sam.node.match(joined["id"])
        added = page.js("await until(() => document.getElementById('crews-add-done'), 15000);"
                        " const t = document.querySelector('[data-part=crews-add] .body').innerText;"
                        " document.getElementById('crews-add-done').click();"
                        " await until(() => document.querySelector('[data-part=crews-person]'), 15000);"
                        " return {t, people: [...document.querySelectorAll('[data-part=crews-person] .n')].map(n => n.innerText)}")
        _shot(page, "settings-person.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Off. No one can find or reach this Haskap." in off["row"] and not off["people"]
    assert "Crews" in off["nav"] and "trust" in off["lead"]
    assert dialog["labels"][:2] == ["Your name", "Haskap password"] and dialog["sw"] == "false"
    assert "name" in dialog["note"]
    assert "On. Only people you add can reach you." in on["row"] and "Ray Lee" in on["name"]
    assert "No one yet" in on["people"]
    assert on["rules"] == [["Approving a new plan", "People it affects"], ["Pausing the whole crew", "Only the lead"],
                           ["Adding people", "Anyone"], ["When someone runs out of usage", "Move their step"],
                           ["How much runs without asking", "Checks pass"],
                           ["When someone doesn't have the agent a step needs", "Use what's installed"],
                           ["Time to start a step", "1 hour"],
                           ["If they don't start it in time", "Host runs it"],
                           ["When the crew is inactive", "30 days"]]
    assert emoji["e"] == [x["emoji"] for x in joined["emoji"]] and "Sam Rivera" in emoji["text"]
    assert "Not by text message" in emoji["text"] and "[object" not in emoji["text"]
    assert "Sam Rivera is one of your people now" in added["t"] and added["people"] == ["Sam Rivera"]


def test_a_crew_conversation_for_its_host(journey, tmp_path, sam, monkeypatch):
    from harness.haskap_agents.planner import Planner

    turns = []
    monkeypatch.setattr(Planner, "run", lambda self, text, *a, **k: turns.append(text) or {})
    node = _crews_on()
    _added(node, sam)
    cid = _conversation()
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#planner/{cid}';"
                " await until(() => document.querySelector('[data-part=np-messages] .np-msg'), 15000); return 1")
        # The @ list offers your people first.
        offered = page.js("""const i = document.getElementById('input'); i.focus(); i.value = '@';
            i.selectionStart = i.selectionEnd = 1; i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => document.querySelector('[data-part=composer-mentions] .cmp-mention-opt'), 15000);
            return [...document.querySelectorAll('[data-part=composer-mentions] .cmp-mention-opt')].slice(0, 1)
              .map(o => o.innerText.replace(/\\s+/g, ' ').trim())""")
        _shot(page, "mention.png")
        page.js("""const i = document.getElementById('input'); i.value = '@Sam can you take the API?';
            i.dispatchEvent(new Event('input', {bubbles: true})); document.body.click();
            await until(() => !document.getElementById('send').disabled, 15000);
            document.getElementById('send').click();
            await until(() => document.getElementById('crew-strip'), 15000); return 1""")
        crew_id = node.crew_of_conversation(cid)["id"]
        until(lambda: sam.crew(crew_id))
        row = sam.node.say(crew_id, "On it. Starting with the contract.")
        until(lambda: any(m.get("mid") == row["mid"] for m in _conv(cid)["messages"]))
        seen = page.js("""await until(() => document.querySelector('.np-msg[data-who=teammate]'), 15000);
            const m = document.querySelector('.np-msg[data-who=teammate]');
            const mine = [...document.querySelectorAll('.np-msg[data-who=person]')].pop();
            return {strip: document.getElementById('crew-strip').innerText,
                    faces: document.querySelectorAll('#crew-strip .crew-av').length,
                    who: m.querySelector('.np-who').innerText, mark: m.dataset.mark,
                    left: m.getBoundingClientRect().left < mine.getBoundingClientRect().left,
                    placeholder: document.getElementById('input').placeholder}""")
        _shot(page, "crew-host.png")
        # Crew settings, as the lead: a rule changed for this crew alone says so in the chat.
        page.js("document.getElementById('crew-settings').click();"
                " await until(() => document.getElementById('crew-rule-max_auto')); return 1")
        settings = page.js("""const p = document.querySelector('[data-part=crew-settings]');
            return {text: p.innerText, disabled: p.querySelectorAll('.set-seg button:disabled').length,
                    leave: !!document.getElementById('crew-leave'), hand: !!document.getElementById('crew-lead-go')}""")
        _shot(page, "crew-settings-lead.png")
        page.js("document.querySelector('#crew-rule-max_auto button[data-value=ask]').click();"
                " await until(() => !document.querySelector('#crew-rule-max_auto[data-busy]')); return 1")
        assert node.place.crew_doc(crew_id)["rules"]["max_auto"] == "ask"
        until(lambda: sam.crew(crew_id)["rules"]["max_auto"] == "ask")
        page.js("document.getElementById('crew-settings-done').click(); return 1")
        note = page.js("await until(() => [...document.querySelectorAll('[data-part=np-notice]')]"
                       ".some(n => /How much runs without asking is now Ask/.test(n.innerText)), 15000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert offered and "Sam Rivera" in offered[0] and offered[0].endswith("@sam-rivera")
    assert "Build Pantry Pal" in seen["strip"] and seen["faces"] == 2
    assert "Crew settings" in seen["strip"] and "Bring people in" in seen["strip"]
    assert seen["who"] == "Sam Rivera" and seen["mark"] == "SR" and seen["left"]
    assert seen["placeholder"].startswith("Message Build Pantry Pal")
    assert turns == ["On it. Starting with the contract."], "Haskap answered Sam, not the @Sam message"
    assert settings["disabled"] == 0 and not settings["leave"] and settings["hand"]
    assert "Ray Lee" in settings["text"] and "Sam Rivera" in settings["text"] and note == 1


def test_a_crew_conversation_for_a_member(journey, tmp_path, sam):
    node = _crews_on()
    _added(node, sam)
    host_cid = sam.conversation()
    crew_id = sam.node.start_crew(host_cid, "Sam's crew")["id"]
    sam.node.bring(crew_id, node.place.my_id())
    until(lambda: node.place.crew_doc(crew_id))
    from harness.crews import chat

    chat.edit(sam.conversations, host_cid, lambda c: c["messages"].append(
        {"who": "person", "text": "Welcome, Ray.", "at": time.time()}))
    mirror = node.place.crew_doc(crew_id)["conversation"]
    until(lambda: any(m.get("text") == "Welcome, Ray." for m in _conv(mirror)["messages"]))
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#planner/{mirror}';"
                " await until(() => document.getElementById('crew-strip'), 15000); return 1")
        page.js("""const i = document.getElementById('input'); i.value = 'Thanks, Sam!';
            i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => !document.getElementById('send').disabled, 15000);
            document.getElementById('send').click(); return 1""")
        until(lambda: any(m.get("text") == "Thanks, Sam!" for m in sam.conv(host_cid)["messages"]))
        seen = page.js("""await until(() => [...document.querySelectorAll('.np-msg[data-who=person]')]
              .some(m => /Thanks, Sam!/.test(m.innerText) && !m.dataset.sending), 15000);
            const t = document.querySelector('.np-msg[data-who=teammate]');
            return {strip: document.getElementById('crew-strip').innerText, who: t.querySelector('.np-who').innerText,
                    mark: t.dataset.mark}""")
        _shot(page, "crew-member.png")
        # A key in what you say is not sent, and your message says so.
        left = page.js(f"""const i = document.getElementById('input'); i.value = 'Use {"ghp_" + "aB3d" * 9}';
            i.dispatchEvent(new Event('input', {{bubbles: true}}));
            await until(() => !document.getElementById('send').disabled, 15000);
            document.getElementById('send').click();
            const said = () => [...document.querySelectorAll('.np-msg[data-who=person]')].filter(m => m.querySelector('[data-part=crew-left-out]'));
            await until(() => said().some(m => !m.dataset.sending), 15000);
            return said().map(m => m.querySelector('[data-part=crew-left-out]').innerText)""")
        _shot(page, "crew-left-out.png")
        assert left == ["Something here looks like a secret, so your teammates get this message without it."]
        page.js("document.getElementById('crew-settings').click();"
                " await until(() => document.getElementById('crew-rule-max_auto')); return 1")
        settings = page.js("""const p = document.querySelector('[data-part=crew-settings]');
            return {text: p.innerText, all: p.querySelectorAll('[id^=crew-rule-] button').length,
                    disabled: p.querySelectorAll('[id^=crew-rule-] button:disabled').length,
                    mode: [...p.querySelectorAll('#crew-mode button')].map(b => b.innerText + (b.disabled ? ' (off)' : '')),
                    leave: !!document.getElementById('crew-leave'), pauseAll: !!document.getElementById('crew-pause-all')}""")
        _shot(page, "crew-settings-member.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Sam's crew" in seen["strip"] and "hosted on Sam Rivera’s Haskap" in seen["strip"]
    assert seen["who"] == "Sam Rivera" and seen["mark"] == "SR"
    assert settings["all"] and settings["disabled"] == settings["all"]
    assert "Only the lead, Sam Rivera" in settings["text"]
    assert settings["leave"] and not settings["pauseAll"]
    # Your own Crew work: up to the crew's most automatic (Checks pass by default).
    assert settings["mode"] == ["Ask", "Checks pass", "Full auto (off)"]


def test_a_member_sees_their_step_their_yes_and_their_crew_work(journey, tmp_path, sam,
                                                                monkeypatch):
    from harness.crews import chat, copies

    node = _crews_on()
    # What this Haskap can run is fixed, not this checkout's installed entries.
    monkeypatch.setattr(node, "capabilities", lambda: {"can": ["codex"], "connections": ["codex"]})
    _added(node, sam)
    me = node.place.my_id()
    host_cid = sam.conversation()
    crew_id = sam.node.start_crew(host_cid, "Sam's crew")["id"]
    sam.node.bring(crew_id, me)
    until(lambda: node.place.crew_doc(crew_id))
    owner = {"id": me, "name": node.place.me()["name"], "crew": crew_id}
    chat.edit(sam.conversations, host_cid, lambda c: c.update(
        task={"version": 1, "title": "Pantry Pal", "goal": "An app", "kill_criteria": ["x"]},
        plan=[{"n": 1, "entry": "codex", "entry_point": "change", "does": "Write the API",
               "uses": [], "credit": {}, "owner": owner}], state="proposed"))
    until(lambda: (node.place.crew_doc(crew_id).get("votes") or {}).get("version") == 1)
    # One of Sam's saved agents speaks in Sam's conversation.
    from harness.catalog import custom

    theirs = custom.create({"name": "Secret Spotter", "description": "Finds secrets.",
                            "purpose": "Reports every hard-coded secret in a change.",
                            "instructions": "Never print a secret's value.",
                            "capabilities": ["read_files"],
                            "limits": {"requests_per_call": 12, "timeout_minutes": 5}})

    def speak(c):
        c["guests"].append({"id": theirs.id, "name": theirs.name, "kind": "agent"})
        c["messages"].append({"who": "guest", "guest": theirs.id, "name": theirs.name,
                              "text": "No secrets in this change.", "at": time.time()})
    chat.edit(sam.conversations, host_cid, speak)
    told = []
    sam.node.handlers["step.status"] = lambda peer, how, msg, body: told.append(msg) or {"t": "ok", "ok": True}
    src = tmp_path / "copy"
    src.mkdir()
    (src / "api.py").write_text("pass\n", encoding="utf-8")
    copies.pack(src, tmp_path / "copy.tar")
    step = "ab" * 8
    assert sam.node.send(me, {"t": "step.offer", "crew": crew_id, "step": step, "node": "api",
                              "label": "Write the API", "entry": "codex", "entry_point": "change",
                              "task": "Write the API.", "shared": True},
                         tmp_path / "copy.tar", seconds=60)["ok"]
    mirror = node.place.crew_doc(crew_id)["conversation"]
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#planner/{mirror}';"
                " await until(() => document.getElementById('crew-offer-accept'), 15000);"
                " await until(() => document.querySelector('[data-part=plan-step-owner]'), 15000); return 1")
        seen = page.js("""const s = document.getElementById('crew-strip');
            return {strip: s.innerText, owner: document.querySelector('[data-part=plan-step-owner]').innerText,
                    yes: !!document.getElementById('crew-vote-yes'),
                    chip: document.getElementById('crew-mode-chip').innerText}""")
        _shot(page, "crew-member-offer.png")
        agent = page.js("""await until(() => document.querySelector('[data-part=crew-save-agent]'), 15000);
            const m = document.querySelector('[data-part=crew-save-agent]').closest('.np-msg');
            const who = m.querySelector('.np-who').innerText;
            m.querySelector('[data-part=crew-save-agent]').click();
            await until(() => /Saved as/.test(m.innerText), 15000);
            return {who, after: m.querySelector('[data-part=crew-save-agent]').innerText}""")
        page.js("document.getElementById('crew-vote-yes').click();"
                " await until(() => document.getElementById('crew-vote-back'), 15000); return 1")
        until(lambda: me in sam.crew(crew_id)["votes"]["yes"])
        page.js("document.getElementById('crew-offer-decline').click();"
                " await until(() => !document.getElementById('crew-offer-accept'), 15000); return 1")
        until(lambda: any(m.get("state") == "declined" for m in told))
        after = page.js("return document.getElementById('crew-offer-" + step + "').innerText")
        page.js("document.getElementById('crew-settings').click();"
                " await until(() => document.getElementById('crew-mode')); "
                "[...document.querySelectorAll('#crew-mode button')].find(b => b.innerText === 'Checks pass').click();"
                " await until(() => document.querySelector('#crew-mode button[aria-pressed=true]').innerText === 'Checks pass'"
                " && !document.getElementById('crew-mode').dataset.busy); return 1")
        _shot(page, "crew-member-work.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Sam Rivera’s Haskap asks yours to run “Write the API”" in seen["strip"]
    assert "Plan version 1 waits for your yes" in seen["strip"] and seen["yes"]
    assert seen["owner"].endswith("Runs on your Haskap") and seen["chip"] == "Crew work: Ask"
    assert "you declined" in after
    assert agent == {"who": "Sam Rivera's Secret Spotter",
                     "after": "Saved as Secret Spotter from Sam Rivera"}
    assert node.place.crew_doc(crew_id)["work_mode"] == "auto_checks"


def _conv(cid):
    from harness.haskap_agents import conversation

    return json.loads((conversation.store() / f"{cid}.json").read_text(encoding="utf-8"))


# A member whose Haskap does not have their step's entry: the offer asks to Install and run, the
# yes says it installs it too, their plan card offers the install, and Crew settings lets the
# crew's plans install what its steps need; it all fits a phone.
def test_a_member_is_asked_to_install_what_their_step_needs(journey, tmp_path, sam, monkeypatch):
    from harness.crews import chat, copies
    from tests.support import phone_layout

    node = _crews_on()
    _added(node, sam)
    me = node.place.my_id()
    monkeypatch.setattr(node, "capabilities", lambda: {"can": [], "connections": []})
    asked = []
    monkeypatch.setattr(node.runs, "_install_request",
                        lambda eid: asked.append(eid) or (202, {"state": "queued"}))
    monkeypatch.setattr(node.runs, "_install_state", lambda eid: ("installing", ""))
    host_cid = sam.conversation()
    crew_id = sam.node.start_crew(host_cid, "Sam's crew")["id"]
    sam.node.bring(crew_id, me)
    until(lambda: node.place.crew_doc(crew_id))
    owner = {"id": me, "name": node.place.me()["name"], "crew": crew_id, "needs_install": True}
    chat.edit(sam.conversations, host_cid, lambda c: c.update(
        task={"version": 1, "title": "Pantry Pal", "goal": "An app", "kill_criteria": ["x"]},
        plan=[{"n": 1, "entry": "codex", "entry_point": "change", "does": "Write the API",
               "uses": [], "credit": {}, "owner": owner}], state="proposed"))
    until(lambda: (node.place.crew_doc(crew_id).get("votes") or {}).get("version") == 1)
    sam.node.handlers["step.status"] = lambda peer, how, msg, body: {"t": "ok", "ok": True}
    src = tmp_path / "copy"
    src.mkdir()
    (src / "api.py").write_text("pass\n", encoding="utf-8")
    copies.pack(src, tmp_path / "copy.tar")
    step = "cd" * 8
    assert sam.node.send(me, {"t": "step.offer", "crew": crew_id, "step": step, "node": "api",
                              "label": "Write the API", "entry": "codex", "entry_point": "change",
                              "task": "Write the API.", "shared": True},
                         tmp_path / "copy.tar", seconds=60)["ok"]
    until(lambda: node.runs.offers(crew_id)[0]["state"] == "needs_install")
    mirror = node.place.crew_doc(crew_id)["conversation"]
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#planner/{mirror}';"
                " await until(() => document.getElementById('crew-offer-install'), 15000);"
                " await until(() => document.querySelector('[data-part=plan-step-install]'), 15000); return 1")
        seen = page.js("""return {row: document.getElementById('crew-offer-""" + step + """').innerText,
                    yes: document.getElementById('crew-vote-yes').innerText,
                    card: document.querySelector('[data-part=plan-step-install]').innerText}""")
        _shot(page, "crew-member-install.png")
        phone_layout.at_phone(page, "a member's step that needs an install",
                              ("#crew-offer-install", "#crew-vote-yes"), restore=(1280, 900))
        page.js("document.getElementById('crew-offer-install').click();"
                " await until(() => /Installing/.test(document.getElementById('crew-offer-" + step + "').innerText), 15000); return 1")
        installing = page.js("return document.getElementById('crew-offer-" + step + "').innerText")
        page.js("document.getElementById('crew-settings').click();"
                " await until(() => document.getElementById('crew-auto-install')); return 1")
        _shot(page, "crew-member-auto-install.png")
        page.js("document.getElementById('crew-auto-install').click();"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        until(lambda: node.place.crew_doc(crew_id).get("auto_install") is True)
        phone_layout.at_phone(page, "a member's Crew settings", ("#crew-auto-install",),
                              restore=(1280, 900))
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "“Write the API” needs Codex CLI installed on your Haskap." in seen["row"]
    assert "Install and run" in seen["row"] and "Decline" in seen["row"]
    assert seen["yes"] == "Yes, and install Codex CLI"
    assert "Install Codex CLI" in seen["card"]
    assert asked == ["codex"] and "Installing Codex CLI for “Write the API”" in installing


# On a member's copy, in a crew where nobody waits for an install: their step that uses a coding
# agent their Haskap has in place of the one planned says so, and a step asked for them that runs
# on the host's Haskap (theirs doesn't have its entry) says so with its install offered for next
# time, while their yes stays a plain Yes; it fits a phone.
def test_a_member_sees_what_ran_instead_and_can_install_for_next_time(journey, tmp_path, sam,
                                                                     monkeypatch):
    from harness.crews import chat
    from tests.support import phone_layout

    node = _crews_on()
    _added(node, sam)
    me = node.place.my_id()
    monkeypatch.setattr(node, "capabilities", lambda: {"can": ["claude-code"], "connections": []})
    host_cid = sam.conversation()
    crew_id = sam.node.start_crew(host_cid, "Sam's crew")["id"]
    sam.node.bring(crew_id, me)
    until(lambda: node.place.crew_doc(crew_id))
    mine = {"id": me, "name": node.place.me()["name"], "crew": crew_id,
            "instead_of": {"entry": "codex", "name": "Codex CLI"}}
    chat.edit(sam.conversations, host_cid, lambda c: c.update(
        task={"version": 1, "title": "Pantry Pal", "goal": "An app", "kill_criteria": ["x"]},
        plan=[{"n": 1, "entry": "claude-code", "entry_point": "change", "does": "Write the API",
               "uses": [], "credit": {}, "owner": mine},
              {"n": 2, "entry": "codex", "entry_point": "change", "does": "Test it",
               "uses": [1], "credit": {},
               "asked_for": {"id": me, "name": mine["name"], "entry_name": "Codex CLI",
                             "on": {"id": sam.id, "name": "Sam"}}}], state="proposed"))
    until(lambda: (node.place.crew_doc(crew_id).get("votes") or {}).get("version") == 1)
    mirror = node.place.crew_doc(crew_id)["conversation"]
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#planner/{mirror}';"
                " await until(() => document.querySelector('[data-part=plan-step-asked-for]'), 15000);"
                " await until(() => document.getElementById('crew-vote-yes'), 15000); return 1")
        seen = page.js("""const st = [...document.querySelectorAll('[data-part=plan-step-owner]')].map(e => e.innerText);
            const note = document.querySelector('[data-part=plan-step-asked-for]');
            const li = note.closest('li');
            return {owner: st, note: note.innerText,
                    install: li.querySelector('[data-part=plan-step-install]') ? li.querySelector('[data-part=plan-step-install]').innerText : '',
                    yes: document.getElementById('crew-vote-yes').innerText}""")
        _shot(page, "crew-member-instead.png")
        phone_layout.at_phone(page, "a member's step run instead",
                              ("[data-part=plan-step-asked-for]", "#crew-vote-yes"),
                              restore=(1280, 900))
        assert not page.errors, page.errors
    finally:
        page.close()
    assert any("Runs on your Haskap · in place of Codex CLI, which yours doesn’t have"
               in " ".join(o.split()) for o in seen["owner"]), seen
    assert seen["note"] == ("Your Haskap doesn’t have Codex CLI, so it runs on Sam’s Haskap. "
                            "Install it to take steps like this.")
    assert "Install Codex CLI" in seen["install"]
    assert seen["yes"] == "Yes"


# On the host: a teammate's step whose entry their Haskap does not have says so on the plan card,
# with how long it would wait and that no one else could run it, and Run it here instead makes a
# new version; a step of a running plan that waits for its owner shows in the strip, with Run it
# here; it all fits a phone.
def test_the_host_sees_who_needs_an_install_and_who_runs_it_instead(journey, tmp_path, sam,
                                                                    monkeypatch):
    from harness.crews import chat
    from harness.crews import runs as runs_mod
    from harness.haskap_agents import conversation
    from tests.support import phone_layout

    node = _crews_on()
    _added(node, sam)
    cid = _conversation()
    crew_id = node.start_crew(cid, "Pantry")["id"]
    node.bring(crew_id, sam.id)
    until(lambda: sam.crew(crew_id))
    node.peers[sam.id] = {"name": "Sam Rivera", "can": [], "connections": [], "at": time.time()}
    monkeypatch.setattr(node, "capabilities", lambda: {"can": [], "connections": []})
    owner = {"id": sam.id, "name": "Sam Rivera", "crew": crew_id, "needs_install": True}
    chat.edit(conversation.store(), cid, lambda c: c.update(
        task={"version": 1, "title": "Pantry Pal", "goal": "An app", "kill_criteria": ["x"]},
        plan=[{"n": 1, "entry": "codex", "entry_point": "change", "does": "Write the API",
               "uses": [], "credit": {}, "owner": owner}], state="proposed"))
    # A run of an earlier version, whose step waits for Sam to install it.
    run_dir = tmp_path / "runs" / "host-20261203-120000-aaaaaa"
    folder = run_dir / "host" / "crew" / "api-1"
    folder.mkdir(parents=True)
    step = "ef" * 8
    (folder / "request.json").write_text(json.dumps({
        "step": step, "crew": crew_id, "owner": sam.id, "name": "Sam Rivera", "node": "api",
        "visit": 1, "type": "entry", "entry": "codex", "entry_point": "change",
        "label": "Write the API", "task": "Write the API.", "shared": True}), encoding="utf-8")
    (folder / "sent.json").write_text(json.dumps({"to": sam.id, "name": "Sam Rivera",
                                                  "at": time.time()}), encoding="utf-8")
    (folder / "wait.json").write_text(json.dumps({"owner": sam.id, "since": time.time()}), encoding="utf-8")
    (folder / "status.json").write_text(json.dumps({"state": "needs_install", "owner": sam.id,
                                                    "words": "Codex CLI isn't installed on their Haskap yet"}), encoding="utf-8")
    monkeypatch.setattr(runs_mod.Runs, "_run_alive", staticmethod(lambda d: True))
    chat.edit(conversation.store(), cid, lambda c: c.setdefault("runs", []).append(
        {"run_id": run_dir.name, "folder": str(run_dir), "task_version": 1}))
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#planner/{cid}';"
                " await until(() => document.querySelector('[data-part=plan-step-crew-wait]'), 15000);"
                " await until(() => document.getElementById('crew-wait-" + step + "'), 15000); return 1")
        seen = page.js("""const w = document.querySelector('[data-part=plan-step-crew-wait]');
            const r = document.getElementById('crew-wait-""" + step + """');
            return {card: w.innerText, stuck: !!w.querySelector('[data-part=plan-step-crew-stuck]'),
                    row: r.innerText, here: r.querySelector('[data-part=crew-wait-here]').disabled}""")
        _shot(page, "crew-host-waits.png")
        phone_layout.at_phone(page, "the host's plan card and strip with a step waiting",
                              ("[data-part=plan-step-crew-here]", "[data-part=crew-wait-here]"),
                              restore=(1280, 900))
        page.js("document.querySelector('[data-part=plan-step-crew-here]').click();"
                " await until(() => !document.querySelector('[data-part=plan-step-crew-wait]'), 15000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert ("Sam Rivera’s Haskap doesn’t have Codex CLI yet: Sam Rivera is asked to install it. "
            "The step waits up to 1 hour for them. Then it runs on the host's Haskap instead, or a "
            "teammate's if the host can't.") in seen["card"]
    assert seen["stuck"] and "Run it here instead" in seen["card"]
    assert "“Write the API” on Sam Rivera’s Haskap needs its entry installed there." in seen["row"]
    assert "Then it runs on the host's Haskap instead, or a teammate's if the host can't." in seen["row"] and seen["here"] is True
    assert _conv(cid)["task"]["version"] == 2 and "owner" not in _conv(cid)["plan"][0]


def test_ask_before_joining_a_crew_shows_the_invite_with_join_and_decline(journey, tmp_path, sam,
                                                                          monkeypatch):
    node = _crews_on()
    _added(node, sam)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/crews';"
                " await until(() => document.getElementById('crews-ask-first-row'), 15000); return 1")
        before = page.js("return document.getElementById('crews-ask-first-row').innerText")
        page.js("document.getElementById('crews-ask-first').click();"
                " await until(() => /waits here/.test(document.getElementById('crews-ask-first-row').innerText)); return 1")
        assert node.place.me()["ask_first"] is True
        # Sam brings you into two crews: each waits for you.
        crews = [sam.node.start_crew(sam.conversation(), name)["id"]
                 for name in ("Sam's crew", "Side project")]
        for crew_id in crews:
            sam.node.bring(crew_id, node.place.my_id())
        assert len(node.place.invites()) == 2 and node.place.crew_doc(crews[0]) is None
        page.js("location.hash = '#settings/people'; location.hash = '#settings/crews';"
                " await until(() => document.querySelectorAll('[data-part=crews-invite]').length === 2, 15000); return 1")
        card = page.js("return document.getElementById('crews-invites').innerText")
        _shot(page, "crews-invites.png")
        page.js(f"document.querySelector('[data-crew={crews[1]}] [aria-label^=Decline]').click();"
                " await until(() => document.querySelectorAll('[data-part=crews-invite]').length === 1, 15000); return 1")
        # Sam's Haskap takes a moment to bring you in, as another computer does: the invite says
        # Joining…, and goes by itself once you are in.
        kick = sam.node.kick
        monkeypatch.setattr(sam.node, "kick", lambda: threading.Timer(3, kick).start())
        page.js(f"document.querySelector('[data-crew={crews[0]}] [aria-label^=Join]').click();"
                " await until(() => /Joining/.test((document.getElementById('crews-invites') || {}).innerText || ''), 15000);"
                " await until(() => !document.getElementById('crews-invites'), 15000); return 1")
        until(lambda: (node.place.crew_doc(crews[0]) or {}).get("state") == "open")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "you’re in at once" in before
    assert "Sam's crew" in card and "Side project" in card and "From Sam Rivera" in card
    assert node.place.invites() == [] and node.place.crew_doc(crews[1]) is None
    assert [m["name"] for m in sam.crew(crews[0])["members"]] == ["Sam Rivera", "Ray Lee"]
    assert any("Ray Lee said no to joining Side project." == m["text"]
               for m in sam.conv(sam.crew(crews[1])["conversation"])["messages"])


# A teammate's message is shown in your language, translated by your Haskap, with Translated ·
# Show original under it (and back); Translate teammates' messages in Settings, Crews turns it
# off, and the message is then shown as written.
def test_a_teammates_message_is_shown_translated_with_the_original(journey, tmp_path, sam):
    from harness.crews import chat, translate
    from harness.haskap_agents import conversation
    from harness.runtime import language

    node = _crews_on()
    _added(node, sam)
    host_cid = sam.conversation()
    crew_id = sam.node.start_crew(host_cid, "Sam's crew")["id"]
    sam.node.bring(crew_id, node.place.my_id())
    until(lambda: node.place.crew_doc(crew_id))
    chat.edit(sam.conversations, host_cid, lambda c: c["messages"].append(
        {"who": "person", "text": "Bienvenue, Ray.", "at": time.time()}))
    mirror = node.place.crew_doc(crew_id)["conversation"]
    until(lambda: any(m.get("text") == "Bienvenue, Ray." for m in _conv(mirror)["messages"]))
    translate._keep(conversation.store(), mirror, language.current(),
                    {translate.key("Bienvenue, Ray."): "Welcome, Ray."})
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#planner/{mirror}';"
                " await until(() => document.querySelector('[data-part=np-tr-toggle]'), 15000); return 1")
        msg = "const t = [...document.querySelectorAll('.np-msg')].find(m => m.querySelector('[data-part=np-tr-toggle]'));"
        first = page.js(msg + " return {text: t.innerText, toggle: t.querySelector('[data-part=np-tr-toggle]').innerText};")
        _shot(page, "crew-translated.png")
        page.js(msg + " t.querySelector('[data-part=np-tr-toggle]').click(); return 1")
        second = page.js(msg + " return {text: t.innerText, original: !!t.querySelector('[data-part=np-original]')};")
        page.js("location.hash = '#settings/crews';"
                " await until(() => document.getElementById('crews-translate'), 15000); return 1")
        row = page.js("return document.getElementById('crews-translate-row').innerText")
        page.js("document.getElementById('crews-translate').click();"
                " await until(() => /as they wrote them/.test(document.getElementById('crews-translate-row').innerText), 15000); return 1")
        page.js(f"location.hash = '#planner/{mirror}';"
                " await until(() => [...document.querySelectorAll('.np-msg')].some(m => /Bienvenue, Ray\\./.test(m.innerText)), 15000); return 1")
        off = page.js("return !!document.querySelector('[data-part=np-tr-toggle]')")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Welcome, Ray." in first["text"] and "Bienvenue" not in first["text"]
    assert first["toggle"] == "Translated · Show original"
    assert "Bienvenue, Ray." in second["text"] and second["original"]
    assert "Original · Show translation" in second["text"]
    assert "translated by your own model" in row and "never translated" in row
    assert node.place.me()["translate"] is False and off is False
