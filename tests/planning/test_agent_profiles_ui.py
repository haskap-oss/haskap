# tests/planning/test_agent_profiles_ui.py
# Purpose: Checks the Agent profiles page through the real page: the overview of the models each
#   agent uses, its per-agent editor and picker, and how saving touches only that profile.
# Used by: pytest (scripts/run_tests.py collects it); its `journey` fixture and page helpers are
#   also imported by tests/ui/test_documentation_profile_ui.py.
# Agent profiles is an application page of its own, like Workflows: the sidebar's Agent profiles
# entry opens it (marked current, no Settings section list) and its addresses work with the back
# and forward buttons. The overview is one compact row per agent, grouped: its name and purpose,
# the saved primary as "<model> · <connection>" with a Subscription or API badge, the ordered
# backups, and a state (Saved, Unsaved changes, Not set), with a note when the saved primary is
# unavailable and a backup is in use. Selecting an agent opens its editor: a searchable picker (a
# combobox: type to filter, arrows, Home, End, Enter, Escape) for the primary, backups only as the
# person adds them (up to five, moved and removed by mouse, touch or keyboard), Clear on the
# primary, Clear profile, Cancel and the agent's own Save. Editing changes a draft only, kept per
# agent while the person moves around; Save commits it (a cleared profile is removed) and touches
# no other profile and no connection. The tests drive a real headless Chrome at desktop (1440x900)
# or phone (390x844) size, one of them from the keyboard alone. Nothing leaves this computer: the
# server runs in this process on the stand-ins and the connections are local records.
# `HASKAP_TEST_SHOTS` names a directory for screenshots.

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

import pytest

from harness.runtime import agent_profiles
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("agent-profiles-ui")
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
    return json.loads(path.read_text()).get("profiles", {}) if path.exists() else {}


# Returns: each connection's connected, usable and status values by id, as the server reports them.
def connections(ui) -> dict:
    _, listing = call(ui, "GET", "/api/agent-profiles")
    return {c["id"]: {k: c.get(k) for k in ("connected", "usable", "status")} for c in listing["connections"]}


# Saves a screenshot `name` when HASKAP_TEST_SHOTS is set, first scrolling `selector` to the top
# when given; otherwise does nothing.
def shot(page, name, selector=None):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if selector:
        page.js(f"document.querySelector({json.dumps(selector)})?.scrollIntoView({{block: 'start'}}); return 1")
    time.sleep(0.4)
    page.shot(SHOTS / name)


# Opens headless Chrome signed in at Agent profiles (or `anchor`'s editor) at one of the SIZES and
# waits for the overview rows or the editor's primary picker.
# Returns: the open Page (the caller closes it).
def open_page(ui, tmp_path, size="desktop", anchor="", name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / name, width=w, height=h)
    signin.open_signed_in(page, ui, "/#agent-profiles" + (f"/{anchor}" if anchor else ""))
    if anchor:
        page.js(f"await until(() => document.getElementById('pick-{anchor}-0'), 30000); return 1")
    else:
        page.js("await until(() => document.querySelector('#agent-profiles [data-part=profile-row]'), 30000); return 1")
    return page


# Dispatches a real key down and up (DevTools Input events) to whatever has focus
# (modifiers: 1 Alt, 2 Ctrl, 8 Shift).
def key(page, name, code=None, vk=0, text="", modifiers=0):
    extra = {"text": text} if text else {}
    page.call("Input.dispatchKeyEvent", type="keyDown", key=name, code=code or name, windowsVirtualKeyCode=vk,
              modifiers=modifiers, **extra)
    page.call("Input.dispatchKeyEvent", type="keyUp", key=name, code=code or name, windowsVirtualKeyCode=vk,
              modifiers=modifiers)


# Presses Escape.
def escape(page):
    key(page, "Escape", vk=27)


# Presses Enter.
def enter(page):
    key(page, "Enter", vk=13, text="\r")


# Presses the down arrow.
def down(page):
    key(page, "ArrowDown", vk=40)


# Presses the up arrow.
def up(page):
    key(page, "ArrowUp", vk=38)


# Returns: the focused element's id, or its tag name when it has none.
def active(page):
    return page.js("return document.activeElement.id || document.activeElement.tagName")


# Returns: the open picker search field's focus, role, aria-expanded and aria-controls, with the
#   key, disabled state and name of the option it points at; None when no search field is open.
def combo(page, prefix):
    return page.js(f"""const q = document.getElementById('{prefix}-search');
        const o = q && document.getElementById(q.getAttribute('aria-activedescendant') || '');
        return q && {{focus: document.activeElement === q, role: q.getAttribute('role'), expanded: q.getAttribute('aria-expanded'),
                     controls: q.getAttribute('aria-controls'), key: o ? o.dataset.key : '',
                     disabled: o ? o.getAttribute('aria-disabled') : '', name: o ? o.querySelector('[data-part=option-name]').innerText : ''}}""")


# Works out which choice typing `query` in a picker points at, by the rule chainPicker in
# harness/ui/index.html follows: every typed word is in the model's name or reference or the
# connection's name or billing kind; connections in picker order (subscriptions first, then those
# with something to choose, then availability.PICK_ROUTES), each in its options' order; the first
# choice that can be chosen (available and not in `taken`).
# Returns: {name, key, sel} for that choice.
# Errors: AssertionError when nothing can be chosen.
def first_match(options, query, taken=()):
    from harness.providers.availability import PICK_ROUTES

    words = query.lower().split()
    groups = {}
    for o in options:
        groups.setdefault(o["route"], []).append(o)
    rank = lambda r: (groups[r][0]["route_kind"] != "subscription", not any(o["available"] for o in groups[r]),
                      PICK_ROUTES.index(r) if r in PICK_ROUTES else 99)
    kind = {"subscription": "Subscription", "api": "Paid API"}
    for r in sorted(groups, key=rank):
        for o in groups[r]:
            hay = " ".join([o["name"], o["model"], o["route_name"], kind.get(o["route_kind"], o["route_kind"])]).lower()
            key = o["route"] + "::" + o["model"]
            if all(w in hay for w in words) and o["available"] and key not in taken:
                return {"name": o["name"], "key": key, "sel": {"route": o["route"], "model": o["model"]}}
    raise AssertionError(f"nothing can be chosen for {query!r}")


# Returns: the CSS attribute selector matching a choice's data-key ("route::model").
def dkey(sel):
    return f'[data-key="{sel["route"]}::{sel["model"]}"]'


# Opens a picker with a real click, chooses `sel` with another, and waits for the list to close.
def pick(page, profile, slot, sel):
    page.click(f"#pick-{profile}-{slot}")
    page.click(f"#pick-{profile}-{slot}-list [role=option]{dkey(sel)}")
    page.js(f"await until(() => !document.querySelector('#pick-{profile}-{slot}-list')); return 1")


# Returns: the innerText of the first element matching `selector`, or "" when there is none.
def text(page, selector):
    return page.js(f"return (document.querySelector({json.dumps(selector)}) || {{}}).innerText || ''")


