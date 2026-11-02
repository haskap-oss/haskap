# tests/providers/test_availability_routing_ui.py
# Purpose: Checks a subscription turned off, its API backup in use, and back
#   again, through the real page at desktop and phone widths and from the
#   keyboard.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The GLM Coding Plan (a subscription) and Kimi Platform (an API) are both
# configured with the stand-ins' fake keys; the GLM API is not supported, so the
# GLM card is the Coding Plan alone. Each card's main status is Available or
# Unavailable, the key shown only as a detail line. Turning the Coding Plan off
# leaves Kimi Platform Available; the card says Unavailable, Turned off, and
# offers Enable (its key is kept: nothing to connect again). The Builder, saved
# with the Coding Plan first and Kimi Platform as backup 1, is then Available on
# backup 1 on the Agent profiles overview, in its editor and in the setup tree,
# with the primary said apart as unavailable; the pickers mark each connection
# Subscription or API. Enable (from the keyboard) brings the primary back, and
# the saved profiles file is never written. The server runs in this process on
# the stand-ins; nothing reaches a provider. HASKAP_TEST_SHOTS names a directory
# for screenshots.

from __future__ import annotations

import hashlib

import pytest

from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import (
    CONNECTIONS,
    _api,
    _connect,
    _open,
    _save_profiles,
    _task,
    world,  # noqa: F401 - the fixture
)
from tests.providers.test_connection_switch_ui import key, providers_page, wait_switch
from tests.support import signin
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("availability-routing-ui")


# Saves a screenshot after scrolling the element with id `target` into view and
# letting it settle, when SHOTS names a folder; otherwise does nothing.
def shot(page, name, target, block="start"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{target}')?.scrollIntoView({{block: '{block}'}});"
            " await new Promise(r => setTimeout(r, 400));"
            " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
    page.shot(SHOTS / name)


# Returns the GLM Coding Plan's and Kimi Platform's cards as shown: main status,
# reason, detail line, whether its one switch offers turning it back on (and how many
# on and off controls it has), whether a connect button is offered, and state chips.
def cards(page) -> dict:
    return page.js("""const out = {};
        for (const id of ['glm-coding', 'kimi']) {
          const c = document.getElementById('route-' + id);
          out[id] = {status: c.querySelector('#state-' + id).innerText.trim(),
            why: (c.querySelector('#state-why-' + id) || {}).innerText || '',
            who: (c.querySelector('#who-' + id) || {}).innerText || '',
            enable: (c.querySelector('#use-' + id) || {getAttribute: () => ''}).getAttribute('aria-checked') === 'false',
            controls: c.querySelectorAll('#use-' + id + ', #enable-' + id).length, connect: [...c.querySelectorAll('button')].some(b => /^(Save key|Connect|Sign in)/.test(b.innerText)),
            chips: [...c.querySelectorAll('[data-part=route-state]')].map(x => x.innerText.trim())}; }
        return out""")


# Returns how far the page is wider than the viewport, in pixels.
def wide(page) -> int:
    return page.js("return document.documentElement.scrollWidth - innerWidth")


# Returns the Agent profiles overview row of profile `pid`: availability, the
# backup in use, the primary's note, status notes, text and billing badges.
def overview_row(page, pid="builder") -> dict:
    return page.js(f"""const a = document.getElementById('aprow-{pid}');
        return {{avail: (a.querySelector('#aprow-avail-{pid}-state') || {{}}).innerText || '',
          using: (a.querySelector('#aprow-avail-{pid}-using') || {{}}).innerText || '',
          first: (a.querySelector('#aprow-primary-{pid}') || {{}}).innerText || '',
          more: [...a.querySelectorAll('[data-part=status-note]')].map(x => x.innerText),
          text: a.innerText,
          badges: [...a.querySelectorAll('[data-part=billing-kind]')].map(x => x.innerText)}}""")


# Returns `text` with runs of whitespace collapsed to single spaces.
def flat(text: str) -> str:
    return " ".join(text.split())


# Returns how many times `part` appears in `text`, ignoring case and spacing.
def times(text: str, part: str) -> int:
    return flat(text).lower().count(part.lower())


# Opens the Agent profiles overview signed in at the given size and waits for
# the Builder row; returns the page.
def open_overview(w, tmp_path, size, name):
    from tests.support.browser import Page

    width, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / name, width=width, height=h)
    signin.open_signed_in(page, w, "/#agent-profiles")
    page.js("await until(() => document.getElementById('aprow-avail-builder-state'), 30000); return 1")
    return page