# Returns: the saved profile's chain as [{route, model}], primary first; [] when none is saved.
def chain_of(profile):
    cfg = agent_profiles.get(profile)
    return [] if cfg is None else [{"route": s["route"], "model": s["model"]} for s in cfg.chain()]


# Returns: what the editor's pickers show, per slot: its label, model name, connection, whether it
#   is empty, and its state line.
def shown_chain(page, profile):
    return page.js(f"""return [...document.querySelectorAll('#agent-profile-{profile} [data-part=chain-slot]')].map(s => ({{
        label: s.querySelector('[data-part=slot-label]').innerText,
        name: (s.querySelector('[data-part=pick-name]') || {{}}).innerText || '',
        conn: (s.querySelector('[data-part=pick-connection]') || {{}}).innerText || '',
        empty: !!s.querySelector('[data-part=pick-empty]'),
        state: (s.querySelector('[data-part=slot-state]') || {{}}).innerText || ''}}))""")


# Returns: the agent editor's data-state (for example empty, saved, unsaved or error).
def editor_state(page, profile):
    return page.js(f"return document.getElementById('agent-profile-{profile}').dataset.state")


# Returns: the overview as shown, by profile id: state and chip, primary and its badge, backups
#   and their badges, availability lines, purpose and link.
def rows(page):
    return page.js("""const by = (a, id) => document.getElementById(a.id.replace('aprow-', id));
      return Object.fromEntries([...document.querySelectorAll('#agent-profiles a[data-part=profile-row]')].map(a => [
        a.id.replace('aprow-', ''), {state: a.dataset.state, chip: by(a, 'aprow-state-').innerText,
          primary: (a.querySelector('[data-part=profile-model]') || {}).innerText || '',
          badge: (a.querySelector('[data-part=profile-primary] [data-part=billing-kind]') || {}).innerText || '',
          none: !!a.querySelector('[data-part=profile-none]'),
          backups: [...a.querySelectorAll('[data-part=profile-backup]')].map(b => b.firstChild.textContent).join(', ').replace(/^(?=.)/, 'then '),
          backup_badges: [...a.querySelectorAll('[data-part=profile-backup] [data-part=billing-kind]')].map(k => k.innerText),
          avail: (by(a, 'aprow-avail-') && document.getElementById(by(a, 'aprow-avail-').id + '-state') || {}).innerText || '',
          note: (by(a, 'aprow-avail-') || {}).innerText || '',
          using: (by(a, 'aprow-avail-') && document.getElementById(by(a, 'aprow-avail-').id + '-using') || {}).innerText || '',
          first: (by(a, 'aprow-primary-') || {}).innerText || '',
          purpose: a.querySelector('[data-part=profile-purpose]').innerText, href: a.getAttribute('href')}]))""")


# Selects an agent's overview row with a real click and waits for its editor and address.
def open_editor(page, profile):
    page.click(f"#aprow-{profile} [data-part=profile-who]")
    page.js(f"await until(() => location.hash === '#agent-profiles/{profile}' && document.getElementById('pick-{profile}-0')); return 1")


# Clicks the editor's link to all agents and waits for the overview rows.
def back_to_overview(page):
    page.click("#profiles-all")
    page.js("await until(() => location.hash === '#agent-profiles' && document.querySelector('#agent-profiles [data-part=profile-row]')); return 1")


# Returns: True when no Settings section part (settings body, its navigation or heading) is shown.
def no_settings(page):
    return page.js("return !document.querySelector('[data-part=settings], [data-part=settings-nav], #settings-heading')")


# ------------------------------------------------------------ navigation