# The full sequence on desktop and phone: both cards Available with the key as a
# detail; the Coding Plan off shows Unavailable, Turned off and Enable while
# Kimi stays Available; the overview, editor and pickers say Builder runs on
# backup 1, each fact once; the setup tree marks the backup in use and the
# allowance section lists it once; Enable from the keyboard restores
# everything, profiles are never rewritten and nothing is started.
@pytest.mark.usefixtures("web_search_on")
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_coding_plan_off_its_api_backup_in_use_and_back_again(world, tmp_path, size):  # noqa: F811
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    saved = hashlib.sha256(ap._path().read_bytes()).hexdigest()
    sid = _task(world)
    sfx = "" if size == "desktop" else "-phone"

    # (a) Both configured, both Available; the keys are only a detail line.
    page = providers_page(world, tmp_path, size)
    try:
        both = cards(page)
        both_glm = page.js("return [...document.querySelectorAll('#provider-glm [data-part=provider-route]')].map(r => r.id)")
        shot(page, f"a-both-connections-available{sfx}.png", "provider-glm")
        # (b) The Coding Plan turned off with its switch: Unavailable, Turned off, Enable.
        page.click("#use-glm-coding")
        wait_switch(page, "glm-coding", False)
        page.js("await until(() => document.getElementById('use-glm-coding').getAttribute('aria-checked') === 'false'); return 1")
        one_off = cards(page)
        over = wide(page)
        shot(page, f"b-one-connection-off{sfx}.png", "provider-glm")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert {r: (c["status"], c["chips"]) for r, c in both.items()} == {
        "glm-coding": ("Available", ["Available"]), "kimi": ("Available", ["Available"])}
    assert "…0001" in both["glm-coding"]["who"] and "…0001" in both["kimi"]["who"]
    assert both_glm == ["route-glm-coding"], "the GLM card is the Coding Plan alone"
    assert one_off["glm-coding"]["status"] == "Unavailable" and one_off["glm-coding"]["why"] == "Turned off."
    assert one_off["glm-coding"]["enable"] and not one_off["glm-coding"]["connect"], "its switch, never connect again"
    assert one_off["glm-coding"]["controls"] == 1, "one control turns it back on"
    assert "…0001" in one_off["glm-coding"]["who"], "the key is kept"
    assert one_off["kimi"]["status"] == "Available" and not one_off["kimi"]["enable"]
    assert over <= 1
    assert accounts.routes()["kimi"].usable and not accounts.routes()["glm-coding"].on

    # (c) The Agent profiles overview: Builder Available on backup 1, the primary said apart.
    page = open_overview(world, tmp_path, size, "chrome2")
    try:
        row = overview_row(page)
        shot(page, f"c-profiles-builder-on-backup{sfx}.png", "aprow-builder", "center")
        # Its editor says the same, and the picker marks each connection Subscription or Paid API.
        page.click("#aprow-builder [data-part=profile-who]")
        page.js("await until(() => document.querySelector('#aprof-eff-builder #aprof-avail-builder-state')); return 1")
        editor = page.js("return document.getElementById('aprof-eff-builder').innerText")
        page.click("#pick-builder-1")
        page.js("await until(() => document.querySelector('#pick-builder-1-list [role=option]')); return 1")
        groups = page.js("""return [...document.querySelectorAll('#pick-builder-1-list [role=group]')].map(g =>
            [g.querySelector('[data-part=group-name]').innerText, g.querySelector('[data-part=group-name] + [data-part=billing-kind]').innerText])""")
        shot(page, f"c2-profile-editor-picker{sfx}.png", "agent-profile-builder")
        over_profiles = wide(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    # The primary, why it is unavailable, the backup in use and the
    # spending it needs, each said once in the row (and once in the editor).
    assert row["avail"] == "Available", row
    assert row["using"] == "Using backup 1", row
    assert row["first"].startswith("Unavailable") and "Turned off" in row["first"], row
    assert times(row["text"], "turned off") == 1, row["text"]
    assert times(row["text"], "GLM-5.3 (Coding Plan)") == 1 and times(row["text"], "Kimi K3 · Kimi Platform") == 1, row["text"]
    assert times(row["text"], "API spending limit") == 1 and len(row["more"]) == 1, row
    assert row["badges"][:2] == ["Subscription", "API"], "the saved chain says how each is billed (compact)"
    assert "Using backup 1" in editor and "turned off" not in editor.lower(), "the primary's picker says why, once"
    assert dict(groups).get("Kimi Platform") == "Paid API" and dict(groups).get("GLM Coding Plan") == "Subscription"
    assert "GLM API" not in dict(groups), "the GLM API is no longer offered"
    assert over_profiles <= 1

    # (d) The setup tree: the same decision, the backup named.
    page = _open(world, tmp_path, size, sid, name="chrome3")
    try:
        tree = page.js("""const li = [...document.querySelectorAll('li[data-agent]')].find(n =>
                n.querySelector('[data-part=agent-name]').innerText === 'Builder');
            const card = li.querySelector('[data-part=agent-card]');
            return {head: (card.querySelector('[data-part=agent-head] [data-part=agent-state]') || {innerText: ''}).innerText,
                    using: (card.querySelector('#effective-using-' + li.dataset.agent) || {}).innerText || '',
                    usingTag: !!card.querySelector('#effective-using-' + li.dataset.agent + ' [data-part=in-use-tag]'),
                    inUse: [...card.querySelectorAll('[data-part=agent-chain] dd')].map(d => !!d.querySelector('[data-part=in-use-tag]')),
                    text: card.innerText,
                    route: card.querySelector('[data-part=agent-chain]').innerText,
                    badges: [...card.querySelectorAll('[data-part=agent-chain] [data-part=billing-kind]')].map(k => k.innerText), id: li.id}""")
        shot(page, f"d-setup-tree-backup-in-use{sfx}.png", tree["id"], "center")
        conn = page.js("return (document.getElementById('connection-problems') || {}).innerText || ''")
        billing = page.js("return document.getElementById('routing').innerText")
        paid = page.js("return [...document.querySelectorAll('#routing-possible [data-route]')].map(li => li.innerText)")
        shot(page, f"d2-setup-routes-and-billing{sfx}.png", "routing")
        assert not page.errors, page.errors
    finally:
        page.close()
    # The backup in use is marked in the ordered list; the card says the model it
    # uses once and the primary's reason once; nothing says "Available" when it can
    # run, and the spending approval is said once, in the allowance section.
    assert tree["head"] == "" and tree["inUse"] == [False, True], tree
    assert flat(tree["using"]).startswith("Kimi K3 · Kimi Platform") and tree["usingTag"], tree
    # (A connection turned off is said once, above the team, with every
    # agent that needs it, and not again on the card.)
    assert times(tree["text"], "turned off") == 0 and "Turn " in conn and "Builder" in conn, (tree["text"], conn)
    assert times(tree["text"], "Kimi K3 · Kimi Platform") == 1 and times(tree["text"], "API spending limit.") == 0, tree["text"]
    assert tree["badges"] == ["Subscription", "Paid API"]
    # The allowance section lists the paid backup once, for the Builder, without the primary's reason again.
    assert any("Kimi K3 · Kimi Platform" in p and "Builder" in p for p in paid), paid
    assert times(billing, "turned off") == 0 and times(billing, "begin on backup 1") == 0, billing
    assert "pay-as-you-go" not in tree["route"], "the billing kind is said once, as the badge"

    # (e) Turned on again with its switch, from the keyboard: the primary is back everywhere,
    # nothing rewritten.
    page = providers_page(world, tmp_path, size, name="chrome4")
    try:
        page.js("document.getElementById('use-glm-coding').focus(); return 1")
        key(page, "Enter")
        wait_switch(page, "glm-coding", True)
        page.js("await until(() => document.getElementById('state-glm-coding').innerText === 'Available'); return 1")
        back = cards(page)
        focus = page.js("return document.activeElement.id")
        shot(page, f"e-enabled-again-providers{sfx}.png", "provider-glm")
        assert not page.errors, page.errors
    finally:
        page.close()
    page = open_overview(world, tmp_path, size, "chrome5")
    try:
        restored = overview_row(page)
        shot(page, f"e-profiles-primary-restored{sfx}.png", "aprow-builder", "center")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert back["glm-coding"]["status"] == back["kimi"]["status"] == "Available"
    assert not back["glm-coding"]["enable"] and focus == "use-glm-coding"
    assert restored["avail"] == "Available" and restored["using"] == "" and restored["first"] == ""
    assert hashlib.sha256(ap._path().read_bytes()).hexdigest() == saved, "profiles never rewritten"
    assert world["spawned"] == [], "nothing was started"


# The API payloads behind those pages agree: /api/agent-profiles, its options
# and /api/setup give the Builder backup index 1 with the same note, and
# /api/providers reports the Coding Plan Unavailable with Enable offered.
def test_the_api_reports_the_same_status_the_page_shows(world):  # noqa: F811
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world)
    assert _api(world, "POST", "/api/providers/glm-coding/switch", {"on": False})[0] == 200
    _, listing = _api(world, "GET", "/api/agent-profiles")
    builder = next(p for p in listing["profiles"] if p["id"] == "builder")
    _, opts = _api(world, "GET", "/api/agent-profiles/builder/options")
    _, setup = _api(world, "GET", f"/api/setup?session={sid}")
    tree = next(a for a in setup["team"]["agents"] if a["profile"] == "builder")
    assert builder["status"]["index"] == opts["effective"]["index"] == tree["status"]["index"] == 1
    assert builder["status"]["note"] == tree["status"]["note"] == "Using backup 1: Kimi K3 · Kimi Platform (API)"
    _, prov = _api(world, "GET", "/api/providers")
    by = {r["id"]: r for r in prov["providers"]}
    assert (by["glm-coding"]["status"], by["glm-coding"]["switch"], by["glm-coding"]["connected"]) == (
        "Unavailable", False, True)
    assert by["kimi"]["status"] == "Available" and "glm" not in by
    assert _api(world, "POST", "/api/providers/glm-coding/switch", {"on": True})[0] == 200


# With the Builder's backup (Kimi Platform) turned off and its primary usable,
# the overview row marks that backup "(Unavailable, skipped)" with the reason in
# its title, on desktop and phone.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_an_unavailable_backup_is_marked_on_its_overview_row(world, tmp_path, size):  # noqa: F811
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    # The Builder's backup 1 (the Kimi Platform) turned off; its primary stays usable.
    accounts.set_permitted("kimi", False)
    page = open_overview(world, tmp_path, size, "chrome-backup-" + size)
    try:
        got = page.js("""const a = document.getElementById('aprow-builder');
            return {off: [...a.querySelectorAll('[data-part=profile-backup-unavailable]')].map(x =>
                      [x.closest('[data-part=profile-backup]').innerText, x.innerText, x.title]),
                    backups: [...a.querySelectorAll('[data-part=profile-backup]')].length,
                    avail: (a.querySelector('#aprow-avail-builder-state') || {}).innerText || ''}""")
        shot(page, f"e-profiles-backup-unavailable{'' if size == 'desktop' else '-phone'}.png",
             "aprow-builder", "center")
        over = wide(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["avail"] == "Available", got
    assert len(got["off"]) == 1 and "Kimi" in got["off"][0][0], got
    assert got["off"][0][1] == "(Unavailable, skipped)" and "turned off" in got["off"][0][2].lower(), got
    assert over <= 1