# The sidebar entry opens Agent profiles as its own page (current, not in Settings); an agent's
# editor has its own address, back and forward move between them and the Library, and an unknown
# profile address says so.
def test_the_sidebar_opens_its_own_page_and_its_addresses_work_with_back_and_forward(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/")
        page.js("await until(() => document.getElementById('nav-profiles')); return 1")
        page.click("#nav-profiles")
        page.js("await until(() => location.hash === '#agent-profiles' && document.querySelector('#agent-profiles [data-part=profile-row]'), 30000); return 1")
        first = page.js("""return {current: document.getElementById('nav-profiles').getAttribute('aria-current'),
            settings: document.getElementById('nav-settings').getAttribute('aria-current'),
            library: document.getElementById('nav-library').getAttribute('aria-current'),
            side: getComputedStyle(document.getElementById('side')).display,
            heading: document.getElementById('profiles-heading').innerText, title: document.getElementById('title').innerText,
            libpage: document.getElementById('profiles-page').dataset.part === 'library-page'}""")
        outside_settings = no_settings(page)
        # Select an agent: its editor at its own address; back and forward move between them.
        open_editor(page, "builder")
        editor = page.js("return {hash: location.hash, focus: document.activeElement.id,"
                         " current: document.getElementById('nav-profiles').getAttribute('aria-current')}")
        page.js("history.back(); await until(() => location.hash === '#agent-profiles' && document.querySelector('#agent-profiles [data-part=profile-row]')); return 1")
        page.js("history.forward(); await until(() => location.hash === '#agent-profiles/builder' && document.getElementById('pick-builder-0')); return 1")
        page.js("history.back(); await until(() => location.hash === '#agent-profiles' && document.querySelector('#agent-profiles [data-part=profile-row]')); return 1")
        # The Library is a page beside it, in the same navigation.
        page.click("#nav-library")
        page.js("await until(() => location.hash === '#library' && document.getElementById('title').innerText === 'Library'); return 1")
        page.js("history.back(); await until(() => location.hash === '#agent-profiles' && document.querySelector('#agent-profiles [data-part=profile-row]')); return 1")
        page.js("location.hash = '#agent-profiles/no-such-profile'; await until(() => document.getElementById('profiles-missing')); return 1")
        missing = page.js("return {text: document.getElementById('profiles-missing').innerText,"
                          " rows: document.querySelectorAll('#agent-profiles [data-part=profile-row]').length}")
        # The Settings page does carry the parts the checks above look for (so their absence means something).
        page.js("location.hash = '#settings/providers';"
                " await until(() => document.querySelector('[data-part=settings-nav]'), 15000); return 1")
        in_settings = not no_settings(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert first == {"current": "page", "settings": None, "library": None, "side": first["side"],
                     "heading": "Agent profiles", "title": "Agent profiles", "libpage": True}
    assert first["side"] != "none" and outside_settings, "the main sidebar, not the Settings section list"
    assert editor == {"hash": "#agent-profiles/builder", "focus": "pick-builder-0", "current": "page"}
    assert "no-such-profile" in missing["text"] and missing["rows"] >= 20
    assert in_settings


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


# A deep link opens the agent's editor focused on its empty primary, with Save disabled, no model
# facts, and one Context management control whose disclosure shows only for a chosen model.
def test_a_deep_link_opens_the_agents_editor_with_focus_on_its_primary(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="lead-reviewer")
    try:
        page.js("await until(() => document.activeElement.id === 'pick-lead-reviewer-0'); return 1")
        seen = page.js("""return {hash: location.hash, focus: document.activeElement.id,
            name: document.getElementById('aprof-h-lead-reviewer').innerText,
            slots: document.querySelectorAll('#agent-profile-lead-reviewer [data-part=chain-slot]').length,
            empty: !!document.querySelector('#pick-lead-reviewer-0 [data-part=pick-empty]'),
            state: document.getElementById('agent-profile-lead-reviewer').dataset.state,
            save: document.getElementById('aprof-save-lead-reviewer').disabled,
            facts: [...document.querySelectorAll('#agent-profile-lead-reviewer dl, #agent-profile-lead-reviewer details')]
              .filter(e => e.checkVisibility()).length,
            current: document.getElementById('nav-profiles').getAttribute('aria-current')}""")
        # Its Context management: one control with one "How each model is
        # handled" disclosure, a line per chosen model, shown only when there is one.
        cm = page.js("""const b = document.querySelectorAll('#agent-profile-lead-reviewer [data-part=profile-context]');
            const d = b.length === 1 && b[0].querySelectorAll('details');
            return {controls: b.length, disclosures: d ? d.length : 0, shown: !!d && d.length === 1 && d[0].checkVisibility(),
                    lines: d ? b[0].querySelectorAll('[data-part=profile-context-model]').length : -1}""")
        outside_settings = no_settings(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    # An empty profile shows no facts about a model: nothing is chosen.
    assert seen == {"hash": "#agent-profiles/lead-reviewer", "focus": "pick-lead-reviewer-0", "name": "Lead Reviewer",
                    "slots": 1, "empty": True, "state": "empty", "save": True, "facts": 0, "current": "page"}
    listed = next(p for p in call(journey, "GET", "/api/agent-profiles")[1]["profiles"] if p["id"] == "lead-reviewer")
    chosen = len([x for x in listed["context_management"]["positions"] if x])
    assert cm == {"controls": 1, "disclosures": 1, "shown": chosen > 0, "lines": chosen}, cm
    assert outside_settings


# ------------------------------------------------------------- the overview

# Empty, saved, unsaved, and saved but unavailable with a backup in use: each in one compact row,
# grouped, the states looking different, nothing scrolling sideways (desktop and phone).
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_overview_shows_each_agents_saved_choice_backups_and_state(journey, tmp_path, size):
    from harness.runtime import agent_profiles as ap
    from tests.support import kimi_standin

    # Saving a key fills empty profiles with the default setup (profile_defaults.
    # fill_new_connections); those are cleared, so the rows below are only what is saved here.
    filled_before = set(ap.saved())
    assert call(journey, "POST", "/api/providers/kimi/key", {"key": kimi_standin.PLATFORM_KEY})[1]["ok"]
    for pid in set(ap.saved()) - filled_before:
        ap.clear(pid)
    assert call(journey, "PUT", "/api/agent-profiles/builder", {"primary": SOL, "backups": [SONNET, OPUS]})[1]["ok"]
    assert call(journey, "PUT", "/api/agent-profiles/coordinator", {"primary": K3, "backups": [OPUS]})[1]["ok"]
    assert call(journey, "PUT", "/api/agent-profiles/escalation", {"primary": K3, "backups": []})[1]["ok"]
    # The Kimi Platform connection is disconnected after those were saved.
    assert call(journey, "POST", "/api/providers/kimi/disconnect", {})[1]["ok"]
    before = stored()
    _, listing = call(journey, "GET", "/api/agent-profiles")
    page = open_page(journey, tmp_path, size)
    try:
        initial = rows(page)
        groups = page.js("return [...document.querySelectorAll('#agent-profiles [data-part=profile-group] > h3')].map(h => h.innerText)")
        # An unsaved draft: chosen in the research editor, then back to the overview.
        open_editor(page, "research")
        pick(page, "research", 0, TERRA)
        back_to_overview(page)
        after = rows(page)
        pending = text(page, "#profiles-unsaved")
        layout = page.js("""const r = document.getElementById('aprow-builder'), who = r.querySelector('[data-part=profile-who]').getBoundingClientRect(),
              route = r.querySelector('[data-part=profile-route]').getBoundingClientRect(), box = r.getBoundingClientRect();
            const look = id => { const s = getComputedStyle(document.getElementById('aprow-state-' + id));
              return [s.color, s.backgroundColor, s.borderStyle].join(' '); };
            const tallest = Math.max(...[...r.children].map(c => c.getBoundingClientRect().height));
            return {doc: document.documentElement.scrollWidth, win: innerWidth, right: box.right, height: box.height, tallest,
                    stacked: route.top >= who.bottom - 1, looks: [look('builder'), look('research'), look('spec')],
                    wide: [...document.querySelectorAll('#profiles-page *')].filter(e => e.getBoundingClientRect().right > innerWidth + 1).length}""")
        page.js("document.getElementById('profiles-heading').scrollIntoView(); return 1")
        shot(page, f"profiles-overview-{size}.png")
        page.js("document.getElementById('aprow-coordinator').scrollIntoView({block: 'center'}); return 1")
        shot(page, f"profiles-overview-review-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert [g.lower() for g in groups] == ["planning", "building", "review", "checks"]
    ids = [p["id"] for g in listing["groups"] for p in listing["profiles"] if p["group"] == g]
    assert list(initial) == ids and len(ids) >= 20
    # Saved: model · connection with a badge, never the billing kind as the connection's name again.
    b = initial["builder"]
    assert (b["state"], b["chip"], b["primary"], b["badge"]) == ("saved", "Saved", "GPT-5.6 Sol · OpenAI", "API")
    assert b["backups"] == "then Claude Sonnet 5 · Anthropic, Claude Opus 5 · Anthropic"
    assert b["backup_badges"] == ["API", "API"], "each saved backup says how it is billed"
    assert (b["avail"], b["using"], b["first"]) == ("Available", "", "")
    # Saved but unavailable now: as saved, with why, and the backup in use.
    c = initial["coordinator"]
    assert c["state"] == "saved" and c["primary"] == "Kimi K3 · Kimi Platform" and c["badge"] == "API"
    # The agent is Available on its backup: the primary says why it is passed
    # over, once, beside it; the status line names the backup in use.
    assert c["avail"] == "Available" and c["using"] == "Using backup 1", c
    assert c["first"].startswith("Unavailable") and len(c["first"]) > len("Unavailable "), c
    e = initial["escalation"]
    # Nothing usable: the status line says why, once; nothing beside the primary repeats it.
    assert e["avail"] == "Unavailable" and e["first"] == "" and "backup" not in e["note"]
    # Not set: the rest, and nothing chosen for them.
    unset = {k: r for k, r in initial.items() if k not in ("builder", "coordinator", "escalation")}
    assert all(r["state"] == "empty" and r["chip"] == "Not set" and r["none"] is True and r["badge"] == ""
               for r in unset.values()), {k: r for k, r in unset.items() if not (
                   r["state"] == "empty" and r["chip"] == "Not set" and r["none"] is True and r["badge"] == "")}
    assert all(1 < len(r["purpose"]) < 140 for r in initial.values())
    assert all(not r["primary"].endswith(" · API") for r in initial.values())
    assert all(r["href"] == "#agent-profiles/" + k for k, r in initial.items())
    # Unsaved: the draft is shown and marked; nothing was saved.
    r = after["research"]
    assert (r["state"], r["chip"], r["primary"]) == ("unsaved", "Unsaved changes", "GPT-5.6 Terra · OpenAI")
    assert "Research" in pending and "unsaved" in pending
    assert stored() == before and "research" not in stored()
    assert len(set(layout["looks"])) == 3, "Saved, Unsaved changes and Not set look different"
    assert layout["doc"] <= layout["win"] and layout["wide"] == 0 and layout["right"] <= layout["win"]
    if size == "phone":
        assert layout["stacked"], "on a phone the choices sit under the name, in one column"
    else:
        # A compact row: as tall as its tallest column and its padding, with no slack (the
        # state pill and chevron at its end add none).
        assert layout["height"] <= layout["tallest"] + 24, ("a compact row", layout)


# ---------------------------------------------------------------- the editor

# With the mouse, the picker filters by model and by connection, takes a primary and five backups,
# reorders and removes one; Save stores the builder's profile and no other.
def test_choose_add_reorder_and_remove_backups_with_the_mouse_and_save_one_agent_only(journey, tmp_path):
    assert call(journey, "PUT", "/api/agent-profiles/coordinator", {"primary": OPUS, "backups": [SOL]})[1]["ok"]
    others = stored()
    page = open_page(journey, tmp_path)
    try:
        open_editor(page, "builder")
        start = page.js("""return {slots: document.querySelectorAll('#agent-profile-builder [data-part=chain-slot]').length,
            add: !!document.getElementById('pick-builder-add'), save: document.getElementById('aprof-save-builder').disabled}""")
        # Search: typing filters by model and by connection.
        page.click("#pick-builder-0")
        page.js("await until(() => document.querySelector('#pick-builder-0-list [role=option]')); return 1")
        listed = page.js("return document.querySelectorAll('#pick-builder-0-list [role=option]').length")
        page.type("sonnet")
        page.js("await until(() => [...document.querySelectorAll('#pick-builder-0-list [role=option]')].length < " + str(listed) + "); return 1")
        by_model = page.js("""return [...document.querySelectorAll('#pick-builder-0-list [role=option]')].map(o =>
            o.querySelector('[data-part=option-name]').innerText + ' / ' + o.closest('[role=group]').querySelector('[data-part=group-name]').innerText)""")
        page.js("const q = document.getElementById('pick-builder-0-search'); q.value = ''; q.dispatchEvent(new Event('input')); return 1")
        page.type("chatgpt")
        by_conn = page.js("""return [...document.querySelectorAll('#pick-builder-0-list [role=group]')].map(g => g.querySelector('[data-part=group-name]').innerText)""")
        page.js("const q = document.getElementById('pick-builder-0-search'); q.value = 'sonnet'; q.dispatchEvent(new Event('input')); return 1")
        shot(page, "profiles-picker-search-desktop.png", "#agent-profile-builder")
        page.click(f"#pick-builder-0-list [role=option]{dkey(SONNET)}")
        page.js("await until(() => !document.querySelector('#pick-builder-0-list')); return 1")
        # Backups only as they are added, up to five.
        page.click("#pick-builder-add")
        page.click(f"#pick-builder-1-list [role=option]{dkey(SOL)}")
        page.click("#pick-builder-add")
        page.click(f"#pick-builder-2-list [role=option]{dkey(TERRA)}")
        page.click("#pick-builder-add")
        page.click(f"#pick-builder-3-list [role=option]{dkey(OPUS)}")
        for i in (4, 5):
            # Any model still free for Backups 4 and 5.
            page.click("#pick-builder-add")
            page.js(f"await until(() => document.querySelector('#pick-builder-{i}-list [role=option]'));"
                    f"[...document.querySelectorAll('#pick-builder-{i}-list [role=option]')]"
                    ".find(o => o.getAttribute('aria-disabled') !== 'true').click(); return 1")
        full = page.js("return document.getElementById('pick-builder-add').disabled")
        six = [s["name"] for s in shown_chain(page, "builder")]
        # Primary and Backup 1 together, Backups 2-5 after them, in order.
        tiers = page.js("""return [...document.querySelectorAll('#agent-profile-builder .chain-tier')].map(t =>
            [...t.querySelectorAll('[data-part=slot-label]')].map(l => l.innerText))""")
        later = dict(zip(("b4", "b5"), six[4:], strict=True))
        # Reorder by mouse: Backup 3 up, twice.
        page.click("#pick-builder-3-up")
        page.click("#pick-builder-2-up")
        moved = [s["name"] for s in shown_chain(page, "builder")]
        # Remove one.
        page.click("#pick-builder-3-remove")
        unsaved = page.js("""const c = document.getElementById('agent-profile-builder');
            return {state: c.dataset.state, save: document.getElementById('aprof-save-builder').disabled,
                    chip: document.getElementById('aprof-state-builder').innerText}""")
        nothing_yet = stored() == others
        shot(page, "profiles-editor-desktop.png", "#profiles-page")
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('agent-profile-builder').dataset.state === 'saved'); return 1")
        done = page.js("return {status: document.getElementById('aprof-status-builder').innerText,"
                       " role: document.getElementById('aprof-status-builder').getAttribute('role')}")
        conns = [s["conn"] for s in shown_chain(page, "builder")]
        back_to_overview(page)
        row = rows(page)["builder"]
        assert not page.errors, page.errors
    finally:
        page.close()
    assert start == {"slots": 1, "add": False, "save": True}, "no backup rows until one is added"
    assert by_model and all("Sonnet" in x for x in by_model), by_model
    assert by_conn == ["ChatGPT plan"], by_conn
    assert six[:4] == ["Claude Sonnet 5", "GPT-5.6 Sol", "GPT-5.6 Terra", "Claude Opus 5"] and full is True
    assert len(set(six)) == 6, six
    assert tiers == [["Primary model", "Backup 1"], ["Backup 2", "Backup 3", "Backup 4", "Backup 5"]]
    assert moved == ["Claude Sonnet 5", "Claude Opus 5", "GPT-5.6 Sol", "GPT-5.6 Terra",
                     later["b4"], later["b5"]]
    assert unsaved == {"state": "unsaved", "save": False, "chip": "Unsaved changes"} and nothing_yet
    assert done == {"status": "Saved.", "role": "status"}
    assert conns[0].split() == ["Anthropic", "Paid", "API"], conns
    assert chain_of("builder")[:3] == [SONNET, OPUS, SOL] and len(chain_of("builder")) == 5
    now = stored()
    assert {k: v for k, v in now.items() if k != "builder"} == others, "the other agents are exactly as stored"
    assert row["state"] == "saved" and row["primary"] == "Claude Sonnet 5 · Anthropic"
    assert row["backups"].startswith("then Claude Opus 5 · Anthropic, GPT-5.6 Sol · OpenAI, ")


# Clear on the primary, Cancel and Clear profile change only the draft (Save without a primary is
# refused on its picker); saving the cleared profile removes only it and changes no connection.
def test_clear_primary_clear_profile_cancel_and_save_change_only_the_draft_until_saved(journey, tmp_path):
    assert call(journey, "PUT", "/api/agent-profiles/builder", {"primary": OPUS, "backups": [SOL, SONNET]})[1]["ok"]
    assert call(journey, "PUT", "/api/agent-profiles/coordinator", {"primary": OPUS, "backups": []})[1]["ok"]
    before = stored()
    connections_before = connections(journey)
    page = open_page(journey, tmp_path, anchor="builder")
    try:
        # Clear the primary: the backups stay in the draft; Save asks for a primary.
        page.click("#pick-builder-0-clear")
        cleared_primary = shown_chain(page, "builder")
        focus_after_clear = active(page)
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('pick-builder-0-err')); return 1")
        refusal = page.js("const e = document.getElementById('pick-builder-0-err');"
                          " return {part: e.dataset.part, role: e.getAttribute('role'),"
                          " invalid: document.getElementById('pick-builder-0').getAttribute('aria-invalid')}")
        unchanged_1 = stored() == before
        # Cancel: back to what is saved.
        page.click("#aprof-cancel-builder")
        page.js("await until(() => document.getElementById('agent-profile-builder').dataset.state === 'saved'); return 1")
        cancelled = [s["name"] for s in shown_chain(page, "builder")]
        # Clear profile: the draft is empty; nothing is stored until Save.
        page.click("#aprof-clear-builder")
        cleared = page.js("""const c = document.getElementById('agent-profile-builder');
            return {state: c.dataset.state, slots: c.querySelectorAll('[data-part=chain-slot]').length, empty: !!c.querySelector('[data-part=pick-empty]'),
                    status: document.getElementById('aprof-status-builder').innerText, focus: document.activeElement.id}""")
        unchanged_2 = stored() == before
        shot(page, "profiles-editor-cleared-draft-desktop.png", "#profiles-page")
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('agent-profile-builder').dataset.state === 'empty'); return 1")
        saved_status = text(page, "#aprof-status-builder")
        back_to_overview(page)
        row = rows(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    connections_after = connections(journey)
    assert cleared_primary[0]["empty"] and [s["name"] for s in cleared_primary[1:]] == ["GPT-5.6 Sol", "Claude Sonnet 5"]
    assert focus_after_clear == "pick-builder-0"
    # Refused on the primary's own picker (marked invalid, its error announced), nothing written.
    assert refusal == {"part": "slot-error", "role": "alert", "invalid": "true"} and unchanged_1
    assert cancelled == ["Claude Opus 5", "GPT-5.6 Sol", "Claude Sonnet 5"]
    assert cleared["state"] == "unsaved" and cleared["slots"] == 1 and cleared["empty"] and unchanged_2
    # An empty draft is unsaved until Save (which, below, removes the profile).
    assert cleared["status"] and cleared["focus"] == "aprof-save-builder"
    assert saved_status.startswith("Cleared")
    # Saved: only this profile is gone; the other profile and every connection are as they were.
    after = stored()
    assert "builder" not in after and after == {k: v for k, v in before.items() if k != "builder"}
    assert connections_after == connections_before and connections_before["anthropic"]["usable"]
    assert row["builder"]["state"] == "empty" and row["coordinator"]["state"] == "saved"


# An unsaved draft survives a visit to the Library, another agent's editor opens from its own saved
# state, and moving around saves nothing.
def test_a_draft_is_kept_per_agent_while_moving_around_and_nothing_saves_silently(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="research")
    try:
        pick(page, "research", 0, OPUS)
        page.click("#nav-library")
        page.js("await until(() => location.hash === '#library' && document.getElementById('title').innerText === 'Library'); return 1")
        page.click("#nav-profiles")
        page.js("await until(() => document.querySelector('#aprow-research')); return 1")
        row = rows(page)["research"]
        open_editor(page, "research")
        kept = [s["name"] for s in shown_chain(page, "research")]
        state = editor_state(page, "research")
        # Another agent's editor starts from its own saved state, not this draft.
        page.click("#profiles-all")
        page.js("await until(() => document.querySelector('#aprow-builder')); return 1")
        open_editor(page, "builder")
        other = shown_chain(page, "builder")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert row["state"] == "unsaved" and row["primary"] == "Claude Opus 5 · Anthropic"
    assert kept == ["Claude Opus 5"] and state == "unsaved"
    assert other[0]["empty"] and len(other) == 1
    assert agent_profiles.saved() == {}, "moving around saved nothing"


# ------------------------------------------------------------ keyboard alone

# From the keyboard alone the lead builder's picker opens, moves, filters by typing, refuses an
# unusable choice, adds and reorders backups (Alt+arrows) and saves, every control labelled.
def test_an_agent_is_configured_and_saved_from_the_keyboard_alone(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="lead-builder")
    try:
        page.js("await until(() => document.activeElement.id === 'pick-lead-builder-0'); return 1")
        trigger = page.js("const b = document.getElementById('pick-lead-builder-0');"
                          " return {haspopup: b.getAttribute('aria-haspopup'), expanded: b.getAttribute('aria-expanded')}")
        enter(page)                     # opens the search, pointing at the first option that can be chosen
        page.js("await until(() => document.activeElement.id === 'pick-lead-builder-0-search'); return 1")
        opened = combo(page, "pick-lead-builder-0")
        listed_first = page.js("return document.querySelector('#pick-lead-builder-0-list [role=option]').dataset.key")
        down(page)
        second = combo(page, "pick-lead-builder-0")["key"]
        up(page)
        back_to_first = combo(page, "pick-lead-builder-0")["key"]
        key(page, "End", vk=35)
        last = combo(page, "pick-lead-builder-0")
        enter(page)                     # the last is on a connection that is not connected: chooses nothing
        still = page.js("return !!document.getElementById('pick-lead-builder-0-list')")
        key(page, "Home", vk=36)
        home = combo(page, "pick-lead-builder-0")["key"]
        # Escape closes and returns to the button.
        escape(page)
        page.js("await until(() => !document.getElementById('pick-lead-builder-0-list')); return 1")
        after_escape = active(page)
        # Type to search: a letter on the button opens the search with it.
        key(page, "o", "KeyO", 79, "o")
        page.js("await until(() => document.activeElement.id === 'pick-lead-builder-0-search'); return 1")
        page.type("pus")
        typed = combo(page, "pick-lead-builder-0")
        enter(page)
        page.js("await until(() => !document.getElementById('pick-lead-builder-0-list')); return 1")
        order = [active(page)]
        # Tab to + Add backup; Enter opens Backup 1's search; type; Enter.
        page.press("Tab")
        order.append(active(page))
        enter(page)
        page.js("await until(() => document.activeElement.id === 'pick-lead-builder-1-search'); return 1")
        page.type("gpt-5.6 sol")
        sol = combo(page, "pick-lead-builder-1")
        enter(page)
        page.js("await until(() => !document.getElementById('pick-lead-builder-1-list')); return 1")
        order.append(active(page))
        # A control that cannot do anything (the only backup cannot move) is not a tab stop.
        for _ in range(2):
            page.press("Tab")
            order.append(active(page))
        enter(page)
        page.js("await until(() => document.activeElement.id === 'pick-lead-builder-2-search'); return 1")
        page.type("sonnet 5")
        enter(page)
        page.js("await until(() => !document.getElementById('pick-lead-builder-2-list')); return 1")
        # Alt+Up on Backup 2 moves it first, with focus.
        key(page, "ArrowUp", vk=38, modifiers=1)
        moved = [s["name"] for s in shown_chain(page, "lead-builder")]
        moved_focus = active(page)
        key(page, "ArrowDown", vk=40, modifiers=1)
        moved_back = [s["name"] for s in shown_chain(page, "lead-builder")]
        key(page, "ArrowUp", vk=38, modifiers=1)
        # Tab on to Save; Enter saves. Agent-setting radio groups add focus stops.
        for _ in range(40):
            page.press("Tab")
            if active(page) == "aprof-save-lead-builder":
                break
        at_save = active(page)
        assert at_save == "aprof-save-lead-builder"
        focus = page.js("const s = getComputedStyle(document.activeElement); return {outline: s.outlineStyle, width: s.outlineWidth}")
        shot(page, "profiles-keyboard-focus-desktop.png", "#profiles-page")
        enter(page)
        page.js("await until(() => document.getElementById('agent-profile-lead-builder').dataset.state === 'saved'); return 1")
        unlabelled = page.js("""return [...document.querySelectorAll('#profiles-page button, #profiles-page input, #profiles-page a')]
            .filter(e => !e.innerText.trim() && !e.getAttribute('aria-label') && !e.getAttribute('aria-labelledby')
                && ![...(e.labels || [])].some(label => label.innerText.trim())).map(e => e.id)""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert trigger == {"haspopup": "listbox", "expanded": "false"}
    assert opened["focus"] and opened["role"] == "combobox" and opened["expanded"] == "true"
    assert opened["controls"] == "pick-lead-builder-0-list" and opened["key"] and opened["disabled"] == "false"
    assert second != opened["key"] and back_to_first == opened["key"]
    # Home is the list's first choice: a subscription (none is connected here, so
    # it cannot be chosen), since every subscription is listed before every API.
    assert home == listed_first and listed_first.startswith("claude-code::")
    assert last["disabled"] == "true" and still, "Enter on a choice that cannot be used chooses nothing"
    assert after_escape == "pick-lead-builder-0"
    # What each query points at follows from the options listed and the page's rule.
    options = call(journey, "GET", "/api/agent-profiles/lead-builder/options")[1]["options"]
    want = [first_match(options, "opus")]
    want.append(first_match(options, "gpt-5.6 sol", {want[0]["key"]}))
    want.append(first_match(options, "sonnet 5", {w["key"] for w in want}))
    assert {k: typed[k] for k in ("name", "key")} == {k: want[0][k] for k in ("name", "key")}
    assert typed["disabled"] == "false"
    assert {k: sol[k] for k in ("name", "key")} == {k: want[1][k] for k in ("name", "key")}
    assert order == ["pick-lead-builder-0", "pick-lead-builder-add", "pick-lead-builder-1",
                     "pick-lead-builder-1-remove", "pick-lead-builder-add"], order
    assert moved == [want[0]["name"], want[2]["name"], want[1]["name"]] and moved_focus == "pick-lead-builder-1"
    assert moved_back == [w["name"] for w in want]
    assert at_save == "aprof-save-lead-builder" and focus["outline"] != "none" and focus["width"] != "0px"
    assert chain_of("lead-builder") == [want[0]["sel"], want[2]["sel"], want[1]["sel"]]
    assert unlabelled == []


# Tab out of an open picker list closes it with focus on the control Tab reached; a click elsewhere
# closes it too, and nothing is saved.
def test_tabbing_out_of_an_open_list_closes_it_and_keeps_focus_where_it_went(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="builder")
    try:
        pick(page, "builder", 0, OPUS)
        page.js("document.getElementById('pick-builder-0').focus(); return 1")
        enter(page)
        page.js("await until(() => document.activeElement.id === 'pick-builder-0-search'); return 1")
        page.press("Tab")
        page.js("await until(() => !document.getElementById('pick-builder-0-list')); return 1")
        now = active(page)
        expanded = page.js("return document.getElementById('pick-builder-0').getAttribute('aria-expanded')")
        # A click elsewhere closes it too.
        page.click("#pick-builder-0")
        page.js("await until(() => document.querySelector('#pick-builder-0-list [role=option]')); return 1")
        page.click("#aprof-h-builder")
        page.js("await until(() => !document.getElementById('pick-builder-0-list')); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert now == "pick-builder-add" and expanded == "false", "focus is on the control Tab reached, not lost"
    assert chain_of("builder") == []


# ------------------------------------------- what cannot work, and why

# For Browser Acceptance, each GLM Coding Plan model is listed disabled with the server's capability
# reason, the GLM API is not offered, and neither a click nor Enter chooses one.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_choice_that_cannot_work_for_the_role_is_listed_disabled_says_why_and_is_not_selectable(journey, tmp_path, size):
    page = open_page(journey, tmp_path, size, anchor="browser-acceptance")
    try:
        page.click("#pick-browser-acceptance-0")
        page.js("await until(() => document.querySelector('#pick-browser-acceptance-0-list [role=option]')); return 1")
        rows_ = page.js("""const reason = o => (o.querySelector('[data-part=option-reason]') || document.getElementById(o.getAttribute('aria-describedby') || '') || {}).innerText || '';
            return [...document.querySelectorAll('#pick-browser-acceptance-0-list [role=option]')].map(o => ({
              key: o.dataset.key, disabled: o.getAttribute('aria-disabled') === 'true', state: o.querySelector('[data-part=option-state]').innerText,
              reason: reason(o)}))""")
        glm = [r for r in rows_ if r["key"].startswith("glm-coding::")]
        page.js("const q = document.getElementById('pick-browser-acceptance-0-search'); q.value = 'coding plan';"
                " q.dispatchEvent(new Event('input')); return 1")
        shot(page, f"profiles-incompatible-choice-{size}.png", "#agent-profile-browser-acceptance")
        # A click on one does not choose it.
        page.click(f"#pick-browser-acceptance-0-list [role=option]{dkey(GLM_PLAN)}")
        after_click = shown_chain(page, "browser-acceptance")
        # Nor does Enter on it, from the keyboard (the click made it the active option).
        page.js("document.getElementById('pick-browser-acceptance-0-search').focus(); return 1")
        pointed = combo(page, "pick-browser-acceptance-0")
        enter(page)
        after_keys = shown_chain(page, "browser-acceptance")
        still_open = page.js("return !!document.getElementById('pick-browser-acceptance-0-list')")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Each GLM Coding Plan model is listed, disabled and Unavailable, with the reason the
    # server gives: what the role needs that the model lacks (kind "capability"), though
    # the plan is not connected. The GLM API's models are not offered at all.
    api = {o["route"] + "::" + o["model"]: o for o in call(journey, "GET", "/api/agent-profiles/browser-acceptance/options")[1]["options"]}
    assert not [r for r in rows_ if r["key"].startswith("glm::")]
    assert len(glm) == 2 and all(r["disabled"] and r["state"] == "Unavailable" and r["reason"]
                                 and api[r["key"]]["kind"] == "capability" for r in glm), glm
    available = [r for r in rows_ if not r["disabled"]]
    assert available and all(r["state"] == "Available" and r["reason"] == "" for r in available)
    assert pointed["key"] == "glm-coding::glm-coding/glm-5.3" and pointed["disabled"] == "true"
    assert after_click[0]["empty"] and after_keys[0]["empty"] and still_open
    assert chain_of("browser-acceptance") == []


# A model already in the chain is disabled with a reason in a backup's list, and clicking it
# chooses nothing.
def test_a_choice_already_in_the_chain_is_disabled_for_the_other_places(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="builder")
    try:
        pick(page, "builder", 0, OPUS)
        page.click("#pick-builder-add")
        page.js("await until(() => document.querySelector('#pick-builder-1-list [role=option]')); return 1")
        seen = page.js(f"""const o = document.querySelector('#pick-builder-1-list [role=option]{dkey(OPUS)}');
            return {{disabled: o.getAttribute('aria-disabled'), state: o.dataset.state, why: !!o.querySelector('[data-part=option-reason]')}}""")
        page.click(f"#pick-builder-1-list [role=option]{dkey(OPUS)}")
        still = page.js("return !!document.getElementById('pick-builder-1-list')")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert seen == {"disabled": "true", "state": "in-chain", "why": True} and still


# The Task Planner's picker lists every subscription before the API connections, each unavailable
# only for its own connection's reason (nothing is signed in here), never as a kind.
def test_the_task_planner_lists_every_subscription_with_its_own_state_not_a_rule_against_plans(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="spec")
    try:
        page.click("#pick-spec-0")
        page.js("await until(() => document.querySelector('#pick-spec-0-list [role=option]')); return 1")
        seen = page.js("""return [...document.querySelectorAll('#pick-spec-0-list [role=group]')].map(g => ({
            head: g.querySelector('[data-part=group-name]').innerText, kind: g.querySelector('.gkind').innerText,
            live: [...g.querySelectorAll('[role=option]')].some(o => o.getAttribute('aria-disabled') !== 'true'),
            why: (g.querySelector('[data-part=pick-group-reason]') || g.querySelector('[data-part=option-reason]') || {}).innerText || ''}))""")
    finally:
        page.close()
    by = {g["head"]: g for g in seen}
    assert by["Anthropic"]["live"] and by["Anthropic"]["kind"] == "Paid API"
    plans = [g for g in seen if g["kind"] == "Subscription"]
    assert {g["head"] for g in plans} == {"Claude subscription", "ChatGPT plan", "Kimi Code", "GLM Coding Plan"}
    assert {g["kind"] for g in seen} == {"Paid API", "Subscription"}
    assert all(not g["live"] and "API connection" not in g["why"] and "subscription" not in g["why"].lower()
               for g in plans), plans
    assert "Sign in with Claude" in by["Claude subscription"]["why"], "the connection's own reason"
    # Every subscription before every API connection, whatever can be chosen now.
    kinds = [g["kind"] for g in seen]
    assert kinds == sorted(kinds, key=lambda k: k != "Subscription"), kinds


# A save refused because a backup's connection was disconnected meanwhile is shown on that backup's
# picker (alert, aria-invalid, focus); choosing another model clears it and the save succeeds.
def test_a_refusal_is_shown_on_the_exact_picker_and_nothing_is_saved(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="builder")
    try:
        pick(page, "builder", 0, OPUS)
        page.click("#pick-builder-add")
        page.click(f"#pick-builder-1-list [role=option]{dkey(SOL)}")
        # The OpenAI connection is disconnected meanwhile (another tab, the other page).
        assert call(journey, "POST", "/api/providers/openai/disconnect", {})[1]["ok"]
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('agent-profile-builder').dataset.state === 'error'); return 1")
        seen = page.js("""const c = document.getElementById('agent-profile-builder');
            const err = document.getElementById('pick-builder-1-err');
            return {status: document.getElementById('aprof-status-builder').innerText, err: err ? err.innerText : '', role: err && err.getAttribute('role'),
                    invalid: c.querySelector('#pick-builder-1').getAttribute('aria-invalid'),
                    described: c.querySelector('#pick-builder-1').getAttribute('aria-describedby').includes('pick-builder-1-err'),
                    primary_err: !!document.getElementById('pick-builder-0-err'), focus: document.activeElement.id}""")
        # The choices are read again: the refused one now says it is unavailable, and why.
        page.js("await until(() => document.querySelector('#pick-builder-1-state[data-state=unavailable]')); return 1")
        state_now = text(page, "#pick-builder-1-state")
        shot(page, "profiles-refusal-on-picker-desktop.png", "#agent-profile-builder")
        # Choosing something else clears that refusal and the page then saves.
        page.click("#pick-builder-1")
        page.click(f"#pick-builder-1-list [role=option]{dkey(SONNET)}")
        cleared = page.js("return !document.querySelector('#agent-profile-builder [data-part=slot-error]')")
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('agent-profile-builder').dataset.state === 'saved'); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert seen["status"].startswith("Not saved") and seen["role"] == "alert" and seen["invalid"] == "true"
    assert seen["err"] and "OpenAI" in seen["err"] and seen["described"] and seen["primary_err"] is False
    assert seen["focus"] == "pick-builder-1"
    assert state_now.startswith("Unavailable, skipped at runtime: OpenAI")
    assert cleared and chain_of("builder") == [OPUS, SONNET]


# An added but empty backup is refused on its own picker before anything is sent, after Escape
# returned focus to its button.
def test_an_empty_backup_is_refused_on_its_own_picker_before_anything_is_sent(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="builder")
    try:
        pick(page, "builder", 0, OPUS)
        page.click("#pick-builder-add")
        page.js("await until(() => document.querySelector('#pick-builder-1-list')); return 1")
        escape(page)
        page.js("await until(() => !document.querySelector('#pick-builder-1-list')); return 1")
        back = active(page)
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('pick-builder-1-err')); return 1")
        empty_backup = text(page, "#pick-builder-1-err")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "remove this backup" in empty_backup
    assert back == "pick-builder-1", "Escape closes the list and returns to its button"
    assert chain_of("builder") == []


# ------------------------------------------- unavailable after it was saved

# A saved primary whose connection was disconnected stays as saved and selected, marked
# Unavailable, skipped at runtime; Backup 1 is named as in use and the stored chain is unchanged.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_saved_choice_that_became_unavailable_stays_as_saved_and_the_backup_in_use_is_named(journey, tmp_path, size):
    assert call(journey, "PUT", "/api/agent-profiles/builder", {"primary": OPUS, "backups": [SOL]})[1]["ok"]
    # The Anthropic connection is disconnected after the profile was saved.
    assert call(journey, "POST", "/api/providers/anthropic/disconnect", {})[1]["ok"]
    page = open_page(journey, tmp_path, size, anchor="builder")
    try:
        page.js("await until(() => document.querySelector('#pick-builder-0-state')); return 1")
        seen = shown_chain(page, "builder")
        card = editor_state(page, "builder")
        eff = text(page, "#aprof-eff-builder")
        shot(page, f"profiles-saved-choice-unavailable-{size}.png", "#profiles-page")
        page.click("#pick-builder-0")
        page.js("await until(() => document.querySelector('#pick-builder-0-list [role=option]')); return 1")
        listed = page.js("""const o = document.querySelector('#pick-builder-0-list [role=option][data-key="anthropic::anthropic/claude-opus-5"]');
            return {selected: o.getAttribute('aria-selected'), disabled: o.getAttribute('aria-disabled')}""")
        escape(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert seen[0]["name"] == "Claude Opus 5" and seen[0]["state"].startswith("Unavailable, skipped at runtime: ") and len(seen[0]["state"]) > 14
    assert (seen[1]["label"], seen[1]["name"], seen[1]["state"]) == ("Backup 1", "GPT-5.6 Sol", "Available")
    assert card == "saved" and listed == {"selected": "true", "disabled": "true"}
    assert "backup 1" in eff
    assert chain_of("builder") == [OPUS, SOL], "never swapped for another model"


# After the Anthropic API is disconnected, a reloaded editor offers no Anthropic models and as many
# OpenAI models as before.
def test_disconnecting_a_connection_is_seen_here_without_changing_the_other_connections(journey, tmp_path):
    page = open_page(journey, tmp_path, anchor="builder")
    try:
        # Returns: the number of choosable options per connection group in the open primary list.
        def options():
            return page.js("""const sel = document.querySelector('#pick-builder-0-list');
                return Object.fromEntries([...sel.querySelectorAll('[role=group]')].map(g => [g.querySelector('[data-part=group-name]').innerText,
                  [...g.querySelectorAll('[role=option]')].filter(o => o.getAttribute('aria-disabled') !== 'true').length]))""")
        page.click("#pick-builder-0")
        page.js("await until(() => document.querySelector('#pick-builder-0-list [role=option]')); return 1")
        before = options()
        escape(page)
        assert call(journey, "POST", "/api/providers/anthropic/disconnect", {})[1]["ok"]
        # An editor opened now (the lists are read once per visit) sees it.
        page.js("location.reload(); return 1")
        page.js("await until(() => document.getElementById('pick-builder-0'), 30000); return 1")
        page.click("#pick-builder-0")
        page.js("await until(() => document.querySelector('#pick-builder-0-list [role=option]')); return 1")
        after = options()
    finally:
        page.close()
    from harness.catalog.enforcement import known_models

    # Every Anthropic model on the connected Anthropic API (the catalogue's).
    assert before["Anthropic"] == len([m for m in known_models() if m.startswith("anthropic/")])
    assert before["OpenAI"] >= 2
    assert after["Anthropic"] == 0 and after["OpenAI"] == before["OpenAI"]


# ------------------------------------------------------------------- phone

# On a phone the editor and open picker fit the screen, with touch-sized controls and a search
# font of at least 16px; a backup moves up by touch, and Save is visible, reachable and saves.
def test_on_a_phone_the_editor_and_picker_fit_and_are_touch_sized(journey, tmp_path):
    call(journey, "PUT", "/api/agent-profiles/builder", {"primary": OPUS, "backups": [SOL, SONNET]})
    page = open_page(journey, tmp_path, "phone")
    try:
        open_editor(page, "builder")
        shot(page, "profiles-editor-phone.png", "#profiles-page")
        page.click("#pick-builder-0")
        page.js("await until(() => document.querySelector('#pick-builder-0-list [role=option]')); return 1")
        seen = page.js("""const pop = document.getElementById('pick-builder-0-pop').getBoundingClientRect();
            const card = document.getElementById('agent-profile-builder');
            return {doc: document.documentElement.scrollWidth, win: innerWidth, right: pop.right, left: pop.left,
                    wide: [...card.querySelectorAll('*')].filter(e => e.getBoundingClientRect().right > innerWidth + 1).map(e => e.id || e.className).slice(0, 5),
                    pick_h: document.getElementById('pick-builder-0').getBoundingClientRect().height,
                    opt_h: Math.min(...[...document.querySelectorAll('#pick-builder-0-list [role=option]')].map(o => o.getBoundingClientRect().height)),
                    tools: [...card.querySelectorAll('[data-part=order-controls] button')].map(b => [b.getBoundingClientRect().width, b.getBoundingClientRect().height]),
                    search_font: parseFloat(getComputedStyle(document.getElementById('pick-builder-0-search')).fontSize)}""")
        shot(page, "profiles-picker-open-phone.png", "#pick-builder-0-slot")
        escape(page)
        # Reorder by touch-sized buttons.
        page.click("#pick-builder-2-up")
        moved = [s["name"] for s in shown_chain(page, "builder")]
        page.js("document.getElementById('aprof-save-builder').scrollIntoView({block: 'end'}); return 1")
        save = page.js("""const b = document.getElementById('aprof-save-builder').getBoundingClientRect();
            const at = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
            return {visible: b.top >= 0 && b.bottom <= innerHeight, reachable: !!at && (at.id === 'aprof-save-builder' || at.closest('#aprof-save-builder') !== null)}""")
        page.click("#aprof-save-builder")
        page.js("await until(() => document.getElementById('agent-profile-builder').dataset.state === 'saved'); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert seen["doc"] <= seen["win"] and seen["wide"] == [] and seen["left"] >= 0 and seen["right"] <= seen["win"]
    assert seen["pick_h"] >= 44 and seen["opt_h"] >= 38 and seen["search_font"] >= 16
    assert all(w >= 40 and h >= 44 for w, h in seen["tools"]), seen["tools"]
    assert moved == ["Claude Opus 5", "Claude Sonnet 5", "GPT-5.6 Sol"]
    assert save == {"visible": True, "reachable": True}
    assert chain_of("builder") == [OPUS, SONNET, SOL]
